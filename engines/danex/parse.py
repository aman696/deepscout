"""Danex: each result is <a class="titles" href="/redir?q=...&url=<real_url>&...">Title</a>,
followed by <div class="webUrl"><real_url></div> and <p class="snippet">...</p>.
Skips the hidden survey banner (div.top_bar / #top-bar-first) and extracts the real URL directly
from the /redir query parameter or div.webUrl so the scout never touches Danex's redirector."""
from urllib.parse import parse_qs, urlsplit
from minidom import parse as html

def _in_hidden_banner(node):
    cur = node.parent
    while cur is not None:
        if cur.get('id') == 'top-bar-first' or 'top_bar' in cur.classes(): return True
        cur = cur.parent
    return False

def _next_snippet(a):
    parent = a.parent
    if parent is None: return ''
    try: idx = parent.children.index(a)
    except ValueError: return ''
    for sib in parent.children[idx + 1:]:
        if hasattr(sib, 'tag'):
            if sib.tag == 'a' and 'titles' in sib.classes(): break
            if sib.tag == 'p' and 'snippet' in sib.classes(): return sib.text(' ')[:600]
    return ''

def parse(page, cfg):
    out = []
    for a in html(page).find_all('a', cls='titles'):
        if _in_hidden_banner(a): continue
        href = a.get('href') or ''
        url = parse_qs(urlsplit(href).query).get('url', [href])[0].strip()
        if not url.startswith(('http://', 'https://')): continue
        out.append({'title': a.text(), 'url': url, 'snippet': _next_snippet(a), 'label': ''})
    return out
