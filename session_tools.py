"""Document inspection, conservative session removal, and optional URL checks."""
import concurrent.futures
import http.client
import ipaddress
import re
import socket
import ssl
import zipfile
from pathlib import Path
from urllib.parse import urlsplit, urljoin
from lxml import etree
import update_docs as updater

W = updater.w
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REGISTER = re.compile(r'\b(?:register|join)\s+here\b', re.I)
APPROVING = re.compile(r'\bapproving\b.*\b(?:session|info)\b|\b(?:session|info)\b.*\bapproving\b', re.I)

def text(element):
    tag = updater.a('t') if element.tag.startswith('{' + updater.DRAWING_NS + '}') else W('t')
    return ''.join(t.text or '' for t in element.iter(tag))


def content_part(part):
    return (part.startswith('word/') and part.endswith('.xml')) or updater.SLIDE_PART.fullmatch(part)


def slide_links(root, relationships, part):
    links = []
    click = updater.a('hlinkClick')
    # A link can wrap several formatted runs, or belong to the whole shape.
    for prop in root.iter('{http://schemas.openxmlformats.org/presentationml/2006/main}cNvPr'):
        shape = prop.getparent().getparent()
        for link in prop.findall(click):
            url = relationships.get(link.get('{'+R+'}id'))
            if url:
                label = ' '.join(text(p) for p in shape.iter(updater.a('p'))).strip()
                label = label or prop.get('descr') or prop.get('name', '')
                links.append({'url':url, 'registration':bool(REGISTER.search(label)),
                              'context':label, 'location':part})
    previous = ''
    for paragraph in root.iter(updater.a('p')):
        context = (previous + ' | ' + text(paragraph)).strip(' |')
        groups = []
        for run in paragraph:
            target = run.find('./' + updater.a('rPr') + '/' + click)
            url = relationships.get(target.get('{'+R+'}id')) if target is not None else None
            if groups and groups[-1][0] == url:
                groups[-1][1] += text(run)
            else:
                groups.append([url, text(run)])
        for url, label in groups:
            if url:
                links.append({'url':url, 'registration':bool(REGISTER.search(label)),
                              'context':context, 'location':part})
        if text(paragraph).strip():
            previous = text(paragraph)
    return links

def dedicated_approving(name):
    return bool(re.search(r'approving.*(?:session|follow.up)|email to approvers', Path(name).stem, re.I))

def inspect_document(path, slide_warnings=None):
    links = []
    with zipfile.ZipFile(path) as archive:
        for part in archive.namelist():
            if not content_part(part): continue
            root = etree.fromstring(archive.read(part), etree.XMLParser(resolve_entities=False, no_network=True))
            relpart = str(Path(part).parent / '_rels' / (Path(part).name + '.rels'))
            relationships = {}
            if relpart in archive.namelist():
                relroot = etree.fromstring(archive.read(relpart), etree.XMLParser(resolve_entities=False, no_network=True))
                relationships = {r.get('Id'): r.get('Target') for r in relroot if r.get('Type') in updater.HYPERLINK_TYPES and r.get('TargetMode') == 'External'}
            if updater.SLIDE_PART.fullmatch(part):
                if slide_warnings is not None:
                    wording = [text(p).strip() for p in root.iter(updater.a('p'))]
                    if any(re.fullmatch(TIME + r'(?:\s*[–—-]\s*' + TIME + ')?', t, re.I) for t in wording):
                        dates = [t for t in wording if re.search(DATE + '$', t, re.I)]
                        if dates:
                            slide_warnings.append(f"{part}: review dates and times in separate text boxes "
                                                  f"({', '.join(dates)}). Use separate replacement rows for these boxes.")
                links.extend(slide_links(root, relationships, part))
                continue
            previous = ''
            for paragraph in root.iter(updater.paragraph_tag(part)):
                wording = text(paragraph)
                context = (previous + ' | ' + wording).strip(' |')
                for link in paragraph.iter(W('hyperlink')):
                    url = relationships.get(link.get('{'+R+'}id'))
                    if url:
                        links.append({'url': url, 'registration': bool(REGISTER.search(text(link))), 'context': context, 'location': part})
                for field in paragraph.iter(W('fldSimple')):
                    code = field.get(W('instr'), '')
                    span = updater.hyperlink_target_span(code)
                    if span: links.append({'url':code[slice(*span)], 'registration':bool(REGISTER.search(text(field))), 'context':context, 'location':part})
                for nodes, complete in updater.complex_field_instructions(paragraph):
                    code = ''.join(n.text or '' for n in nodes)
                    span = updater.hyperlink_target_span(code)
                    if span and complete:
                        links.append({'url':code[slice(*span)], 'registration':bool(REGISTER.search(wording)), 'context':context, 'location':part})
                if wording.strip(): previous = wording
    return links

