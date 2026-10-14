#!/usr/bin/env python3
"""Local browser interface for the existing Word updater. No cloud service."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import hmac
import io
import json
import secrets
import signal
import shutil
import tempfile
import threading
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import yaml
import update_docs as updater

ROOT = Path(__file__).resolve().parent
MAX_FILE = 40 * 1024 * 1024
MAX_BATCH = 200 * 1024 * 1024
MAX_REQUEST = 56 * 1024 * 1024
DEFAULT_IGNORES = ['*Reflection*.docx', '*Retrospective*.docx', '*Communications*Plan*.docx', '*Comms*Plan*.docx']
PRESET = [
    ('Semester name and year', True), ('Semester word', False),
    ('Applying session 1: date and time', False), ('Applying session 1: registration link', False),
    ('Applying session 2: date and time', False), ('Applying session 2: registration link', False),
    ('Approving session: date and time', False), ('Approving session: registration link', False),
    ('Application opening date', False), ('Application closing date', False),
]


def safe_relative(value):
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        raise ValueError('Invalid file path.')
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ('', '.', '..') for part in value.split('/')) or ':' in path.parts[0]:
        raise ValueError('File paths must stay inside the selected folder.')
    return path


def folder_name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Enter an output folder name.')
    value = value.strip()
    if value in ('.', '..') or any(c in value for c in '/\\\x00') or any(ord(c) < 32 for c in value):
        raise ValueError('Use a folder name, without slashes or a full path.')
    if len(value) > 180:
        raise ValueError('The folder name is too long.')
    return value


def boolean(value):
    if isinstance(value, bool):
        return value
    if value is None or value == '':
        return False
    if isinstance(value, str) and value.strip().lower() in ('true', 'yes', '1', 'false', 'no', '0'):
        return value.strip().lower() in ('true', 'yes', '1')
    raise ValueError('Update filenames must be true or false.')


def table_rows(items):
    if not isinstance(items, list) or len(items) > 500:
        raise ValueError('Use a replacement table with at most 500 rows.')
    result = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f'Row {index} must contain old and new text.')
        row = {key: item.get(key, '') for key in ('label', 'old', 'new')}
        if any(not isinstance(value, str) for value in row.values()):
            raise ValueError(f'Row {index}: label, old, and new must be text.')
        if any(len(value) > 20000 for value in row.values()):
            raise ValueError(f'Row {index}: text is too long.')
        row['rename_files'] = boolean(item.get('rename_files', False))
        result.append(row)
    return result


def import_table(filename, content):
    if not isinstance(content, str) or len(content) > 2_000_000:
        raise ValueError('Choose a replacement file smaller than 2 MB.')
    suffix = Path(filename).suffix.lower()
    settings = {}
    if suffix == '.csv':
        reader = csv.DictReader(io.StringIO(content.lstrip('\ufeff')))
        if not reader.fieldnames or not {'old', 'new'}.issubset(reader.fieldnames):
            raise ValueError('CSV columns must include old and new. Optional columns: label, rename_files.')
        rows = list(reader)
    elif suffix in ('.yaml', '.yml'):
        cfg = yaml.safe_load(content)
        if not isinstance(cfg, dict):
            raise ValueError('Choose a YAML configuration with a replacements list.')
        if cfg.get('remove_paragraphs'):
            raise ValueError('This UI does not support paragraph removal. Use the command-line script for that configuration.')
        if not isinstance(cfg.get('replacements'), list):
            raise ValueError('The YAML file must contain a replacements list.')
        rows = []
        for item in cfg['replacements']:
            if not isinstance(item, dict):
                raise ValueError('Each replacement must contain old and new text.')
            for old in updater._as_list(item.get('old', '')):
                rows.append({**item, 'old': old})
        settings['ignore_files'] = updater.ignore_patterns(cfg)
        settings['options'] = cfg.get('options') or {}
        settings['leftover_terms'] = cfg.get('leftover_terms') or []
    else:
        raise ValueError('Choose a .csv, .yaml, or .yml replacement file.')
    return {'rows': table_rows(rows), **settings}


class Workspace:
    def __init__(self):
        self.temp = tempfile.TemporaryDirectory(prefix='semester-updater-')
        self.root = Path(self.temp.name)
        self.folder = ''
        self.files = []
        self.uploaded = set()
        self.total_bytes = 0
        self.preview_key = None
        self.preview_config = None
        self.preview_result = None
        self.download_id = None
        self.archive = None
        self.archive_name = None

    def close(self):
        self.temp.cleanup()

    def select_folder(self, folder, entries):
        folder = folder_name(folder)
        if not isinstance(entries, list) or not entries or len(entries) > 5000:
            raise ValueError('Choose a folder containing files (maximum 5,000 files).')
        validated, seen = [], set()
        for name in entries:
            rel = safe_relative(name)
            key = str(rel).casefold()
            if key in seen:
                raise ValueError(f'Two files have the same name: {name}')
            seen.add(key)
            usable = rel.suffix.lower() == '.docx' and not rel.name.startswith('~$')
            validated.append({'path': str(rel), 'supported': usable})
        if not any(item['supported'] for item in validated):
            raise ValueError('That folder contains no supported Word (.docx) documents.')
        for child in self.root.iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        (self.root / 'source').mkdir()
        self.download_id = self.archive = self.archive_name = None
        self.folder, self.files = folder, validated
        self.uploaded, self.total_bytes = set(), 0
        self.preview_key = None
        return {'files': validated, 'output_name': folder + ' Output'}

    def upload(self, path, data):
        rel = safe_relative(path)
        if not any(f['path'] == str(rel) and f['supported'] for f in self.files):
            raise ValueError('This document is not in the selected folder.')
        if str(rel) in self.uploaded:
            raise ValueError('This document was already loaded. Choose the folder again to refresh it.')
        try:
            content = base64.b64decode(data, validate=True)
        except (ValueError, TypeError):
            raise ValueError('The document could not be read. Choose the folder again.') from None
        if len(content) > MAX_FILE or self.total_bytes + len(content) > MAX_BATCH:
            raise ValueError('Use documents smaller than 40 MB and a batch smaller than 200 MB.')
        dest = self.root / 'source' / Path(*rel.parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        self.uploaded.add(str(rel))
        self.total_bytes += len(content)
        self.preview_key = None
        return {'loaded': len(self.uploaded)}

    def configuration(self, payload):
        if not self.folder:
            raise ValueError('Choose an input folder first.')
        required = {f['path'] for f in self.files if f['supported']}
        if self.uploaded != required:
            raise ValueError('Wait for the folder to finish loading.')
        rows = table_rows(payload.get('rows', []))
        active = []
        labels = []
        for index, row in enumerate(rows, 1):
            if not row['old'].strip() and not row['new'].strip():
                continue
            if not row['old'].strip() or not row['new'].strip():
                raise ValueError(f'Row {index} ({row["label"] or "replacement"}): fill in both old and new text, or clear both to skip it.')
            active.append({'old': row['old'], 'new': row['new'], 'rename_files': row['rename_files']})
            labels.append(row['label'] or f'Row {index}')
        if not active:
            raise ValueError('Fill in at least one replacement row.')
        excluded = payload.get('excluded_files', [])
        if not isinstance(excluded, list) or any(name not in required for name in excluded):
            raise ValueError('The skipped-file selection is invalid.')
        output_name = folder_name(payload.get('output_name', self.folder + ' Output'))
        patterns = updater.ignore_patterns({'ignore_files': payload.get('ignore_files', [])})
        options = payload.get('options') or {}
        if not isinstance(options, dict):
            raise ValueError('Replacement options must be settings, not text.')
        options = {key: boolean(options.get(key, default)) for key, default in
                   [('case_sensitive', False), ('preserve_case', True), ('whole_word', True)]}
        terms = payload.get('leftover_terms', [])
        if not isinstance(terms, list) or any(not isinstance(x, str) for x in terms):
            raise ValueError('Watched leftover terms must be a list of text values.')
        cfg = {'input_dir': str(self.root / 'source'), 'output_dir': str(self.root / 'result'),
               'replacements': active, 'ignore_files': patterns, 'options': options, 'leftover_terms': terms}
        updater.build_rules(cfg)
        included = [name for name in required if name not in excluded and
                    not updater.matching_ignore(Path(name), patterns)]
        if not included:
            raise ValueError('Every Word document is skipped. Include at least one document.')
        # Exact exclusions are applied to a staging copy rather than converted to globs:
        # a filename containing [] or * must not accidentally select other files.
        return cfg, labels, set(excluded), output_name

    def execute(self, payload, dry_run):
        cfg, labels, excluded, output_name = self.configuration(payload)
        run_source = self.root / 'run-source'
        if run_source.exists():
            shutil.rmtree(run_source)
        run_source.mkdir()
        for name in self.uploaded:
            if name not in excluded:
                dest = run_source / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / 'source' / name, dest)
        cfg['input_dir'] = str(run_source)
        result = updater.run(cfg, self.root, dry_run=dry_run, out=lambda *_: None)
        result.skipped += [(Path(name), 'deselected in the file list') for name in sorted(excluded)]
        result.skipped += [(Path(f['path']), 'temporary Word file' if Path(f['path']).name.startswith('~$') else 'not a .docx file')
                           for f in self.files if not f['supported']]
        if not dry_run:
            with (self.root / 'result' / 'skipped_files.csv').open('w', newline='', encoding='utf-8-sig') as stream:
                writer = csv.writer(stream)
                writer.writerow(['file', 'reason'])
                writer.writerows((str(path), reason) for path, reason in result.skipped)
        report = {
            'output_name': output_name,
            'processed': len([r for r in result.results if not r.error]),
            'changed': len([r for r in result.results if not r.error and (r.changed or r.rel != r.out_rel)]),
            'changes': result.log_rows,
            'skipped': [{'file': str(path), 'reason': reason} for path, reason in result.skipped],
            'warnings': [{'file': str(r.rel), 'message': msg} for r in result.results for msg in r.warnings],
            'errors': [{'file': str(r.rel), 'message': r.error} for r in result.results if r.error],
            'leftovers': [{'file': str(r.rel), 'location': loc, 'term': term, 'context': context}
                          for r in result.results for loc, term, context in r.leftovers],
            'unmatched': result.unmatched_pairs,
            'rules': [{'label': label, 'old': rule['old'], 'new': rule['new'],
                       'matches': sum(r.pair_hits[i] for r in result.results)}
                      for i, (label, rule) in enumerate(zip(labels, cfg['replacements']))],
        }
        return report

    @staticmethod
    def fingerprint(payload):
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def preview(self, payload):
        self.preview_key = None
        report = self.execute(payload, True)
        if not report['errors']:
            self.preview_key = self.fingerprint(payload)
        self.preview_result = report
        return report

    def generate(self, payload):
        if self.preview_key != self.fingerprint(payload):
            raise ValueError('Preview these settings before generating the updated documents.')
        result_dir = self.root / 'result'
        if result_dir.exists():
            shutil.rmtree(result_dir)
        report = self.execute(payload, False)
        if report['errors']:
            raise ValueError('A document could not be processed. Run the preview and review its errors.')
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(result_dir.rglob('*')):
                if path.is_file():
                    archive.write(path, str(PurePosixPath(report['output_name']) / path.relative_to(result_dir).as_posix()))
        return buffer.getvalue()


class AppServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, workspace):
        self.workspace = workspace
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        super().__init__(address, Handler)
        self.origin = f'http://127.0.0.1:{self.server_port}'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, status, content, mime='application/json', filename=None):
        if isinstance(content, dict):
            content = json.dumps(content).encode()
        if isinstance(content, str):
            content = content.encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        if filename:
            self.send_header('Content-Disposition', "attachment; filename=updated-documents.zip; filename*=UTF-8''" + quote(filename, safe=''))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def authorized(self, api=False):
        expected = f'127.0.0.1:{self.server.server_port}'
        if self.headers.get('Host') != expected:
            return False
        origin = self.headers.get('Origin')
        if origin and origin != self.server.origin:
            return False
        return not api or hmac.compare_digest(self.headers.get('X-Updater-Token', ''), self.server.token)

    def do_GET(self):
        if not self.authorized(self.path.startswith('/api/')):
            return self.send(403, {'error': 'This app only accepts requests from its own local window.'})
        if self.path.startswith('/download/'):
            ws = self.server.workspace
            key = self.path.removeprefix('/download/')
            if not ws.download_id or not hmac.compare_digest(key, ws.download_id):
                return self.send(404, {'error': 'This download is no longer available. Preview and generate it again.'})
            return self.send(200, ws.archive, 'application/zip', ws.archive_name)
        if self.path == '/':
            html = (ROOT / 'ui' / 'index.html').read_text().replace('__TOKEN__', self.server.token)
            return self.send(200, html, 'text/html; charset=utf-8')
        if self.path in ('/app.js', '/style.css'):
            filename = self.path[1:]
            return self.send(200, (ROOT / 'ui' / filename).read_bytes(),
                             'text/javascript' if filename.endswith('.js') else 'text/css')
        if self.path == '/api/settings':
            saved, error = None, None
            try:
                if (ROOT / 'config.yaml').exists():
                    saved = import_table('config.yaml', (ROOT / 'config.yaml').read_text())
            except (ValueError, updater.ConfigError, yaml.YAMLError) as exc:
                error = str(exc)
            return self.send(200, {'preset': [{'label': label, 'old': '', 'new': '', 'rename_files': rename} for label, rename in PRESET],
                                   'ignore_files': DEFAULT_IGNORES, 'saved': saved, 'saved_error': error})
        return self.send(404, {'error': 'Not found'})

    def do_POST(self):
        if not self.authorized(True):
            return self.send(403, {'error': 'This app only accepts requests from its own local window.'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > MAX_REQUEST:
                return self.send(413, {'error': 'The request is too large. Each document must be under 40 MB.'})
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError('Invalid request.')
            with self.server.lock:
                ws = self.server.workspace
                if self.path == '/api/folder':
                    result = ws.select_folder(payload.get('folder'), payload.get('files'))
                elif self.path == '/api/files':
                    patterns = updater.ignore_patterns(payload)
                    result = {'files': [{**f, 'pattern': updater.matching_ignore(Path(f['path']), patterns)} for f in ws.files]}
                elif self.path == '/api/upload':
                    result = ws.upload(payload.get('path'), payload.get('data'))
                elif self.path == '/api/import':
                    result = import_table(payload.get('filename', ''), payload.get('content'))
                elif self.path == '/api/preview':
                    result = ws.preview(payload)
                elif self.path == '/api/generate':
                    ws.archive = ws.generate(payload)
                    ws.archive_name = folder_name(payload['output_name']) + '.zip'
                    ws.download_id = secrets.token_urlsafe(32)
                    result = {'download_url': '/download/' + ws.download_id, 'filename': ws.archive_name}
                else:
                    return self.send(404, {'error': 'Not found'})
            return self.send(200, result)
        except (ValueError, updater.ConfigError, yaml.YAMLError, TypeError) as exc:
            return self.send(400, {'error': str(exc)})
        except (OSError, KeyError, zipfile.BadZipFile) as exc:
            return self.send(400, {'error': f'Unable to process this batch: {exc}'})


def main():
    parser = argparse.ArgumentParser(description='Open the local Semester Updater UI.')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    workspace = Workspace()
    server = AppServer(('127.0.0.1', args.port), workspace)
    print(f'Semester Updater is ready at {server.origin}', flush=True)
    print('Keep this window open while using the app. Press Control+C to stop.', flush=True)
    def stop(_signum, _frame):
        raise KeyboardInterrupt

    for name in ('SIGTERM', 'SIGHUP'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    if not args.no_browser:
        webbrowser.open(server.origin)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        workspace.close()


if __name__ == '__main__':
    main()
