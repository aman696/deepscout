"""Score research runs against the answer keys (eval/answer_keys.json): how many known facts the kept notes cover.

  python3 eval/score.py RESULTS_DIR [--jobs DIR]     RESULTS_DIR = a bench_s6 output folder (results.json)
Prints a table per question and profile and writes score.json next to results.json.
"""
import json, re, sys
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


def main(argv):
    res_dir = Path(argv[0]); jobs = Path(argv[argv.index('--jobs') + 1]) if '--jobs' in argv else Path('/mnt/shared/AI/vm/cachy-research-jobs')
    results = json.loads((res_dir / 'results.json').read_text())
    out, rows = {}, []
    for key, r in sorted(results.items()):
        qid = 'q%02d' % (QUESTIONS.index(r['question']) + 1)
        d = jobs / r['job'] / 'clean' / 'dossier.jsonl'
        notes = [json.loads(l) for l in d.read_text().splitlines() if l.strip()] if d.exists() else []
        f, t, found = score(qid, notes)
        out[key] = dict(question=qid, profile=r['profile'], found=f, total=t, facts=found, notes=len(notes))
        rows.append((key, f, t, len(notes)))
    for key, f, t, n in rows: print(f'{key:12} {f}/{t} facts  ({n} notes)')
    for prof in sorted({v['profile'] for v in out.values()}):
        xs = [v for v in out.values() if v['profile'] == prof]
        print(f'{prof}: {sum(v["found"] for v in xs)}/{sum(v["total"] for v in xs)} facts = {100 * sum(v["found"] for v in xs) / max(1, sum(v["total"] for v in xs)):.0f}%')
    (res_dir / 'score.json').write_text(json.dumps(out, indent=1))


if __name__ == '__main__':
    main(sys.argv[1:])
