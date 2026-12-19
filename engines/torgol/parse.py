"""Torgol: each result is <article class="result-card"> with <a class="result-title" href="...">Title</a>
and <p class="result-snippet">...</p> (and <div class="result-url">). Clean semantic HTML, no JS needed."""
from minidom import parse as html

def parse(page, cfg):
    out = []
    for card in html(page).find_all('article', cls='result-card'):
        a = card.find('a', cls='result-title')
        if a is None: continue
        href = (a.get('href') or '').strip()
        if not href.startswith(('http://', 'https://')): continue
        p = card.find('p', cls='result-snippet')
        out.append({'title': a.text(), 'url': href, 'snippet': p.text(' ')[:600] if p else '', 'label': ''})
    return out
