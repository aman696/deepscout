"""Host-side gate for a scout's export. Everything from the scout VM is untrusted.

Checks: only the expected files; size caps; strict schema per record; text only (no control characters, no long base64
runs, no binary/program signatures, no private keys or common API-token shapes); URLs http(s) only; every note marked
verified; report citations must name existing notes. Bad records are removed and listed, not silently fixed.
Writes gate.json (machine) and gate.md (for Aman's review) next to the export; the clean dossier goes to clean/.
"""
import hashlib, json, re, shutil, sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

# The content stop-list is enforced here too: the scout VM is untrusted, so its own filter is not enough.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import footprint as F                      # noqa: E402
from gate_checks import CAPS, CTRL, HEALTH_MAX, ZW_STRIP, check_note, clean_health, clean_unread, text_problem       # noqa: E402, F401
from gate_render import RENDER_CTRL, health_line, render, safe, safe_report, verifier_line   # noqa: E402, F401  (re-exported)
from gate_review import cross_check, find_contradictions, find_stale, report_check, source_tag                       # noqa: E402
from pagetext import norm                  # noqa: E402
from stoplist import LEGAL_TERM, blocked   # noqa: E402  (host copies of stoplist.py and blocklist.txt, not the VM's)

FILES = {'dossier.jsonl': 5 * 2**20, 'searches.jsonl': 10 * 2**20, 'pages.jsonl': 5 * 2**20, 'report.md': 512 * 2**10,
         'run.json': 2**20, 'transcript.jsonl': 40 * 2**20, 'snapshots.jsonl': 20 * 2**20}


def _check_files(raw):
    """Only the expected files, each a regular file within its size cap; starts the result."""
    res = dict(ok=True, refused=[], files={}, unexpected=[])
    for f in sorted(raw.iterdir()) if raw.exists() else []:
        if f.name not in FILES: res['unexpected'].append(f.name)
    for name, cap in FILES.items():
        p = raw / name
        if not p.exists(): res['files'][name] = 'missing'; continue
        if p.is_symlink() or not p.is_file(): res['files'][name] = 'not a regular file'; res['ok'] = False; continue
        if p.stat().st_size > cap: res['files'][name] = f'over {cap} bytes'; res['ok'] = False; continue
        res['files'][name] = p.stat().st_size
    if res['unexpected']: res['ok'] = False
    for req_file in ('dossier.jsonl', 'run.json'):
        if not isinstance(res['files'].get(req_file), int):
            res['refused'].append(dict(file=req_file, why='missing required file'))
            res['ok'] = False
    return res


def _read_snapshots(raw, res, footprint=None):
    """Page texts from the VM: {page_sha256: (normalised text, url)} and the texts the answer model may use."""
    snapshots = {}; page_texts = []
    for li, line in enumerate((raw / 'snapshots.jsonl').read_text('utf-8', 'replace').splitlines(), 1):
        if not line.strip(): continue
        try:
            sn = json.loads(line)
        except ValueError:
            res['refused'].append(dict(file='snapshots.jsonl', line=li, why='not JSON'))
            res['ok'] = False
            continue
        if not isinstance(sn, dict) or not isinstance(sn.get('page_sha256'), str) or not isinstance(sn.get('text'), str):
            res['refused'].append(dict(file='snapshots.jsonl', line=li, why='bad schema'))
            continue
        sha_k = sn['page_sha256']
        if sha_k in snapshots:
            res['refused'].append(dict(file='snapshots.jsonl', line=li, why='duplicate page_sha256'))
            res['ok'] = False
            continue
        cat = blocked(ZW_STRIP.sub('', sn['text']), str(sn.get('url') or ''))
        tp = text_problem(sn['text']) or (_footprint_problem(sn['text'], str(sn.get('url') or ''), footprint) if footprint else None)
        if cat or tp:
            res['refused'].append(dict(file='snapshots.jsonl', line=li, why=f'block-list ({cat})' if cat else tp))
            continue
        snapshots[sha_k] = (norm(sn['text']), str(sn.get('url') or ''))
        su = urlsplit(str(sn.get('url') or ''))
        if su.scheme in ('http', 'https') and su.hostname and len(sn['url']) <= CAPS['url'] and not text_problem(sn['url']):
            page_texts.append(dict(url=sn['url'], text=RENDER_CTRL.sub('', sn['text'])))
    return snapshots, page_texts


def _footprint_problem(text, url, token):
    """Footprint runs: the VM should have taken out secrets and other people already; whatever still looks like one is refused."""
    return F.problem(text, token) or (None if F.url_ok(url, token) else 'address with a login or another person\'s data')


