# Semester Updater

Apply a list of text replacements to Word (.docx) and PowerPoint (.pptx) files in a folder you choose.
Original files stay in that folder; updated copies and reports go to a separate
output folder. Subfolders are supported.
Download files from SharePoint before running, and upload reviewed copies yourself.

## Open the local app

Double-click **Start Updater.command** in this project folder. It opens the app
in your normal browser. Keep the launcher window open while using it; close it
when finished. If using Terminal, `python ui_app.py` starts the same interface.
The command-line updater still works as before.

### Everyday workflow

1. **Choose a folder** anywhere on your computer. You do not need to move it into
   this project. The folder name becomes the suggested output name.
2. Choose **TAP / STRAP** for labeled starter rows, or **Custom updates** for a
   blank table. Fill in old and new text or URLs and optionally add a label.
   Check **Update filenames** on the rules that should also rename documents.
3. Enter skip patterns or expand **Choose individual documents** and deselect
   files. A file excluded by a pattern stays skipped until you remove the pattern.
4. Click **Preview changes**. Review replacements, renamed files, no-match
   warnings, tracked changes, and skipped files. Changing settings requires a new
   preview before downloading.
5. Click **Download updated folder**. Unzip the download to get the updated Office
   files and CSV reports in the folder name you chose. The browser controls the
   download location; this interface does not overwrite a source or prior output
   folder on disk. Each generated ZIP contains only the current batch.

Original documents are never modified. The app listens only on `127.0.0.1`,
processes temporary local copies, and does not send documents to a cloud service.
One running app handles one batch at a time. Closing/reloading the browser resets
its table; save the table before leaving. Temporary document copies are cleaned
up when you stop the launcher normally.

### Import and reuse replacements

**Import table** accepts CSV files with columns `label,old,new,rename_files`.
`label` and `rename_files` are optional; filenames accepts `true` or `false`.
You can edit **TAP-STRAP replacement template.csv** in Excel, Numbers, or a text
editor, save it as CSV, and import it. Both **Save table as CSV** and the template
preserve the labels for the next semester. CSV exports contain the replacement
table; they do not save the selected folder or file exclusions.

Existing `.yaml` configurations can also be imported. **Load saved settings**
loads replacements, skip patterns, and matching options from the project's
current `config.yaml`. It does not change that file or automatically select an
input folder. Normal app use does not require opening YAML.

TAP/STRAP starter rows cover semester wording, two applying sessions, an
approving session, registration links, and application opening/closing dates.
They provide labels only: fill in the actual old/new values. Add more rows for
other sessions. Rows with both old and new empty are skipped. Partly filled rows
are rejected so an unfinished table cannot accidentally delete text.

The UI supports HTTP(S) hyperlink replacements and the existing matching options.
It does not expose text deletion or whole-paragraph removal; use the command-line
script for those operations. Each document must be at most 40 MB and the uploaded
files must total at most 200 MB. Unsupported files
are listed as skipped and are not included in the download.

PowerPoint replacements cover editable slide and speaker-note text, including text boxes and table cells, and external click links. Text inside pictures, charts, SmartArt, layouts and slide masters is outside this scope.

### First-time setup

The launcher uses `.venv` if it exists, otherwise `python3`. If dependencies are
missing, it displays the setup commands below. No additional packages beyond the
existing `lxml` and `PyYAML` requirements are needed for the UI.

## Command-line setup (once)

Run these commands from the project folder:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Each semester

1. Drop the whole document folder beside `update_docs.py` and `config.yaml`.
2. Set `input_dir` to its name in `config.yaml`, then edit your replacement list.
3. Activate the environment: `source .venv/bin/activate`.
4. Preview: `python update_docs.py --dry-run`.
5. Generate copies: `python update_docs.py`.
6. Review the reports and check the updated documents in Word.

Rerunning overwrites matching files in the selected output folder and replaces
all CSV reports. Each run reads the originals in the selected input folder.
Files with other names remain in the output folder, including old outputs if
your filename rules change. `--dry-run`
leaves existing outputs untouched. `--force` is still accepted but is no longer
needed.

## Choose input and output folders

For a folder named `Spring 2027 Hiring`, add this above `replacements:`:

```yaml
input_dir: "Spring 2027 Hiring"
```

The default output is a sibling folder named `Spring 2027 Hiring Output`.
You can select any folder name or path. Spaces in names are supported. Files
inside subfolders are processed recursively, retaining the subfolder structure.
The updater includes .docx and .pptx files. Other formats are skipped.

To choose a different output name, specify it explicitly:

```yaml
input_dir: "Spring 2027 Hiring"
output_dir: "Spring 2028 Hiring"
```

