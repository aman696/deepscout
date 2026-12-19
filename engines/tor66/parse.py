"""Tor66: each result is <b><a href="http://….onion/">title</a></b>, followed by the title again, an info link and the
address (and optionally a short description in the surrounding block). Links to Tor66 itself are skipped."""
import re
from minidom import parse as html

SELF = 'tor66sewebgixwhcqfnp5inzp5x5uohhdy3kvtnyfxc2e5mxiuh34iid.onion'
URL_RE = re.compile(r'https?://\S+', re.I)

def _snippet(b, title, href):
    parent = b.parent
    if parent is None: return ''
    try: idx = parent.children.index(b)
    except ValueError: return ''
    parts = []
    for sib in parent.children[idx + 1:]:
        if hasattr(sib, 'tag'):
            if sib.tag in ('b', 'hr', 'h1', 'h2', 'h3', 'h4', 'table', 'div'): break
            if sib.tag == 'a' and SELF in (sib.get('href') or ''): continue
            parts.append(sib.text(' '))
        else:
            parts.append(sib)
        if sum(len(x) for x in parts) > 600: break
    snip = URL_RE.sub('', ' '.join(parts))
    if title: snip = snip.replace(title, ' ')
    snip = re.sub(r'\b(?:info|more info|mirror)\b', ' ', snip, flags=re.I)
    snip = ' '.join(snip.split()).strip(' -–—|:;,')
    return snip[:400] if len(snip) >= 20 else ''

def parse(page, cfg):
    out = []
    for b in html(page).find_all('b'):
        for a in b.find_all('a'):
            href = a.get('href') or ''
            if '.onion' in href and SELF not in href and href.startswith('http'):
                title = a.text()
                out.append({'title': title, 'url': href, 'snippet': _snippet(b, title, href), 'label': ''})
    return out