def _footprint_note(n, token):
    """A footprint note says one thing only, and its quote shows it."""
    if n['claim'] != f'{token} is mentioned on this page' or 'translation' in n: return 'claim: not the one of a footprint run'
    if not F.mention(token).search(n['quote']): return 'quote: does not mention the token'
    return next((w for w in (_footprint_problem(n[k], n['url'], token) for k in ('quote', 'title')) if w), None)


def _read_notes(raw, res, snapshots, has_snapshots, require_snapshots, footprint=None):
    """The notes that pass every check; each quote is looked up again in the page snapshot."""
    notes = []
    if isinstance(res['files'].get('dossier.jsonl'), int):
        for i, line in enumerate((raw / 'dossier.jsonl').read_text('utf-8', 'replace').splitlines(), 1):
            if not line.strip(): continue
            try: n = json.loads(line)
            except ValueError: res['refused'].append(dict(file='dossier.jsonl', line=i, why='not JSON')); continue
            why = check_note(n) or (_footprint_note(n, footprint) if footprint else None)
            if not why and require_snapshots and not has_snapshots:
                why = 'snapshots.jsonl missing — cannot re-verify quote on host'
                res['ok'] = False
            elif not why and has_snapshots:
                snap = snapshots.get(n['page_sha256'])
                if snap is None: why = 'no exported page snapshot for page_sha256'
                elif snap[1] and snap[1] != n['url']: why = 'snapshot url mismatch'
                elif norm(n['quote']) not in snap[0]: why = 'quote not found in exported page snapshot'
            if why: res['refused'].append(dict(file='dossier.jsonl', line=i, why=why, url=(F.safe_url(str(n.get('url', '')), footprint) if footprint else str(n.get('url', '')))[:200] if isinstance(n, dict) else ''))
            else: notes.append(n)
    return notes


def _read_report(raw, res, notes, footprint=None):
    """The scout's report, or '' if refused; citations of notes that do not exist are removed."""
    ids = {f'n{n["id"]}' for n in notes}
    report = ''
    if isinstance(res['files'].get('report.md'), int):
        report = (raw / 'report.md').read_text('utf-8', 'replace')
        # The report may use the legal term only if an accepted note from a reporting site does.
        src = next((n['url'] for n in notes if LEGAL_TERM.search(n['claim'] + ' ' + n['quote'])), '')
        cat = blocked(ZW_STRIP.sub('', report), src)
        p = text_problem(report) or (f'block-list ({cat})' if cat else None)
        if footprint: p = p or F.problem(re.sub(r'\[n\d+\]', '', report), footprint)
        if p:
            res['refused'].append(dict(file='report.md', why=p))
            res['ok'] = False
            report = ''
        else: report = re.sub(r'\[(n\d+)\]', lambda m: m.group(0) if m.group(1) in ids else '[removed]', report)
    return report


def _has_ctrl(v):
    if isinstance(v, str): return bool(CTRL.search(v))
    if isinstance(v, dict): return any(_has_ctrl(k) or _has_ctrl(x) for k, x in v.items())
    if isinstance(v, list): return any(_has_ctrl(x) for x in v)
    return False


def _read_run(raw, res):
    """run.json as a dict; {} if it is not one."""
    run = {}
    if isinstance(res['files'].get('run.json'), int):
        run_raw = (raw / 'run.json').read_text('utf-8', 'replace')
        if CTRL.search(run_raw):
            res['refused'].append(dict(file='run.json', why='control characters'))
            res['ok'] = False
        try:
            parsed_run = json.loads(run_raw)
            if isinstance(parsed_run, dict):
                run = parsed_run
                if _has_ctrl(run) and not any(r.get('file') == 'run.json' and r.get('why') == 'control characters' for r in res['refused']):
                    res['refused'].append(dict(file='run.json', why='control characters'))
                    res['ok'] = False
            else:
                res['refused'].append(dict(file='run.json', why='not a JSON object')); res['ok'] = False
        except ValueError:
            res['refused'].append(dict(file='run.json', why='not JSON')); res['ok'] = False
    return run


def _read_pages(raw, res):
    """pages.jsonl as {url: metadata}; used for page dates and, checked again, for titles."""
    pages_meta = {}
    if isinstance(res['files'].get('pages.jsonl'), int):
        for line in (raw / 'pages.jsonl').read_text('utf-8', 'replace').splitlines():
            if not line.strip(): continue
            try:
                pg = json.loads(line)
                if isinstance(pg, dict) and isinstance(pg.get('url'), str): pages_meta[pg['url']] = pg
            except ValueError:
                pass
    return pages_meta


def _add_titles(page_texts, pages_meta, footprint=None):
    """The page's own title, only for the list the user sees; it passes the same checks as the text."""
    for p in page_texts:
        t = pages_meta.get(p['url'], {}).get('title')
        if not isinstance(t, str) or not t.strip() or len(t) > CAPS['title'] or (footprint and F.problem(t, footprint)): continue
        if not text_problem(t) and not blocked(ZW_STRIP.sub('', t), p['url']): p['title'] = RENDER_CTRL.sub('', t).strip()