The output folder name is independent of the replacement rules. For example,
changing `2027` to `2028` in documents does not automatically rename the output
folder. Set `output_dir` when you want it named `Spring 2028 Hiring`.
Omit `output_dir` (or set it to `null`) to use the input name plus ` Output`.
When `input_dir` is omitted, `input/` remains the source for older configurations.
An explicitly configured `output_dir: ./output` still works.

You can also choose folders at the command line:

```bash
python update_docs.py --input "Spring 2027 Hiring" --dry-run
python update_docs.py --input "Spring 2027 Hiring"
python update_docs.py --input "Spring 2027 Hiring" --output "Spring 2028 Hiring"
```

Command-line options override their corresponding YAML settings. Relative paths,
including command-line paths, are resolved from the configuration file's folder.
Absolute paths work too. Without an explicit output path, the output is created
beside the source folder, even when the source is outside this project. Both
selected paths are printed during previews and normal runs. Input and output
must be separate folders; neither can contain the other.

## Ignore documents that need manual updates

Add `ignore_files` at the top level of `config.yaml`, above `replacements`:

```yaml
ignore_files:
  - "*Reflection*.docx"
  - "*Retrospective*.docx"
  - "*Communications*Plan*.docx"
  - "*Comms*Plan*.docx"
  - "Specific Assessment.docx"
```

Matching ignores capitalization, regardless of your text-replacement settings.
Keep wildcard patterns quoted. `*` matches any number of characters and `?`
matches one character. Names are matched before any filename replacements.
A filename or pattern without `/` matches filenames anywhere in the input tree.
A pattern containing `/` matches the full path relative to the input folder:

```yaml
ignore_files:
  - "Reviews/Assessment.docx"
  - "Archive/*"
```

The first entry selects that specific file; the second selects all documents
under `Archive/`, including deeper subfolders. Use `ignore_files: []`, omit the
setting, or set it to `null` to disable exclusions.

Ignored documents are not opened, edited, renamed, or copied to the output.
They are listed in the console preview and in `skipped_files.csv` on a normal
run, together with the matching pattern. The same report also lists temporary
Word files and unsupported file types. Ignored files do not contribute to change
counts, leftover scanning, or replacement matches.

If an ignored file was generated by a previous run, its old output copy stays
in place. Remove that copy yourself or select a fresh output folder when you
want the output to contain only the currently included documents.

## Simple configuration

```yaml
replacements:
  - old: "Spring 2027"
    new: "Summer 2027"
    rename_files: true

  - old: "spring"
    new: "summer"

  - old: "Tuesday, October 14"
    new: "Tuesday, April 7"
```

Add as many pairs as needed. Each rule applies throughout all processed document
text, not just a particular session or section. Dates and weekdays are literal
text; the script does not validate them against a calendar or comms plan.

By default, matching ignores case and uses whole words. A `spring` rule changes
`spring`, `Spring`, and `SPRING` to `summer`, `Summer`, and `SUMMER`, while leaving
`springboard` alone. Clear lowercase, title case, and uppercase styles are
preserved. For mixed capitalization, the replacement is inserted as written.

The longest rule wins at the same starting position. Text inserted by a rule is
not processed again. This also applies to filename changes. Only rules with
`rename_files: true` affect filenames; folder names are unchanged. Filename
collisions stop the batch before any files are written.

Use a list for alternate old phrases that share one replacement:

```yaml
replacements:
  - old: ["Spring 2027", "Spring '27"]
    new: "Summer 2027"
    rename_files: true
```

Do not add separate capitalization variants when case-insensitive matching is
on. Duplicate or conflicting old phrases are rejected. The former `semester`,
`applying_session`, `approving_session`, and `other_replacements` sections have
been replaced by this single list. Existing configurations must be migrated.

## Hyperlink destinations

Add full old and new URLs to the same list:

```yaml
replacements:
  - old: "https://events.example.com/old-applying-session"
    new: "https://events.example.com/new-applying-session"

  - old: "https://events.example.com/old-approving-session"
    new: "https://events.example.com/new-approving-session"
```

These are examples; use the actual addresses. In Word, use Edit Hyperlink or
Copy Link to get the destination behind "Register Here". Copy the complete URL,
including the query string after `?`, and keep the YAML quotes.

An `old` value starting with `http://` or `https://` is automatically a hyperlink
rule. It changes stored destinations, including regular Word hyperlinks and
HYPERLINK fields in the supported Word text parts. Field instructions split
across formatting runs are supported. Visible labels and their formatting stay
unchanged by URL rules, even when the label itself looks like a URL. Ordinary
text rules still apply to visible text as before.

