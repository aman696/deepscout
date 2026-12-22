"""Is one record from the scout VM acceptable? Schema, sizes, characters, blobs, secrets, stop-list. Security-critical."""
import re
from pathlib import Path
from urllib.parse import urlsplit

from engines import HEALTH
from stoplist import blocked        # the host's copies of stoplist.py and blocklist.txt, not the VM's

CTRL = re.compile(r'[\x00-\x08\x0b-\x0d\x0e-\x1f\x7f-\x9f\u061c\u2028-\u202e\u2066-\u2069]')
B64 = re.compile(r'[A-Za-z0-9+/=_-]{200,}')
MAGIC = re.compile(r'\x7fELF|This program cannot be run in DOS mode|^#!\s*/|PK\x03\x04|%PDF-')
SECRETS = [('private key', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
           ('AWS key', re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b')),
           ('GitHub token', re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b')),
           ('GitLab token', re.compile(r'\bglpat-[A-Za-z0-9_-]{20,}\b')),
           ('HF token', re.compile(r'\bhf_[A-Za-z0-9]{20,}\b')),
           ('npm token', re.compile(r'\bnpm_[A-Za-z0-9]{20,}\b')),
           ('Slack token', re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}')),
           ('API key (sk-)', re.compile(r'\bsk-[A-Za-z0-9_-]{20,}')),
           ('Google API key', re.compile(r'\bAIza[0-9A-Za-z_-]{35}\b'))]
NOTE_KEYS = {'id': int, 'claim': str, 'quote': str, 'url': str, 'title': str, 'page_sha256': str, 'fetched': str, 'kind': str,
             'label': str, 'net': str, 'round': int, 'verified': bool}
OPTIONAL_NOTE_KEYS = {'published': str, 'lang': str, 'translation': str, 'tier': str}
CAPS = {'claim': 2000, 'quote': 4000, 'url': 2000, 'title': 300, 'fetched': 32, 'published': 32, 'lang': 16, 'translation': 2000, 'tier': 24}
ISO_FETCHED_RE = re.compile(r'^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?$')
ZW_STRIP = re.compile(r'[\u200b-\u200f\u00ad\ufeff]')
ENGINES = sorted(p.parent.name for p in (Path(__file__).resolve().parent / 'engines').glob('*/engine.toml'))   # the host's plug-ins
HEALTH_MAX = 10_000        # far above any real run


def text_problem(s):
    if CTRL.search(s): return 'control characters'
    if B64.search(s): return 'long encoded blob'
    if MAGIC.search(s): return 'binary or program signature'
    for name, rx in SECRETS:
        if rx.search(s): return f'looks like a secret ({name})'
    return None


def check_note(n):
    if not isinstance(n, dict): return 'wrong fields'
    keys = set(n)
    req = set(NOTE_KEYS)
    if not req <= keys or keys - req - set(OPTIONAL_NOTE_KEYS): return 'wrong fields'
    for k, t in NOTE_KEYS.items():
        if not isinstance(n[k], t) or (t is int and isinstance(n[k], bool)): return f'{k}: wrong type'
    for k, t in OPTIONAL_NOTE_KEYS.items():
        if k in n and not isinstance(n[k], t): return f'{k}: wrong type'
    for k, cap in CAPS.items():
        if k in n and len(n[k]) > cap: return f'{k}: too long'
    sp = urlsplit(n['url'])
    if sp.scheme not in ('http', 'https') or not sp.hostname or '\r' in n['url'] or '\n' in n['url']: return 'url: not http(s)'
    if not ISO_FETCHED_RE.fullmatch(n['fetched'].strip()): return 'fetched: bad ISO-8601 date'
    if not re.fullmatch(r'[0-9a-f]{64}', n['page_sha256']): return 'page_sha256: bad'
    if n['kind'] not in ('web', 'onion') or n['net'] not in ('warp', 'tor', 'internet'): return 'kind/net: bad'
    if n['verified'] is not True: return 'quote not verified against the page'
    check_fields = [n['claim'], n['quote'], n['title'], n['url']] + ([n['translation']] if 'translation' in n else [])
    cat = blocked(ZW_STRIP.sub('', ' '.join(check_fields)), n['url'])
    if cat: return f'block-list ({cat})'
    for k in ('claim', 'quote', 'title', 'url', 'fetched', 'translation', 'published', 'lang', 'tier'):
        if k not in n: continue
        p = text_problem(n[k])
        if p: return f'{k}: {p}'
    return None


def clean_unread(rows):
    """Results the scout found but did not read, for the answer model: only well-formed ones that pass the text checks."""
    out = []
    for u in rows if isinstance(rows, list) else []:
        if not isinstance(u, dict) or not all(isinstance(u.get(k), str) for k in ('title', 'url', 'kind', 'why')): continue
        if len(u['title']) > 200 or len(u['url']) > 300 or not re.match(r'https?://[^\s/]', u['url']): continue
        if u['why'] not in ('not opened', 'could not be loaded') or u['kind'] not in ('web', 'onion'): continue
        if text_problem(u['title']) or CTRL.search(u['url']) or blocked(u['title'] + ' ' + u['url'], u['url']): continue
        out.append({k: u[k] for k in ('title', 'url', 'kind', 'why')})
    return out[:10]


def clean_health(h):
    """Per-engine counters from the scout: the host's own engine names and counter names only, whole numbers 0..HEALTH_MAX.
    Anything else is dropped; no string from the VM is ever copied. Old runs have none."""
    out = {}
    for name in ENGINES if isinstance(h, dict) else []:
        c = h.get(name)
        got = {k: c[k] for k in HEALTH if type(c.get(k)) is int and 0 <= c[k] <= HEALTH_MAX} if isinstance(c, dict) else {}
        if got: out[name] = got
    return out
