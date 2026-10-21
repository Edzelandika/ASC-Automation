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
    return ''.join(t.text or '' for t in element.iter(W('t')))

def dedicated_approving(name):
    return bool(re.search(r'approving.*(?:session|follow.up)|email to approvers', Path(name).stem, re.I))

def inspect_document(path):
    links = []
    with zipfile.ZipFile(path) as archive:
        for part in archive.namelist():
            if not part.startswith('word/') or not part.endswith('.xml'): continue
            root = etree.fromstring(archive.read(part), etree.XMLParser(resolve_entities=False, no_network=True))
            relpart = str(Path(part).parent / '_rels' / (Path(part).name + '.rels'))
            relationships = {}
            if relpart in archive.namelist():
                relroot = etree.fromstring(archive.read(relpart), etree.XMLParser(resolve_entities=False, no_network=True))
                relationships = {r.get('Id'): r.get('Target') for r in relroot if r.get('Type') in updater.HYPERLINK_TYPES and r.get('TargetMode') == 'External'}
            previous = ''
            for paragraph in root.iter(W('p')):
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

def remove_approving_sections(path):
    changes, errors, updated = [], [], {}
    with zipfile.ZipFile(path) as archive:
        for part in archive.namelist():
            if not part.startswith('word/') or not part.endswith('.xml'): continue
            raw = archive.read(part)
            root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
            removed = set()
            for paragraph in list(root.iter(W('p'))):
                wording = text(paragraph).strip()
                if not APPROVING.search(wording) or re.search(r'recording|recorded|past ', wording, re.I): continue
                # Only a short heading followed directly by registration/date paragraphs
                # establishes a safe removable block. Narrative mentions need review.
                siblings = list(paragraph.itersiblings())
                block = [paragraph]
                found = False
                if len(wording) < 180 and not re.search(r'[.!?]\s', wording):
                    for sibling in siblings:
                        if sibling.tag != W('p'): break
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
                else:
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