SEMESTER = re.compile(r'\b(?:spring|summer|fall|winter)[ \t\u00a0]+20\d{2}\b', re.I)
MONTH = r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?'
DATE = rf'\b{MONTH}\s+(?:[12]\d|3[01]|[1-9])\b(?:,?\s+20\d{{2}}\b)?'
TIME = r'(?:\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?|(?=\s*[–—-]))|noon|midnight)'
SESSION_DATE = re.compile(
    rf'(?:\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+)?'
    rf'{DATE}(?:\s*[,|]\s*|\s+at\s+|\s+){TIME}(?:\s*(?:[–—-]|\bto\b)\s*{TIME})?',
    re.I,
)
APPLICATION_DATE = re.compile(
    rf'\b(?P<label>applications?\s+(?:open(?:ing)?|clos(?:e|es|ing)|deadline|due))'
    rf'\s*(?::|\bon\b|\bis\b)?\s*(?P<date>{DATE})', re.I,
)
APPLICATION_RANGE = re.compile(
    rf'\bapplication (?:period|window)\b[^.!?]{{0,90}}?'
    rf'(?P<opening>{DATE})\s*(?:[–—-]|\bto\b|\bthrough\b)\s*(?P<closing>{DATE})',
    re.I,
)
SESSION_HEADING = re.compile(r'\b(?:applying|approving)\b', re.I)
PROGRAM_SESSION_HEADING = re.compile(
    r'\s*(?:Education Assistance\s*:\s*)?(?:Applying|Approving)\s+'
    r'(?:for\s+)?TAP\s+(?:and|&)\s+STRAP(?:\s*\([^)]*\))?\s*', re.I,
)


def session_heading(wording):
    """Recognize session headings, including TAP/STRAP titles without 'session'."""
    marker = SESSION_HEADING.search(wording)
    if marker and (re.search(r'\bsessions?\b', wording, re.I)
                   or PROGRAM_SESSION_HEADING.fullmatch(wording)):
        return marker
    return None


def approving_session_key(value):
    """Identify a session by its calendar date and times, independent of spelling."""
    date = re.search(rf'({MONTH})\s+(\d{{1,2}})(?:,?\s+(20\d{{2}}))?', value, re.I)
    months = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec']
    month = months.index(date[1][:3].lower()) + 1
    clock_text = value[date.end():].lower().replace('.', '')
    clock_text = re.sub(r'noon', '12pm', clock_text)
    clock_text = re.sub(r'midnight', '12am', clock_text)
    times = list(re.finditer(r'(\d{1,2})(?::(\d{2}))?\s*([ap]m)?', clock_text))
    meridian = next((item[3] for item in reversed(times) if item[3]), None)
    minutes = []
    for item in times:
        hour = int(item[1])
        period = item[3] or meridian
        if period:
            hour = hour % 12 + (12 if period == 'pm' else 0)
        minutes.append(hour * 60 + int(item[2] or 0))
    return (int(date[3] or 0), month, int(date[2]), *minutes)


