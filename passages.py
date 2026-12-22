"""Passage index over the pages read in this run (SQLite FTS5 in memory, word overlap without it)."""
import re, sqlite3

from pagetext import chunk_text
from ranking import STOP

PAGE_CHARS = 12000           # page text shown to Qwen per summary call


def fts_query(text):
    """Safe OR-joined SQLite FTS5 query from meaningful alphanumeric terms."""
    toks = []
    for w in re.findall(r'[A-Za-z0-9]{3,}', text.lower()):
        if w not in STOP and w not in toks: toks.append(w)
        if len(toks) >= 16: break
    return ' OR '.join(f'"{t}"' for t in toks)


class PassageMixin:
    """Scout's page index: index_page() after a page is accepted, top_passages() to find the parts that matter."""
    def index_page(self, url, text):
        chs = chunk_text(text)
        self.page_chunks[url] = chs
        if chs:
            self.db.executemany('INSERT INTO chunks (url, idx, body) VALUES (?, ?, ?)',
                                [(url, i, c) for i, c in enumerate(chs)])

    def top_passages(self, query, url=None, limit=8, max_chars=PAGE_CHARS):
        """Return the highest-scoring passages for `query` (FTS5 BM25 + optional reranker), in document order."""
        hits = []
        fq = fts_query(query)
        if self.fts and fq:
            try:
                if url:
                    rows = self.db.execute(
                        'SELECT url, idx, body, bm25(chunks) AS sc FROM chunks WHERE chunks MATCH ? AND url = ? ORDER BY sc LIMIT ?',
                        (fq, url, max(limit * 3, 24))).fetchall()
                else:
                    rows = self.db.execute(
                        'SELECT url, idx, body, bm25(chunks) AS sc FROM chunks WHERE chunks MATCH ? ORDER BY sc LIMIT ?',
                        (fq, max(limit * 3, 24))).fetchall()
                hits = [(r[0], int(r[1]), r[2], -float(r[3])) for r in rows]
            except sqlite3.OperationalError:
                hits = []
        if not hits:
            qwords = {w for w in re.findall(r'[a-z0-9]{3,}', query.lower()) if w not in STOP}
            urls = [url] if url else list(self.page_chunks)
            for u in urls:
                for i, c in enumerate(self.page_chunks.get(u, [])):
                    cw = set(re.findall(r'[a-z0-9]{3,}', c.lower()))
                    sc = len(qwords & cw)
                    if sc > 0 or i == 0: hits.append((u, i, c, float(sc)))
            hits.sort(key=lambda x: (-x[3], x[1]))
            hits = hits[:max(limit * 3, 24)]
        rr = self.extras.rr if self.extras else None
        if rr and len(hits) > 1:
            cand = hits[:24]
            try:
                scs = rr.score(query, [h[2][:1000] for h in cand])
                hits = [(u, i, b, float(s)) for (u, i, b, _), s in sorted(zip(cand, scs), key=lambda z: -z[1])]
            except Exception as x:
                self.event('rerank_failed', why=f'passages: {x.__class__.__name__}: {str(x)[:160]}')
        picked, total = [], 0
        for h in hits:
            if len(picked) >= limit: break
            add = len(h[2]) + (7 if picked else 0)
            if picked and total + add > max_chars: continue
            picked.append(h); total += add
        if not picked and url and self.page_chunks.get(url):
            return self.page_chunks[url][0][:max_chars]
        picked.sort(key=lambda h: (h[0], h[1]))
        return '\n[...]\n'.join(h[2] for h in picked)[:max_chars]
