"""Opt-in local research library: SQLite FTS5 index over approved gated dossiers.

Never reads unapproved or raw scout exports. Only indexes clean/dossier.jsonl files Aman explicitly adds:
  python3 -I -B library.py add LIBRARY.db JOB_CLEAN_DIR [--tag TOPIC]
  python3 -I -B library.py search LIBRARY.db "query" [--limit 10]
"""
import json, re, sqlite3, sys
from pathlib import Path

STOP = {'which', 'what', 'that', 'this', 'with', 'from', 'they', 'their', 'have', 'does', 'about', 'into', 'how', 'can', 'and', 'the', 'for'}


def _fts_q(text):
    toks = []
    for w in re.findall(r'[A-Za-z0-9]{3,}', (text or '').lower()):
        if w not in STOP and w not in toks: toks.append(w)
        if len(toks) >= 16: break
    return ' OR '.join(f'"{t}"' for t in toks)


class Library:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db = sqlite3.connect(str(self.db_path))
        self.db.execute('CREATE TABLE IF NOT EXISTS meta (note_key TEXT PRIMARY KEY, tag TEXT, url TEXT, page_sha256 TEXT, fetched TEXT, kind TEXT, label TEXT)')
        try:
            self.db.execute('CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(note_key UNINDEXED, claim, quote, title, url UNINDEXED)')
            self.fts = True
        except sqlite3.OperationalError:
            self.db.execute('CREATE TABLE IF NOT EXISTS notes_fts (note_key, claim, quote, title, url)')
            self.fts = False

    def add_dossier(self, clean_dir, tag=''):
        p = Path(clean_dir)
        dossier = p / 'dossier.jsonl' if p.is_dir() else p
        added = 0
        for line in dossier.read_text('utf-8', 'replace').splitlines():
            if not line.strip(): continue
            n = json.loads(line)
            if not n.get('verified'): continue
            key = f"{n.get('page_sha256', '')}:{n.get('quote', '')[:120]}"
            if self.db.execute('SELECT 1 FROM meta WHERE note_key = ?', (key,)).fetchone(): continue
            self.db.execute('INSERT INTO meta (note_key, tag, url, page_sha256, fetched, kind, label) VALUES (?, ?, ?, ?, ?, ?, ?)',
                            (key, tag, n.get('url', ''), n.get('page_sha256', ''), n.get('fetched', ''), n.get('kind', ''), n.get('label', '')))
            self.db.execute('INSERT INTO notes_fts (note_key, claim, quote, title, url) VALUES (?, ?, ?, ?, ?)',
                            (key, n.get('claim', ''), n.get('quote', ''), n.get('title', ''), n.get('url', '')))
            added += 1
        self.db.commit()
        return added

    def search(self, query, limit=10):
        fq = _fts_q(query)
        if not fq: return []
        if self.fts:
            rows = self.db.execute(
                'SELECT f.claim, f.quote, f.title, f.url, m.tag, m.fetched, m.kind, m.label, bm25(notes_fts) AS sc '
                'FROM notes_fts f JOIN meta m ON m.note_key = f.note_key WHERE notes_fts MATCH ? ORDER BY sc LIMIT ?',
                (fq, limit)).fetchall()
        else:
            words = {w for w in re.findall(r'[a-z0-9]{3,}', query.lower()) if w not in STOP}
            raw = self.db.execute(
                'SELECT f.claim, f.quote, f.title, f.url, m.tag, m.fetched, m.kind, m.label FROM notes_fts f JOIN meta m ON m.note_key = f.note_key'
            ).fetchall()
            rows = sorted([(*r, -sum(1 for w in words if w in f'{r[0]} {r[1]} {r[2]}'.lower())) for r in raw], key=lambda x: x[-1])
            rows = [r for r in rows if r[-1] < 0][:limit]
        return [dict(claim=r[0], quote=r[1], title=r[2], url=r[3], tag=r[4], fetched=r[5], kind=r[6], label=r[7]) for r in rows]

    def close(self):
        self.db.close()


if __name__ == '__main__':
    cmd, db_p = sys.argv[1], sys.argv[2]
    lib = Library(db_p)
    try:
        if cmd == 'add':
            tag = sys.argv[sys.argv.index('--tag') + 1] if '--tag' in sys.argv else ''
            print(json.dumps({'added': lib.add_dossier(sys.argv[3], tag)}))
        elif cmd == 'search':
            lim = int(sys.argv[sys.argv.index('--limit') + 1]) if '--limit' in sys.argv else 10
            print(json.dumps(lib.search(sys.argv[3], lim), indent=2, ensure_ascii=False))
    finally:
        lib.close()