def detect_old_fields(documents, mode, include_approving=True):
    """Collect exact source strings with one example of where each appeared."""
    candidates = {}

    def add(label, value, name, context):
        group = candidates.setdefault(label, {})
        key = ' '.join(value.split()).casefold()
        if key not in group:
            group[key] = {'value': value, 'file': name, 'context': context, 'sources': []}
        source = {'file': name, 'location': location, 'context': context}
        if source not in group[key]['sources']:
            group[key]['sources'].append(source)

    def semesters(wording, name):
        for match in SEMESTER.finditer(wording):
            add('Semester name and year', match.group(), name, wording)

    unreadable = []
    for name, path in documents:
        try:
            with zipfile.ZipFile(path) as archive:
                parts = []
                for part in archive.namelist():
                    if not content_part(part):
                        continue
                    root = etree.fromstring(
                        archive.read(part), etree.XMLParser(resolve_entities=False, no_network=True)
                    )
                    parts.append((part, [text(p) for p in root.iter(updater.paragraph_tag(part)) if not updater.in_fallback(p)]))
        except (OSError, etree.XMLSyntaxError, zipfile.BadZipFile):
            unreadable.append(name)
            continue
        location = 'Filename'
        semesters(Path(name).stem, name)
        for part, paragraphs in parts:
            role = None
            heading = ''
            applying = {}
            for paragraph_index, wording in enumerate(paragraphs, 1):
                location = f'{part}, paragraph {paragraph_index}'
                semesters(wording, name)
                for match in APPLICATION_RANGE.finditer(wording):
                    for kind in ('opening', 'closing'):
                        add(f'Application {kind} date', match[kind], name, wording)
                for match in APPLICATION_DATE.finditer(wording):
                    kind = 'opening' if 'open' in match['label'].lower() else 'closing'
                    add(f'Application {kind} date', match['date'], name, wording)
                if mode != 'tap' or not wording.strip():
                    continue
                marker = session_heading(wording)
                if marker:
                    role = marker.group().lower()
                    heading = wording
                dates = list(SESSION_DATE.finditer(wording))
                if role and dates:
                    for match in dates:
                        value = match.group().strip()
                        context = f'{heading} | {wording}' if heading != wording else wording
                        if role == 'applying':
                            applying.setdefault(value.casefold(), (value, context))
                        elif include_approving:
                            add('Approving session: date and time', value, name, context)
                elif not marker and not REGISTER.search(wording):
                    role = None
            for index, (value, context) in enumerate(applying.values(), 1):
                if index <= 2:
                    add(f'Applying session {index}: date and time', value, name, context)
    approving = candidates.pop('Approving session: date and time', {})
    sessions = {}
    for variant, candidate in approving.items():
        key = approving_session_key(candidate['value'])
        sessions.setdefault(key, {})[variant] = candidate
    approving_sessions = []
    for index, (key, variants) in enumerate(sorted(sessions.items()), 1):
        label = f'Approving session {index}: date and time'
        candidates[label] = variants
        approving_sessions.append({'label': label, 'key': '-'.join(map(str, key))})
    return {
        'approving_sessions': approving_sessions,
        'candidates': {label: list(group.values()) for label, group in candidates.items()},
        'unreadable': unreadable,
    }


def remove_selected_sessions(path, removals, *, all_approving=False):
    """Remove standalone session entries, including the hyperlink inside them."""
    wanted = {
        role: {approving_session_key(value) for item in removals if item['role'] == role
               for value in item['values']}
        for role in ('applying', 'approving')
    }
    changes, errors, updated = [], [], {}
    with zipfile.ZipFile(path) as archive:
        for part in archive.namelist():
            if not content_part(part):
                continue
            raw = archive.read(part)
            root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
            role = None
            heading = None
            groups = {}
            changed = False
            for paragraph in list(root.iter(updater.paragraph_tag(part))):
                if updater.in_fallback(paragraph):
                    continue
                wording = text(paragraph)
                marker = session_heading(wording)
                if marker:
                    role = marker.group().lower()
                    heading = None
                    if not SESSION_DATE.search(wording) and len(wording.strip()) < 180 and not re.search(r'[.!?]\s', wording):
                        heading = paragraph
                        groups[heading] = {'total':0, 'removed':0}
                matches = list(SESSION_DATE.finditer(wording))
                if heading is not None and matches:
                    groups[heading]['total'] += 1
                keys = [approving_session_key(match.group()) for match in matches]
                selected = set(keys) if all_approving and role == 'approving' else wanted.get(role, set())
                if role is None and any(key in wanted['applying'] | wanted['approving'] for key in keys):
                    errors.append('Cannot identify the session type for removal. Review or skip this document: ' + wording)
                elif any(key in selected for key in keys):
                    remainder = SESSION_DATE.sub('', wording)
                    remainder = REGISTER.sub('', remainder)
                    standalone = not remainder.strip(' \t\r\n\u00a0\u200b•·()[]:;,.–—-')
                    has_drawing = paragraph.find('.//' + W('drawing')) is not None or paragraph.find('.//' + W('pict')) is not None
                    if not standalone or has_drawing or any(key not in selected for key in keys):
                        errors.append('Session removal shares a paragraph with other content. Review or skip this document: ' + wording)
                    else:
                        action = updater.delete_or_clear(paragraph, updater.own_text_nodes(paragraph))
                        if action == 'cleared text':
                            for child in list(paragraph):
                                if child.tag not in (W('pPr'), updater.a('pPr')):
                                    paragraph.remove(child)
                        changes.append({'location':part, 'old_value':wording, 'new_value':'',
                                        'parameter':role.title() + ' session', 'action':action, 'count':1})
                        if heading is not None:
                            groups[heading]['removed'] += 1
                        changed = True
                if wording.strip() and not marker and not matches and not REGISTER.search(wording):
                    role = None
                    heading = None
            for header, counts in groups.items():
                if counts['removed'] and counts['removed'] == counts['total']:
                    old = text(header)
                    action = updater.delete_or_clear(header, updater.own_text_nodes(header))
                    changes.append({'location':part, 'old_value':old, 'new_value':'',
                                    'parameter':'Session heading', 'action':action, 'count':1})
            if changed:
                updated[part] = updater.serialize(raw, root)
        if updated:
            temporary = path.with_suffix('.staging')
            with zipfile.ZipFile(temporary, 'w') as output:
                for entry in archive.infolist():
                    output.writestr(entry, updated.get(entry.filename, archive.read(entry.filename)))
    if updated:
        temporary.replace(path)
    return changes, errors


