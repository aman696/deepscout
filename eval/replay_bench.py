"""Frozen-corpus offline evaluation (BrowseComp-Plus style): zero live Tor/DDG flakiness.

A corpus JSON file maps URL -> {"body": "...", "ctype": "text/html", "final": "..."}.
Replays scout/agent/hybrid runs deterministically against that corpus and reports:
  fact recall, unique non-clone sites, onion note share, unsupported drop rate, rejected quote rate, bad_json count.

  python3 -I -B eval/replay_bench.py CORPUS.json [--driver script|agent|hybrid]
"""
import json, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
sys.path.insert(0, str(SRC))
import engines as E, gate as G, scout as S            # noqa: E402
_s = __import__('importlib.util').util.spec_from_file_location('score_m', HERE / 'score.py')
SC = __import__('importlib.util').util.module_from_spec(_s); _s.loader.exec_module(SC)


def make_fetcher(corpus):
    def fetch(url, timeout):
        item = corpus.get(url)
        if item is None: raise OSError(f'offline corpus miss: {url}')
        body = item['body']
        return body, item.get('ctype', 'text/html'), len(body), item.get('final', url)
    return fetch


def evaluate_case(qid, question, corpus, chat, driver='script', profile='short', network='tor', engines=None):
    with tempfile.TemporaryDirectory(prefix='ds-replay-') as td:
        out = Path(td) / 'out'
        job = dict(question=question, profile=profile, network=network, driver=driver,
                   append_only=(driver in ('agent', 'hybrid')), inline_support=(driver in ('agent', 'hybrid')))
        eng = engines if engines is not None else E.load(SRC / 'engines')[0]
        if driver == 'agent':
            import agent_scout
            sc = agent_scout.AgentScout(job, out, chat=chat, fetcher=make_fetcher(corpus), engines=eng)
        else:
            sc = S.Scout(job, out, chat=chat, fetcher=make_fetcher(corpus), engines=eng)
        status = sc.run()
        g = G.gate(out, Path(td) / 'clean')
        notes = [json.loads(l) for l in (Path(td) / 'clean' / 'dossier.jsonl').read_text().splitlines() if l.strip()]
        found, total, facts = SC.score(qid, notes)
        run = json.loads((out / 'run.json').read_text())
        return dict(
            qid=qid, driver=driver, status=status, gate_ok=g['ok'],
            facts_found=found, facts_total=total, fact_recall=round(found / max(1, total), 3),
            notes=len(notes), sites=len(g['sites']),
            onion_notes=g['kinds'].get('onion', 0),
            multi_source_notes=g['multi_source_notes'],
            unsupported=run.get('unsupported_notes', 0),
            rejected_quotes=run.get('rejected_quotes', 0),
            bad_json=sum(1 for e in run.get('events', []) if e.get('kind') == 'bad_json'),
            report_issues=len(g.get('report_check', [])),
            contradictions=len(g.get('contradictions', [])),
            mirrors_skipped=run.get('mirrors_skipped', 0),
            seconds=run.get('seconds', 0),
            facts=facts,
        )


if __name__ == '__main__':
    print('Import evaluate_case() or pass a frozen corpus JSON with a chat backend.')
