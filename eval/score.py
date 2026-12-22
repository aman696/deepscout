"""Score research runs against the answer keys (eval/answer_keys.json): how many known facts the kept notes cover.

  python3 eval/score.py RESULTS_DIR [--jobs DIR]     RESULTS_DIR = a bench_s6 output folder (results.json)
Prints a table per question and profile and writes score.json next to results.json.
"""
import json, os, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEYS = json.loads((HERE / 'answer_keys.json').read_text())
QUESTIONS = json.loads((HERE / 'questions.json').read_text())


def hit(keyword, text):
    k = keyword.lower()
    whole = len(k) <= 4 or keyword.isupper()
    rx = r'(?<![a-z0-9])' + re.escape(k) + (r'(?![a-z0-9])' if whole else '')
    return re.search(rx, text) is not None


def score(qid, notes):
    text = ' '.join(f"{n.get('claim', '')} {n.get('quote', '')}" for n in notes).lower()
    facts = KEYS.get(qid, [])
    found = [f['fact'] for f in facts if any(hit(k, text) for k in f['any'])]
    return len(found), len(facts), found


def quality_metrics(notes, gate_json=None, run_json=None):
    """Compute richer reliability metrics alongside answer-key fact recall."""
    g = gate_json or {}
    r = run_json or g.get('run') or {}
    n_notes = len(notes)
    rejected = int(r.get('rejected_quotes') or 0)
    unsupported = int(r.get('unsupported_notes') or 0)
    denom = n_notes + rejected + unsupported
    unsupported_rate = round(unsupported / denom, 3) if denom else 0.0
    onion_shas = {n.get('page_sha256') for n in notes if n.get('kind') == 'onion' and n.get('page_sha256')}
    unique_onion_notes = len({(n.get('page_sha256'), n.get('claim', '').lower()) for n in notes if n.get('kind') == 'onion'})
    issues = len(g.get('report_check') or [])
    citation_faithfulness = round(1.0 / (1.0 + issues / max(1, n_notes)), 3) if n_notes else 0.0
    valid_turn_rate = None
    for ev in (r.get('events') or []):
        if ev.get('kind') == 'agent_summary' and ev.get('valid_turn_rate') is not None:
            valid_turn_rate = ev['valid_turn_rate']
    return dict(
        unsupported_rate=unsupported_rate,
        rejected_quotes=rejected,
        unsupported_notes=unsupported,
        unique_onion_pages=len(onion_shas),
        unique_onion_notes=unique_onion_notes,
        multi_source_notes=int(g.get('multi_source_notes') or 0),
        report_issues=issues,
        citation_faithfulness=citation_faithfulness,
        valid_turn_rate=valid_turn_rate,
    )


def main(argv):
    res_dir = Path(argv[0]); jobs = Path(argv[argv.index('--jobs') + 1]) if '--jobs' in argv else Path(os.environ.get('CACHY_RESEARCH_JOBS') or '/mnt/shared/AI/vm/cachy-research-jobs')
    results = json.loads((res_dir / 'results.json').read_text())
    out, rows = {}, []
    for key, r in sorted(results.items()):
        qid = 'q%02d' % (QUESTIONS.index(r['question']) + 1)
        jdir = jobs / r['job']
        d = jdir / 'clean' / 'dossier.jsonl'
        notes = [json.loads(l) for l in d.read_text().splitlines() if l.strip()] if d.exists() else []
        gj = json.loads((jdir / 'gate.json').read_text()) if (jdir / 'gate.json').is_file() else {}
        rj = json.loads((jdir / 'export' / 'out' / 'run.json').read_text()) if (jdir / 'export' / 'out' / 'run.json').is_file() else {}
        f, t, found = score(qid, notes)
        qm = quality_metrics(notes, gj, rj)
        out[key] = dict(question=qid, profile=r['profile'], found=f, total=t, facts=found, notes=len(notes), **qm)
        rows.append((key, f, t, len(notes), qm['unique_onion_pages'], qm['unsupported_rate'], qm['citation_faithfulness']))
    for key, f, t, n, on, ur, cf in rows:
        print(f'{key:12} {f}/{t} facts  ({n:2d} notes, {on} onion pgs, unsup={ur:.2f}, faith={cf:.2f})')
    for prof in sorted({v['profile'] for v in out.values()}):
        xs = [v for v in out.values() if v['profile'] == prof]
        avg_ur = sum(v['unsupported_rate'] for v in xs) / max(1, len(xs))
        avg_cf = sum(v['citation_faithfulness'] for v in xs) / max(1, len(xs))
        tot_on = sum(v['unique_onion_pages'] for v in xs)
        print(f'{prof}: {sum(v["found"] for v in xs)}/{sum(v["total"] for v in xs)} facts = {100 * sum(v["found"] for v in xs) / max(1, sum(v["total"] for v in xs)):.0f}%'
              f' | onion_pages={tot_on} | avg_unsup={avg_ur:.2f} | avg_faith={avg_cf:.2f}')
    (res_dir / 'score.json').write_text(json.dumps(out, indent=1))


if __name__ == '__main__':
    main(sys.argv[1:])
