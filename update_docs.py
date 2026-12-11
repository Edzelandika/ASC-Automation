#!/usr/bin/env python3
"""Semester updater for Word (.docx) files downloaded from SharePoint.

Reads config.yaml, copies every .docx from input_dir to output_dir with the
configured text replacements applied, and writes a change log plus a leftover
report. Text replacements preserve existing formatting elements. Replacement text
inherits the first matched run's formatting. Optional paragraph removal changes
structure, and longer text can affect page layout.

Usage:
    python update_docs.py --dry-run     # report what would change, write nothing
    python update_docs.py               # write updated files and logs
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import re
import shutil
import sys
import zipfile
from urllib.parse import urlsplit
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import yaml
from lxml import etree

SUPPORTED_EXTENSIONS = {".docx", ".pptx"}
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
SLIDE_PART = re.compile(r"^ppt/(?:slides/slide|notesSlides/notesSlide)[0-9]+\.xml$")


def a(tag: str) -> str:
    return f"{{{DRAWING_NS}}}{tag}"


def paragraph_tag(part: str) -> str:
    return a("p") if part.startswith("ppt/") else w("p")


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
HYPERLINK_TYPES = {
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink",
}
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


TEXT_PART = re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$")


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------
@dataclass
class Rule:
    parameter: str
    pair_id: int
    old: str
    new: str
    action: str  # "replace" or "remove"
    rename_files: bool = False


@dataclass
class Pair:
    pair_id: int
    parameter: str
    label: str
    expect_match: bool  # warn when the entire batch has no match for this pair


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def is_web_url(value: str) -> bool:
    return bool(re.match(r"https?://", value, re.IGNORECASE))


def validate_web_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
        valid = is_web_url(value) and bool(parsed.hostname)
    except ValueError:
        valid = False
    if not valid or re.search(r'[\s"<>\\]', value):
        raise ConfigError(f"hyperlink rules need complete HTTP(S) URLs without spaces: {value!r}")


def build_rules(cfg: dict) -> tuple[list[Rule], dict[int, Pair]]:
    if any(key in cfg for key in ("semester", "applying_session", "approving_session", "other_replacements")):
        raise ConfigError("use a single 'replacements' list; see README.md for the new format")
    rules: list[Rule] = []
    pairs: dict[int, Pair] = {}
    items = cfg.get("replacements") or []
    removals = cfg.get("remove_paragraphs") or []
    if not isinstance(items, list) or not isinstance(removals, list):
        raise ConfigError("replacements and remove_paragraphs must be lists")
    for item in items:
        if not isinstance(item, dict) or "old" not in item or "new" not in item:
            raise ConfigError("each replacement needs 'old' and 'new' values")
        if not isinstance(item["new"], str):
            raise ConfigError("replacement 'new' values must be quoted text")
        olds = _as_list(item["old"])
        if not olds or any(not isinstance(old, str) or not old.strip() for old in olds):
            raise ConfigError("replacement 'old' values must be non-empty text")
        pid = len(pairs)
        url_flags = [is_web_url(old.strip()) for old in olds]
        if any(url_flags) and not all(url_flags):
            raise ConfigError("put URLs and ordinary text in separate replacement entries")
        parameter = "hyperlink" if all(url_flags) else "replacement"
        if parameter == "hyperlink":
            for value in [*olds, item["new"]]:
                validate_web_url(value)
            if item.get("rename_files"):
                raise ConfigError("hyperlink rules cannot rename files")
        pairs[pid] = Pair(pid, parameter, f"{' | '.join(olds)} -> {item['new']}", True)
        for old in olds:
            rules.append(Rule(parameter, pid, old.strip(), item["new"], "replace",
                              bool(item.get("rename_files", False))))
    for old in removals:
        if not isinstance(old, str) or not old.strip():
            raise ConfigError("remove_paragraphs entries must be non-empty text")
        pid = len(pairs)
        pairs[pid] = Pair(pid, "removal", f"remove paragraph containing {old}", True)
        rules.append(Rule("removal", pid, old.strip(), "", "remove"))
    if not rules and not cfg.get("allow_empty_replacements", False):
        raise ConfigError("provide at least one replacement or paragraph removal")
    seen: dict[str, Rule] = {}
    case_sensitive = bool((cfg.get("options") or {}).get("case_sensitive", False))
    for rule in rules:
        for value in (rule.old, rule.new):
            if re.search(r"<[^>]+>", value) and any(word in value.lower() for word in ("exact", "old", "new")):
                raise ConfigError(f"config still contains a placeholder value: {value!r}")
        key = " ".join(rule.old.split())
        if not case_sensitive and rule.parameter != "hyperlink":
            key = key.casefold()
        key = rule.parameter + ":" + key if rule.parameter == "hyperlink" else key
        if key in seen:
            raise ConfigError(f"duplicate or conflicting old text: {rule.old!r}")
        seen[key] = rule
    return rules, pairs


def replacement_text(matched: str, new: str, preserve_case: bool) -> str:
    """Preserve clear casing styles; otherwise use the replacement as written."""
    if not preserve_case:
        return new
    if matched.isupper():
        return new.upper()
    if matched.islower():
        return new.lower()
    if matched.istitle():
        return new.title()
    return new


def old_to_pattern(old: str, whole_word: bool) -> str:
    """Regex for an old string. Any run of whitespace (including non-breaking
    spaces) in the config matches any run of whitespace in the document."""
    parts = old.split()
    body = r"[\s\u00a0]+".join(re.escape(p) for p in parts)
    if whole_word:
        if re.match(r"\w", old[0]):
            body = r"(?<!\w)" + body
        if re.match(r"\w", old[-1]):
            body += r"(?!\w)"
    return body


class Engine:
    def __init__(self, rules: list[Rule], pairs: dict[int, Pair], case_sensitive: bool,
                 whole_word: bool, leftover_terms: list[str], preserve_case: bool = True):
        self.preserve_case = preserve_case
        self.case_sensitive = case_sensitive
        self.url_rules = {r.old: r for r in rules if r.parameter == "hyperlink"}
        text_rules = [r for r in rules if r.parameter != "hyperlink"]
        self.rules = sorted(text_rules, key=lambda r: len(r.old), reverse=True)  # longest first
        self.pairs = pairs
        flags = 0 if case_sensitive else re.IGNORECASE
        alternatives = [f"(?P<g{i}>{old_to_pattern(r.old, whole_word)})" for i, r in enumerate(self.rules)]
        self.regex = re.compile("|".join(alternatives) or r"(?!)", flags)

        scan = [old_to_pattern(t, True) for t in leftover_terms if t.strip()]
        scan += [old_to_pattern(r.old, whole_word) for r in text_rules if r.action == "replace"]
        self.leftover_regex = re.compile("|".join(f"(?:{s})" for s in scan), re.IGNORECASE) if scan else None
        news = sorted({r.new for r in text_rules if r.action == "replace" and r.new.strip()}, key=len, reverse=True)
        self.new_mask = re.compile("|".join(old_to_pattern(n, False) for n in news), re.IGNORECASE) if news else None

        self.filename_rules = [(r.old, r.new) for r in rules if r.rename_files]

    def rule_for(self, match: re.Match) -> Rule:
        group = match.lastgroup
        if group is None:
            raise ValueError("Expected a named replacement rule")
        return self.rules[int(group[1:])]

    def rename(self, filename: str) -> str:
        """Apply opted-in rules once to a file name, keeping its separators."""
        stem, dot, ext = filename.rpartition(".")
        if not dot:
            stem, ext = filename, ""
        rules = sorted(self.filename_rules, key=lambda item: len(item[0]), reverse=True)
        if rules:
            patterns = []
            for i, (old, _new) in enumerate(rules):
                body = r"[\s_\-]*".join(re.escape(part) for part in old.split())
                patterns.append(f"(?P<f{i}>(?<![a-zA-Z0-9]){body}(?![a-zA-Z0-9]))")

            def repl(match: re.Match) -> str:
                group = match.lastgroup
                if group is None:
                    raise ValueError("Expected a named filename rule")
                new = rules[int(group[1:])][1]
                got = match.group(0)
                new = replacement_text(got, new, self.preserve_case)
                sep = "_" if "_" in got else "-" if "-" in got else " " if " " in got else ""
                return new.replace(" ", sep)

            stem = re.sub("|".join(patterns), repl, stem,
                          flags=0 if self.case_sensitive else re.IGNORECASE)
        return f"{stem}.{ext}" if ext else stem


# --------------------------------------------------------------------------
# XML helpers
# --------------------------------------------------------------------------
@dataclass
class Event:
    location: str
    parameter: str
    pair_id: int
    old: str
    new: str
    action: str  # replaced, removed paragraph, cleared text


@dataclass
class FileResult:
    rel: Path
    out_rel: Path
    events: list[Event] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    leftovers: list[tuple[str, str, str]] = field(default_factory=list)
    pair_hits: Counter = field(default_factory=Counter)
    changed: bool = False
    error: Optional[str] = None


def own_text_nodes(p) -> list:
    """w:t elements that belong to this paragraph (not to a nested textbox paragraph)."""
    if p.tag == a("p"):
        return list(p.iter(a("t")))
    nodes = []
    for t in p.iter(w("t")):
        anc = t.getparent()
        while anc is not None and anc.tag != w("p"):
            anc = anc.getparent()
        if anc is p:
            nodes.append(t)
    return nodes


def in_fallback(el) -> bool:
    anc = el.getparent()
    while anc is not None:
        if anc.tag == f"{{{MC_NS}}}Fallback":
            return True
        anc = anc.getparent()
    return False


def location_of(part_name: str, p) -> str:
    stem = Path(part_name).stem
    if SLIDE_PART.fullmatch(part_name):
        return part_name
    base = "body" if stem == "document" else re.sub(r"\d+$", "", stem)
    extras = []
    anc = p.getparent()
    while anc is not None:
        if anc.tag == w("txbxContent") and "textbox" not in extras:
            extras.append("textbox")
        if anc.tag == w("tbl") and "table" not in extras:
            extras.append("table")
        anc = anc.getparent()
    return "/".join([base] + extras)


def apply_matches(nodes: list, matches: list[tuple[int, int, str]]) -> None:
    """Apply (start, end, replacement) edits to text spread across w:t nodes.
    The replacement goes into the node where the match starts; the rest of the
    match is trimmed from later nodes. Run formatting is never touched."""
    orig = [n.text or "" for n in nodes]
    texts = list(orig)
    offs, pos = [], 0
    for t in orig:
        offs.append(pos)
        pos += len(t)
    for s, e, new in sorted(matches, reverse=True):
        first = next(k for k in range(len(orig)) if offs[k] <= s < offs[k] + len(orig[k]))
        started = False
        for k in range(first, len(orig)):
            ns, ne = offs[k], offs[k] + len(orig[k])
            if ns >= e:
                break
            a, b = max(s, ns) - ns, min(e, ne) - ns
            texts[k] = texts[k][:a] + (new if not started else "") + texts[k][b:]
            started = True
    for node, before, after in zip(nodes, orig, texts):
        if before != after:
            node.text = after
            node.set(XML_SPACE, "preserve")


def delete_or_clear(p, nodes: list) -> str:
    """Remove a paragraph, unless removing it would break the document
    (only paragraph in a cell or textbox, carries a section break, or holds a
    drawing). In those cases the text is cleared and the paragraph is kept."""
    parent = p.getparent()
    siblings = [c for c in parent if c.tag == p.tag]
    if p.tag == a("p") and len(siblings) == 1:
        # A slide text body must keep at least one paragraph. Remove its links too.
        for child in list(p):
            if child.tag != a("pPr"):
                p.remove(child)
        return "cleared text"
    keep = (
        (parent.tag in (w("tc"), w("txbxContent")) and len(siblings) == 1)
        or p.find(f"{w('pPr')}/{w('sectPr')}") is not None
        or p.find(f".//{w('drawing')}") is not None
        or p.find(f".//{w('pict')}") is not None
    )
    if keep:
        for n in nodes:
            n.text = ""
        return "cleared text"
    parent.remove(p)
    return "removed paragraph"


def serialize(raw: bytes, root) -> bytes:
    m = re.match(rb"\s*<\?xml[^>]*\?>\s*", raw)
    head = m.group(0) if m else b""
    return head + etree.tostring(root, encoding="UTF-8", xml_declaration=False)


# --------------------------------------------------------------------------
# Processing
# --------------------------------------------------------------------------
def log_hyperlink(res: FileResult, location: str, rule: Rule) -> None:
    res.pair_hits[rule.pair_id] += 1
    res.events.append(Event(location, "hyperlink", rule.pair_id, rule.old, rule.new, "replaced"))


def process_hyperlink_relationships(root, part_name: str, engine: Engine, res: FileResult) -> bool:
    """Edit only complete external hyperlink targets, never other relationships."""
    changed = False
    for rel in root.iter(f"{{{REL_NS}}}Relationship"):
        if rel.get("Type") not in HYPERLINK_TYPES or rel.get("TargetMode") != "External":
            continue
        rule = engine.url_rules.get(rel.get("Target", ""))
        if rule is not None:
            rel.set("Target", rule.new)
            log_hyperlink(res, f"{part_name}#{rel.get('Id', '')}", rule)
            changed = True
    return changed


def hyperlink_target_span(code: str) -> Optional[tuple[int, int]]:
    """Locate the address operand, excluding quotes, switches and tooltips."""
    tokens = list(re.finditer(r'"(?:\\.|[^"\\])*"|[^\s"]+', code))
    if not tokens or tokens[0].group().upper() != "HYPERLINK":
        return None
    # Do not edit malformed instructions that the tokenizer only partly consumed.
    end = 0
    for token in tokens:
        if code[end:token.start()].strip():
            return None
        end = token.end()
    if code[end:].strip():
        return None
    target = None
    i = 1
    while i < len(tokens):
        token = tokens[i]
        value = token.group()
        if value.startswith("\\"):
            if value.lower() in ("\\l", "\\o", "\\t", "\\*"):
                i += 2
                if i > len(tokens):
                    return None
                continue
            if value.lower() in ("\\m", "\\n"):
                i += 1
                continue
            return None
        if target is not None:
            return None
        quoted = value.startswith('"')
        target = (token.start() + int(quoted), token.end() - int(quoted))
        i += 1
    return target


def complex_field_instructions(root):
    """Gather split instruction runs, keeping nested fields and text boxes apart."""
    stack = []

    def walk(element):
        # These are separate text stories and cannot share a field's run sequence.
        if element is not root and element.tag in (w("txbxContent"), w("footnote"), w("endnote")):
            yield from complex_field_instructions(element)
            return
        if element.tag == w("fldChar"):
            kind = element.get(w("fldCharType"))
            if kind == "begin":
                if stack and stack[-1]["instruction"]:
                    stack[-1]["nested"] = True
                stack.append({"nodes": [], "instruction": True, "nested": False})
            elif kind == "separate" and stack:
                stack[-1]["instruction"] = False
            elif kind == "end" and stack:
                field = stack.pop()
                yield field["nodes"], not field["nested"]
        elif element.tag == w("instrText"):
            if stack and stack[-1]["instruction"]:
                stack[-1]["nodes"].append(element)
            else:
                yield [element], False
        for child in element:
            yield from walk(child)

    yield from walk(root)
    for field in stack:
        yield field["nodes"], False


def process_hyperlink_fields(root, part_name: str, engine: Engine, res: FileResult) -> bool:
    changed = False

    def edit(code, element, complete=True):
        span = hyperlink_target_span(code) if complete else None
        rule = engine.url_rules.get(code[span[0]:span[1]]) if span else None
        if rule is not None:
            if not in_fallback(element):
                log_hyperlink(res, f"{part_name}/hyperlink field", rule)
            return span[0], span[1], rule.new
        if not in_fallback(element) and (engine.regex.search(code) or any(url in code for url in engine.url_rules)):
            res.warnings.append(
                f"{part_name}: field instruction not changed; review manually: {code.strip()[:160]!r}"
            )
        return None

    for field in root.iter(w("fldSimple")):
        code = field.get(w("instr")) or ""
        match = edit(code, field)
        if match:
            start, end, new = match
            field.set(w("instr"), code[:start] + new + code[end:])
            changed = True
    for nodes, complete in complex_field_instructions(root):
        if not nodes:
            continue
        code = "".join(node.text or "" for node in nodes)
        match = edit(code, nodes[0], complete)
        if match:
            apply_matches(nodes, [match])
            changed = True
    return changed


def process_part(root, part_name: str, engine: Engine, res: FileResult) -> bool:
    changed = False
    snippet_events: list[Event] = []

    for p in list(root.iter(paragraph_tag(part_name))):
        nodes = own_text_nodes(p)
        if not nodes:
            continue
        full = "".join(n.text or "" for n in nodes)
        fallback = in_fallback(p)
        loc = location_of(part_name, p)

        matches = list(engine.regex.finditer(full))
        if matches:
            remove = [m for m in matches if engine.rule_for(m).action == "remove"]
            if remove and len(remove) == len(matches):
                rule = engine.rule_for(remove[0])
                action = delete_or_clear(p, nodes)
                changed = True
                if not fallback:
                    res.pair_hits[rule.pair_id] += 1
                    snippet_events.append(Event(loc, rule.parameter, rule.pair_id, full.strip()[:200], "", action))
                continue
            if remove:
                res.warnings.append(
                    f"{loc}: paragraph matches removal and replacement rules; "
                    f"kept paragraph and applied replacements; review manually: {full.strip()[:120]!r}"
                )
                matches = [m for m in matches if engine.rule_for(m).action != "remove"]
            edits = []
            for m in matches:
                rule = engine.rule_for(m)
                new = replacement_text(m.group(0), rule.new, engine.preserve_case)
                edits.append((m.start(), m.end(), new))
                if not fallback:
                    res.pair_hits[rule.pair_id] += 1
                    snippet_events.append(Event(loc, rule.parameter, rule.pair_id, m.group(0), new, "replaced"))
            if edits:
                apply_matches(nodes, edits)
                changed = True
            full = "".join(n.text or "" for n in nodes)

        if engine.leftover_regex and not fallback and p.getparent() is not None:
            masked = engine.new_mask.sub(lambda m: "#" * len(m.group(0)), full) if engine.new_mask else full
            for m in engine.leftover_regex.finditer(masked):
                a, b = max(0, m.start() - 30), min(len(full), m.end() + 30)
                res.leftovers.append((loc, full[m.start():m.end()], full[a:b].strip()))

    changed = process_hyperlink_fields(root, part_name, engine, res) or changed

    if root.find(f".//{w('ins')}") is not None or root.find(f".//{w('del')}") is not None:
        msg = "document has pending tracked changes; accept or reject them in Word first for best results"
        if msg not in res.warnings:
            res.warnings.append(msg)

    res.events.extend(snippet_events)
    return changed


def process_docx(src: Path, dst: Optional[Path], rel: Path, out_rel: Path, engine: Engine) -> FileResult:
    res = FileResult(rel, out_rel)
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        with zipfile.ZipFile(src) as zin:
            infos = zin.infolist()
            new_parts: dict[str, bytes] = {}
            for info in infos:
                part = info.filename
                is_relationships = part.endswith(".rels") and (
                    part.startswith("word/") or SLIDE_PART.fullmatch(part.replace("/_rels/", "/")[:-5])
                )
                if not (TEXT_PART.match(part) or SLIDE_PART.fullmatch(part) or is_relationships):
                    continue
                raw = zin.read(info.filename)
                root = etree.fromstring(raw, parser)
                changed = (process_hyperlink_relationships(root, info.filename, engine, res)
                           if is_relationships else process_part(root, info.filename, engine, res))
                if changed:
                    new_parts[info.filename] = serialize(raw, root)
            res.changed = bool(new_parts)

            if dst is not None:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not new_parts:
                    shutil.copyfile(src, dst)
                else:
                    with zipfile.ZipFile(dst, "w") as zout:
                        for info in infos:
                            zout.writestr(info, new_parts.get(info.filename, zin.read(info.filename)))
    except (zipfile.BadZipFile, etree.XMLSyntaxError, KeyError) as exc:
        res.error = f"could not process: {exc}"
    return res


# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------
@dataclass
class RunResult:
    results: list[FileResult]
    skipped: list[tuple[Path, str]]
    log_rows: list[dict]
    unmatched_pairs: list[str]


LOG_COLUMNS = ["file", "location", "parameter", "old_value", "new_value", "count", "action"]


def _resolve(path: str, base: Path) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ConfigError("folder paths must be non-empty text")
    p = Path(path).expanduser()
    return (p if p.is_absolute() else base / p).resolve()


def ignore_patterns(cfg: dict) -> list[str]:
    patterns = cfg.get("ignore_files", [])
    if patterns is None:
        return []
    if not isinstance(patterns, list):
        raise ConfigError("ignore_files must be a list of filenames or wildcard patterns")
    normalized = []
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.strip():
            raise ConfigError("ignore_files entries must be non-empty text")
        pattern = pattern.replace("\\", "/")
        if pattern.startswith("/") or re.match(r"^[A-Za-z]:/", pattern) or ".." in pattern.split("/"):
            raise ConfigError("ignore_files paths must be relative to the input folder")
        if pattern.startswith("./"):
            pattern = pattern[2:]
        if not pattern or pattern.endswith("/"):
            raise ConfigError("use a filename or pattern such as 'Archive/*' in ignore_files")
        normalized.append(pattern)
    return normalized


def matching_ignore(rel: Path, patterns: list[str]) -> Optional[str]:
    for pattern in patterns:
        candidate = rel.as_posix() if "/" in pattern else rel.name
        if fnmatch.fnmatchcase(candidate.casefold(), pattern.casefold()):
            return pattern
    return None


def run(cfg: dict, base_dir: Path, dry_run: bool = False, force: bool = False,
        out: Callable[[str], None] = print) -> RunResult:
    # force is retained for compatibility; matching output files are always overwritten.
    input_dir = _resolve(cfg.get("input_dir", "./input"), base_dir)
    if not input_dir.is_dir():
        raise ConfigError(f"input_dir does not exist: {input_dir}")
    if not input_dir.name:
        raise ConfigError("choose a document folder, not the filesystem root")
    configured_output = cfg.get("output_dir")
    output_dir = (_resolve(configured_output, base_dir) if configured_output is not None
                  else input_dir.with_name(input_dir.name + " Output"))
    output_dir = output_dir.resolve()
    if (output_dir == input_dir or input_dir in output_dir.parents
            or output_dir in input_dir.parents):
        raise ConfigError("input_dir and output_dir must be separate folders; neither may contain the other")
    if output_dir.exists() and not output_dir.is_dir():
        raise ConfigError(f"output_dir is not a folder: {output_dir}")

    options = cfg.get("options") or {}
    ignored_patterns = ignore_patterns(cfg)
    rules, pairs = build_rules(cfg)
    terms = cfg.get("leftover_terms") or []
    if not isinstance(terms, list) or any(not isinstance(term, str) for term in terms):
        raise ConfigError("leftover_terms must be a list of text strings")
    engine = Engine(rules, pairs, bool(options.get("case_sensitive", False)),
                    bool(options.get("whole_word", True)), terms,
                    bool(options.get("preserve_case", True)))
    out(f"Input:  {input_dir}")
    out(f"Output: {output_dir}" + (" (preview only)" if dry_run else ""))

    results: list[FileResult] = []
    skipped: list[tuple[Path, str]] = []
    planned = []
    destinations: dict[str, Path] = {}
    for f in sorted(input_dir.rglob("*")):
        if f.is_dir():
            continue
        rel = f.relative_to(input_dir)
        if f.name.startswith("~$"):
            skipped.append((rel, "temporary Office lock file"))
        elif f.suffix.lower() not in SUPPORTED_EXTENSIONS:
            skipped.append((rel, "unsupported file type"))
        else:
            ignored_by = matching_ignore(rel, ignored_patterns)
            if ignored_by is not None:
                skipped.append((rel, f"ignored by ignore_files: {ignored_by}"))
                continue
            new_name = engine.rename(f.name)
            if Path(new_name).name != new_name or "/" in new_name or "\\" in new_name:
                raise ConfigError(f"replacement creates an invalid file name: {new_name!r}")
            out_rel = rel.with_name(new_name)
            key = str(out_rel).casefold()
            if key in destinations:
                raise ConfigError(f"output filename collision: {destinations[key]} and {rel} both become {out_rel}")
            destinations[key] = rel
            planned.append((f, rel, out_rel))
    for f, rel, out_rel in planned:
        dst = None if dry_run else output_dir / out_rel
        results.append(process_docx(f, dst, rel, out_rel, engine))

    # Build the log (one row per distinct change per file and location).
    grouped: Counter = Counter()
    for r in results:
        for e in r.events:
            grouped[(str(r.rel), e.location, e.parameter, e.old, e.new, e.action)] += 1
        if r.out_rel != r.rel:
            grouped[(str(r.rel), "file name", "filename", r.rel.name, r.out_rel.name, "renamed")] += 1
    log_rows = [dict(zip(LOG_COLUMNS, (*k[:5], n, k[5]))) for k, n in grouped.items()]

    leftover_rows = [
        {"file": str(r.rel), "location": loc, "term": term, "context": ctx}
        for r in results for (loc, term, ctx) in r.leftovers
    ]

    totals: Counter = Counter()
    for r in results:
        totals.update(r.pair_hits)
    unmatched = [p.label for p in pairs.values() if p.expect_match and totals[p.pair_id] == 0]

    if not dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)
        with open(output_dir / "change_log.csv", "w", newline="", encoding="utf-8-sig") as fh:
            wr = csv.DictWriter(fh, fieldnames=LOG_COLUMNS)
            wr.writeheader()
            wr.writerows(log_rows)
        with open(output_dir / "leftovers.csv", "w", newline="", encoding="utf-8-sig") as fh:
            wr = csv.DictWriter(fh, fieldnames=["file", "location", "term", "context"])
            wr.writeheader()
            wr.writerows(leftover_rows)
        with open(output_dir / "skipped_files.csv", "w", newline="", encoding="utf-8-sig") as fh:
            wr = csv.DictWriter(fh, fieldnames=["file", "reason"])
            wr.writeheader()
            wr.writerows({"file": str(rel), "reason": reason} for rel, reason in skipped)

    report(results, skipped, log_rows, leftover_rows, unmatched, dry_run, output_dir, out)
    return RunResult(results, skipped, log_rows, unmatched)


def report(results, skipped, log_rows, leftover_rows, unmatched, dry_run, output_dir, out) -> None:
    if dry_run and log_rows:
        out("\nChanges that would be made:")
        by_file: dict[str, list[dict]] = defaultdict(list)
        for row in log_rows:
            by_file[row["file"]].append(row)
        for name, rows in by_file.items():
            out(f"  {name}")
            for row in rows:
                if row["action"] == "replaced" or row["action"] == "renamed":
                    out(f"    [{row['location']}] {row['parameter']}: {row['old_value']!r} -> {row['new_value']!r} (x{row['count']})")
                else:
                    out(f"    [{row['location']}] {row['parameter']}: {row['action']}: {row['old_value']!r} (x{row['count']})")

    errors = [r for r in results if r.error]
    changed = [r for r in results if r.changed and not r.error]
    out("\nSummary" + (" (dry run, nothing written)" if dry_run else ""))
    out(f"  files processed:  {len(results) - len(errors)}")
    out(f"  files changed:    {len(changed)}")
    out(f"  files unchanged:  {len(results) - len(errors) - len(changed)}")
    out(f"  total changes:    {sum(row['count'] for row in log_rows)}")
    if skipped:
        out(f"  skipped:          {len(skipped)}")
        for rel, why in skipped:
            out(f"    {rel}: {why}")
    if any(reason.startswith("ignored by ignore_files:") for _, reason in skipped):
        out("  Ignored documents are not copied. Existing outputs from earlier runs are not removed.")

    warn = [(r.rel, m) for r in results for m in r.warnings]
    if errors or warn or unmatched or leftover_rows:
        out("\nReview needed")
    for r in errors:
        out(f"  ERROR {r.rel}: {r.error}")
    for label in unmatched:
        out(f"  NO FILE matched: {label}")
    for rel, msg in warn:
        out(f"  WARNING {rel}: {msg}")
    if leftover_rows:
        out(f"  LEFTOVERS: {len(leftover_rows)} possible missed spots" + ("" if dry_run else f" (see {output_dir / 'leftovers.csv'})"))
        for row in leftover_rows[:20]:
            out(f"    {row['file']} [{row['location']}] {row['term']!r}: ...{row['context']}...")
        if len(leftover_rows) > 20:
            out("    (more in leftovers.csv)")
    else:
        out("\nLeftover scan: nothing suspicious found.")
    if not dry_run:
        out(f"\nOutput: {output_dir}\nLog:    {output_dir / 'change_log.csv'}")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Apply a replacement list to Word documents.")
    ap.add_argument("--config", default="config.yaml", help="path to config file (default: config.yaml)")
    ap.add_argument("--dry-run", action="store_true", help="report changes, write nothing")
    ap.add_argument("--force", action="store_true", help="accepted for compatibility; existing output files are overwritten by default")
    ap.add_argument("--input", help="source folder name or path (overrides input_dir)")
    ap.add_argument("--output", help="output folder name or path (default: input folder name + ' Output')")
    args = ap.parse_args(argv)

    cfg_path = Path(args.config).resolve()
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if args.input:
            cfg["input_dir"] = args.input
        if args.output:
            cfg["output_dir"] = args.output
        run(cfg, cfg_path.parent, dry_run=args.dry_run, force=args.force)
    except (ConfigError, FileNotFoundError, yaml.YAMLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
