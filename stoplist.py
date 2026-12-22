"""What must never be read, searched or saved: the fixed child-abuse stop-list and Aman's blocklist.txt.
Used in the scout VM and again by the host's gate. Security-critical: BLOCKLIST lives only here (tests patch it here)."""
import re, tomllib
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
# Fixed, not configurable: pages or queries matching child-abuse indicators are dropped unread and the site blocked.
ABUSE = re.compile(r'\b(child\s*porn\w*|c\.?p\.?\s*links?|cp[\s_-]*porn|pthc|jail\s*bait|preteen\s*(sex|nude|porn)|under\s*age\s*(sex|nude|porn)|'
                   r'lolita\s*(sex|nude|porn|bbs)|toddler\s*(sex|porn)|kid(s|die)?\s*porn|csam\s*(links?|shop|market|videos?))\b', re.I)


def load_blocklist(path):
    """Aman's own patterns (blocklist.txt): one regex per line, optional [category] prefix. Invalid lines stop the run."""
    rules = []
    p = Path(path)
    if not p.exists(): return rules
    for n, line in enumerate(p.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'): continue
        cat = 'custom'
        m = re.match(r'\[([a-z0-9_-]{1,32})\]\s*(.+)', line)
        if m: cat, line = m.group(1), m.group(2)
        try: rules.append((cat, re.compile(line, re.I)))
        except re.error as e: raise ValueError(f'{p.name} line {n}: not a valid regular expression ({e})')
    return rules


BLOCKLIST = load_blocklist(HERE / 'blocklist.txt')


# News, government, NGO and Wikipedia pages use the legal term when they report on crime. Only that term, and only on these
# sites or their official onion mirrors (sources.toml), is not a reason to block. Queries, other onion sites and all other
# patterns are never exempt.
LEGAL_TERM = re.compile(r'\bchild\s*porn(ography)?\b', re.I)
_SRC = HERE / 'sources.toml'
SOURCES = tomllib.loads(_SRC.read_text()) if _SRC.exists() else {}
REPORTING = tuple(d for k in ('official_tlds', 'outlet', 'ngo', 'reference') for d in SOURCES.get(k, []))


def reporting_site(url):
    sp = urlsplit(url or ''); h = (sp.hostname or '').lower()
    if h.endswith('.onion'): return any(h == d or h.endswith('.' + d) for d in SOURCES.get('onion_reporting', []))
    return sp.scheme == 'https' and any(h == d or h.endswith('.' + d) for d in REPORTING)


def blocked(text, url=''):
    """The category that blocks this text, or None. The fixed child-abuse list always applies first."""
    if ABUSE.search(LEGAL_TERM.sub(' ', text) if reporting_site(url) else text): return 'child-abuse'
    for cat, rx in BLOCKLIST:
        if rx.search(text): return cat
    return None
