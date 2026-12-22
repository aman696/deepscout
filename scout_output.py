"""The files a run leaves in OUT for the host's gate: dossier, searches, pages, snapshots, report, run.json."""
import json
from pathlib import Path

import stoplist

DOSSIER_VERSION = 2


class OutputMixin:
    """Scout's export side; the gate treats all of it as untrusted."""
    def save_state(self, path=None):
        """Save resumable engine state (pages metadata, notes, queries, counters) to state.json."""
        p = Path(path or (self.out / 'state.json'))
        st = dict(
            version=2, question=self.job['question'], network=self.network, round=self.round,
            used=self.used, bytes=self.bytes, calls=self.calls, tokens=self.tokens,
            notes=self.notes, searches=self.searches,
            pages={u: {k: v for k, v in pg.items() if k != 'norm'} for u, pg in self.pages.items()},
            blocked_hosts=sorted(self.blocked_hosts), dead_engines=sorted(self.dead_engines),
            rejected_quotes=self.rejected_quotes, unsupported=self.unsupported,
            mirrors_skipped=self.mirrors_skipped, archived_pages=self.archived_pages,
        )
        p.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        return p

    def _snapshots(self):
        """Page texts as JSON lines, so the host can check every quote itself."""
        # Cap total snapshots.jsonl under gate.py's 20 MiB limit (19 MiB budget margin).
        snap_cap = 19 * 2**20
        used_b = 0
        snaps = []
        for p in self.pages.values():
            row = self.db.execute('SELECT body FROM pages WHERE url = ?', (p['url'],)).fetchone()
            txt = row[0] if row else '\n'.join(self.page_chunks.get(p['url'], []))
            rec = json.dumps({'page_sha256': p['sha256'], 'url': p['url'], 'text': txt}, ensure_ascii=False) + '\n'
            nb = len(rec.encode('utf-8'))
            if used_b + nb > snap_cap:
                rem = max(0, snap_cap - used_b - 512)
                if rem < 200:
                    self.event('snapshot_cap_reached', total_bytes=used_b)
                    break
                txt = txt.encode('utf-8')[:rem].decode('utf-8', 'ignore')
                rec = json.dumps({'page_sha256': p['sha256'], 'url': p['url'], 'text': txt, 'truncated': True}, ensure_ascii=False) + '\n'
                nb = len(rec.encode('utf-8'))
            snaps.append(rec); used_b += nb
        return snaps

    def write(self, rep, status):
        self.pool.shutdown(wait=False, cancel_futures=True)
        def jl(name, rows):
            with open(self.out / name, 'w') as f:
                for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
        jl('dossier.jsonl', self.notes)
        jl('searches.jsonl', self.searches)
        jl('pages.jsonl', [{k: v for k, v in p.items() if k != 'norm'} for p in self.pages.values()])
        if self.job.get('export_snapshots', True):
            (self.out / 'snapshots.jsonl').write_text(''.join(self._snapshots()), 'utf-8')
        (self.out / 'report.md').write_text(rep)
        run = dict(unread=self.unread, dossier_version=DOSSIER_VERSION, question=self.job['question'], profile=self.job.get('profile', 'short'),
                   network=self.network, exit_ip=self.exit_ip, status=status,
                   budget=self.budget, rounds=self.round, used_queries=self.used, pages=len(self.pages), notes=len(self.notes),
                   rejected_quotes=self.rejected_quotes, unsupported_notes=self.unsupported, mbytes=round(self.bytes / 2**20, 2), model_calls=self.calls,
                   tokens=self.tokens, seconds=round(self.clock() - self.t0, 1), engines=sorted(self.engines),
                   engine_errors=self.engine_errors, engine_health=self.engine_health, events=self.events, blocked_hosts=sorted(self.blocked_hosts),
                   blocked_by_category=self.blocked_counts, blocklist_rules=len(stoplist.BLOCKLIST),
                   timing=dict(model_s=round(self.timing['model_s'], 1), net_wait_s=round(self.timing['net_wait_s'], 1),
                               other_s=round(max(0.0, self.clock() - self.t0 - self.timing['model_s'] - self.timing['net_wait_s']), 1)),
                   extras=(self.extras.status if self.extras else {'extras': 'off'}), pages_cleaned=self.cleaned,
                   dead_engines=sorted(self.dead_engines), mirrors_skipped=self.mirrors_skipped,
                   archived_pages=self.archived_pages)
        (self.out / 'run.json').write_text(json.dumps(run, indent=1))
        self.transcript.close()