URLs match exactly, including capitalization, query parameters, percent encoding,
and trailing slashes. They are inserted exactly as supplied; case-preservation
and whole-word options do not apply to URL rules. They do not rename files or
follow links over the network. One URL rule does not trigger another in the same
run. Generic text rules such as `spring` do not change stored link destinations.

Dry runs and `change_log.csv` identify these changes as `hyperlink`. Counts refer
to changed stored destinations or field instructions; one stored destination can
be shared by multiple visible links. Rules with no matches are reported. Other
field types, malformed fields, and unsupported field instructions are left alone;
matching instructions are flagged for manual review. Internal bookmark and
mailto links are outside the HTTP(S) replacement feature.

The implementation handles the two storage forms described in Microsoft's
[Open XML hyperlink documentation](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.hyperlink)
and [field-code documentation](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.fieldcode).

## Optional settings

These settings can be added at the top level of `config.yaml`:

```yaml
leftover_terms: ["October", "2026"]
options:
  case_sensitive: false
  preserve_case: true
  whole_word: true
```

Paths are relative to the configuration file. `--input`, `--output`, and
`--config` can override the default locations. Set `preserve_case: false` to
always insert the exact capitalization in `new`. Use `new: ""` to remove just
the matching text.

To remove whole paragraphs containing a phrase, optionally add:

```yaml
remove_paragraphs:
  - "Approving information session: Thursday, October 16"
```

This removes the entire paragraph, including any other wording. Use a specific
phrase and inspect the dry run. If a paragraph also matches a replacement rule,
it is kept, replacements are applied, and a warning is shown. If removal would
remove the only paragraph in a cell/text box, a section break, or a drawing,
its text is cleared instead. Omit `remove_paragraphs` when it is not needed.

## Reports and limits

- `change_log.csv` records actual text changes, removals, and filename changes.
- `skipped_files.csv` lists excluded files and the reason each was skipped.
- `leftovers.csv` flags old replacement phrases and optional `leftover_terms`
  that survive in scanned text. URL rules are checked through hyperlink changes
  and field warnings, not the visible-text leftover scan. New replacement values are excluded. No extra
  watched terms are inferred automatically.
- Rules that match no document text anywhere in the batch are reported once.
- A dry run prints a preview and writes no documents or CSV files.
- Body text, tables, supported Word text boxes, headers, footers, footnotes,
  and endnotes are processed. PowerPoint, images, and other file types are skipped.
- HTTP(S) hyperlink destinations and supported HYPERLINK field addresses are
  updated by URL rules. Other matching field instructions are reported for manual
  review. Tracked changes also produce a warning.
- Existing formatting elements are retained during replacements. Replacement
  text inherits the first matched run's formatting. Text length can change
  wrapping or pagination, and paragraph removal changes document structure.
- Matches cannot span separate paragraphs. Review the output in Word; the
  reports are not a guarantee that every outdated detail was found.

Tests: `python -m unittest discover -s tests -v`.

## Session and hiring updates

The local UI has TAP / STRAP, Hiring, and Custom updates tabs. Each tab retains its replacement rows while you switch tabs during the current visit. The Hiring preset includes semester, application dates, position start date, and application link rows.

After selecting your folder and skip settings, click **Find registration links**. The app locates hyperlinks labelled **Register Here** or **Join Here**, including labels split across Word runs, and groups them by their current destination. Each group shows its surrounding session text and documents. Enter the new URL for each group; you do not need to look up or paste the old URL. All uses of the same old destination are replaced. If different sessions currently share a destination but need different new destinations, edit those documents separately. TAP / STRAP previews block download if an included registration link has not been given a different new URL. Plain text without a hyperlink is not converted into a link.

Under TAP / STRAP, clear **Include approving sessions** when none are offered. This skips documents whose names identify an approving-session invitation or follow-up (including “Email to Approvers”). In mixed documents it removes short approving-session headings followed immediately by registration paragraphs. Recorded-session resources remain. Other approving-session mentions block download for manual review or exclusion, because the section boundary cannot be established safely. Always review the removed paragraphs and skipped files in the preview. Removal entries are also saved in change_log.csv.

After a successful preview, **Check updated links** checks the destinations in the proposed output. This is optional and sends requests to the linked websites, without uploading documents. Each unique URL is checked once, with the affected documents shown together. Results are Working (HTTP 2xx), Broken (404 or 410), or Couldn't verify (authentication, blocked requests, timeouts, other responses, or unsupported links). A successful response does not establish that a session is current or registration is open. Private/local addresses and nonstandard ports are not contacted. Link-check results do not block downloads.

Changing settings requires another preview. **Save table as CSV** exports only replacement rows; registration-link entries, tab selection, and the approving-session checkbox are not saved in that CSV.
