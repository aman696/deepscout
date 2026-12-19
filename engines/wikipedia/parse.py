"""Wikipedia MediaWiki Search API (JSON): returns clean titles, URLs and plain-text snippets."""
import json, re
from urllib.parse import quote

TAG_RE = re.compile(r'<[^>]+>')

def parse(page, cfg):
    try: data = json.loads(page)
    except ValueError: return []
    hits = (data.get('query') or {}).get('search') or []
    out = []
    for h in hits:
        if not isinstance(h, dict): continue
        title = str(h.get('title') or '').strip()
        if not title: continue
        snip = ' '.join(TAG_RE.sub(' ', str(h.get('snippet') or '')).split())
        url = 'https://en.wikipedia.org/wiki/' + quote(title.replace(' ', '_'), safe='():,._-')
        out.append({'title': f'{title} — Wikipedia', 'url': url, 'snippet': snip[:600], 'label': ''})
    return out