def remove_approving_sections(path):
    if path.suffix.lower() == '.pptx':
        return remove_selected_sessions(path, [], all_approving=True)
    changes, errors, updated = [], [], {}
    with zipfile.ZipFile(path) as archive:
        for part in archive.namelist():
            if not content_part(part): continue
            raw = archive.read(part)
            root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
            removed = set()
            for paragraph in list(root.iter(updater.paragraph_tag(part))):
                wording = text(paragraph).strip()
                legacy_heading = APPROVING.search(wording)
                marker = session_heading(wording)
                if not (legacy_heading or (marker and marker.group().lower() == 'approving')) or re.search(r'recording|recorded|past ', wording, re.I): continue
                # Only a short heading followed directly by registration/date paragraphs
                # establishes a safe removable block. Narrative mentions need review.
                siblings = list(paragraph.itersiblings())
                block = [paragraph]
                found = False
                if len(wording) < 180 and not re.search(r'[.!?]\s', wording):
                    for sibling in siblings:
                        if sibling.tag != paragraph.tag: break
                        s = text(sibling).strip()
                        if not s: block.append(sibling); continue
                        if REGISTER.search(s): block.append(sibling); found = True
                        else: break
                if found:
                    for item in block:
                        if item in removed: continue
                        old = text(item)
                        updater.delete_or_clear(item, updater.own_text_nodes(item))
                        removed.add(item)
                        if old.strip(): changes.append({'location':part,'old_value':old,'new_value':'','parameter':'Approving session','action':'removed paragraph','count':1})
                elif legacy_heading:
                    errors.append('Approving-session text needs manual review or this document must be skipped: ' + wording)
            if removed: updated[part] = updater.serialize(raw, root)
        if updated:
            temporary = path.with_suffix('.staging')
            with zipfile.ZipFile(temporary, 'w') as output:
                for entry in archive.infolist(): output.writestr(entry, updated.get(entry.filename, archive.read(entry.filename)))
    if updated: temporary.replace(path)
    return changes, errors

def check_url(url):
    """Connect only to public HTTP(S) addresses, rechecking every redirect."""
    original = url
    try:
        for _ in range(6):
            parsed = urlsplit(url)
            if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password:
                return {'url':original,'status':"Couldn't verify",'detail':'Not a public HTTP(S) link'}
            port = parsed.port or (443 if parsed.scheme == 'https' else 80)
            if port not in (80,443): raise ValueError('Nonstandard port')
            addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                raise ValueError('Private or local address is not checked')
            connection = http.client.HTTPConnection(parsed.hostname, port, timeout=5)
            sock = socket.create_connection((addresses[0][4][0],port), timeout=5)
            if parsed.scheme == 'https':
                try: sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parsed.hostname)
                except Exception: sock.close(); raise
            connection.sock = sock
            try:
                target = parsed.path or '/'
                if parsed.query: target += '?' + parsed.query
                connection.request('GET', target, headers={'User-Agent':'SemesterUpdater-LinkCheck/1.0', 'Range':'bytes=0-0'})
                response = connection.getresponse()
                status = response.status
                location = response.getheader('Location')
            finally: connection.close()
            if status in (301,302,303,307,308) and location:
                url = urljoin(url, location); continue
            state = 'Working' if 200 <= status < 300 else 'Broken' if status in (404,410) else "Couldn't verify"
            return {'url':original,'status':state,'detail':f'HTTP {status}'}
        raise ValueError('Too many redirects')
    except Exception as exc:
        return {'url':original,'status':"Couldn't verify",'detail':str(exc)}

def check_links(links):
    grouped = {}
    for link in links: grouped.setdefault(link['url'],set()).add(link['file'])
    if len(grouped) > 200: raise ValueError('Check a smaller batch: maximum 200 unique URLs.')
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        return [{**result,'files':sorted(grouped[result['url']])} for result in pool.map(check_url, grouped)]