def _write_clean(out, res, notes, report, page_texts):
    """clean/ for the builder; page texts, gate.json and gate.md beside it."""
    if out.exists(): shutil.rmtree(out)
    out.mkdir(parents=True)
    with open(out / 'dossier.jsonl', 'w') as f:
        for n in notes: f.write(json.dumps(n, ensure_ascii=False) + '\n')
    (out / 'report.md').write_text(safe_report(report))
    res['clean_sha256'] = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.iterdir())}
    # Full text of the pages that passed, for the answer model on the host. Beside clean/, so it never reaches a builder VM.
    pt = ''.join(json.dumps(p, ensure_ascii=False) + '\n' for p in page_texts)
    (out.parent / 'page_texts.jsonl').write_text(pt)
    res['page_texts'] = dict(n=len(page_texts), sha256=hashlib.sha256(pt.encode()).hexdigest())
    (out.parent / 'gate.json').write_text(json.dumps(res, indent=1))     # reports sit beside clean/, in the job folder
    (out.parent / 'gate.md').write_text(render(res, notes, report))


def gate(raw, out=None, require_snapshots=True, minicheck=False, minicheck_scorer=None, footprint=None):
    """footprint: the token of a footprint run, from the host; its notes and texts are checked for leaked data as well."""
    if footprint is not None and not F.token_kind(footprint): raise ValueError('footprint: bad token')
    raw = Path(raw); out = Path(out or raw.parent / 'clean')
    res = _check_files(raw)
    snapshots = {}; page_texts = []
    has_snapshots = isinstance(res['files'].get('snapshots.jsonl'), int)
    if has_snapshots: snapshots, page_texts = _read_snapshots(raw, res, footprint)
    notes = _read_notes(raw, res, snapshots, has_snapshots, require_snapshots, footprint)
    report = _read_report(raw, res, notes, footprint)
    run = _read_run(raw, res)
    if isinstance(run.get('notes'), int) and not isinstance(run.get('notes'), bool) and run['notes'] > 0 and not notes:
        res['refused'].append(dict(file='dossier.jsonl', why='run.json claims notes > 0 but no valid notes remain'))
        res['ok'] = False
    if require_snapshots and not has_snapshots:
        res['refused'].append(dict(file='snapshots.jsonl', why='missing required file'))
        res['ok'] = False
    pages_meta = _read_pages(raw, res)
    stale_pages = find_stale(notes, pages_meta)
    _add_titles(page_texts, pages_meta, footprint)
    mc_res = None
    if minicheck or minicheck_scorer is not None:
        import verifier as V
        mc_res = V.verify_notes(notes, scorer=minicheck_scorer)
    sites = Counter(urlsplit(n['url']).hostname for n in notes)
    tags = {urlsplit(n['url']).hostname: source_tag(n['url'], n['label']) for n in notes}
    confirmed = cross_check(notes)
    res['unread'] = clean_unread(run.get('unread'))
    if footprint: res['unread'] = [u for u in res['unread'] if not _footprint_problem(u['title'], u['url'], footprint)]
    res['engine_health'] = clean_health(run.get('engine_health'))
    contradictions = find_contradictions(notes)
    checks = report_check(report, notes, run.get('question', '')) if report else []
    res.update(notes=len(notes), refused_notes=sum(1 for r in res['refused'] if r['file'] == 'dossier.jsonl'),
               kinds=dict(Counter(n['kind'] for n in notes)), labels=dict(Counter(n['label'] or 'none' for n in notes)),
               sites=dict(sites.most_common()), source_tags=tags, confirmed_by={f'n{k}': v for k, v in confirmed.items()},
               multi_source_notes=sum(1 for v in confirmed.values() if v), contradictions=contradictions, report_check=checks,
               snapshot_verified=bool(has_snapshots), stale_pages=stale_pages, minicheck=mc_res,
               dossier_version=run.get('dossier_version', 1),
               run={k: run.get(k) for k in ('dossier_version', 'exit_ip', 'status', 'profile', 'network', 'rounds', 'used_queries',
               'pages', 'notes', 'rejected_quotes', 'unsupported_notes', 'mbytes', 'model_calls', 'tokens', 'seconds', 'engines', 'engine_errors', 'blocked_hosts', 'timing', 'extras', 'pages_cleaned')})
    _write_clean(out, res, notes, report, page_texts)
    return res


if __name__ == '__main__':
    use_mc = '--minicheck' in sys.argv[2:]
    r = gate(sys.argv[1], minicheck=use_mc)
    print(json.dumps({k: r[k] for k in ('ok', 'notes', 'refused_notes', 'kinds', 'sites')}, indent=1))
