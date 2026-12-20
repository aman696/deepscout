"""Generate a manual review scoring sheet (Markdown or CSV) from a gated dossier.

Usage:
  python3 eval/review_sheet.py JOB_DIR [--csv] [-o OUT]
Columns: note_id, kind, site, claim, quote_excerpt, verdict (useful|wrong|unsupported), notes
"""
import csv, io, json, sys
from pathlib import Path
from urllib.parse import urlsplit


def build_rows(job_dir):
    d = Path(job_dir) / 'clean' / 'dossier.jsonl'
    if not d.is_file():
        return []
    rows = []
    for line in d.read_text('utf-8', 'replace').splitlines():
        if not line.strip():
            continue
        n = json.loads(line)
        rows.append({
            'id': f'n{n["id"]}',
            'kind': n.get('kind', ''),
            'site': urlsplit(n.get('url', '')).hostname or '',
            'claim': n.get('claim', ''),
            'quote': n.get('quote', '')[:240],
            'verdict': '',
            'notes': '',
        })
    return rows


def render_markdown(rows, title='Manual Review Sheet'):
    lines = [f'# {title}', '', 'Mark each row: `useful`, `wrong`, or `unsupported`.', '',
             '| ID | Kind | Site | Claim | Quote (excerpt) | Verdict | Notes |',
             '|---|---|---|---|---|---|---|']
    def esc(s): return str(s).replace('|', '\\|').replace('\n', ' ')
    for r in rows:
        lines.append(f'| {r["id"]} | {r["kind"]} | `{esc(r["site"])}` | {esc(r["claim"])} | {esc(r["quote"])} | [ ] useful / wrong / unsupported | |')
    return '\n'.join(lines) + '\n'


def render_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=['id', 'kind', 'site', 'claim', 'quote', 'verdict', 'notes'])
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    job_dir = argv[0]
    as_csv = '--csv' in argv
    out_path = argv[argv.index('-o') + 1] if '-o' in argv else None
    rows = build_rows(job_dir)
    text = render_csv(rows) if as_csv else render_markdown(rows, title=f'Review Sheet: {Path(job_dir).name}')
    if out_path:
        Path(out_path).write_text(text, 'utf-8')
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
