"""cachy-research: scout -> gate -> (Aman approves) -> no-network builder.

  cachy-research searxng start|stop|status        the SearXNG VM (install once: see docs/research/deep-search.md)
  cachy-research run NAME "question" [--net tor|internet] [--profile plain|short|deep] [--driver script|agent] [--extras on|off] [--engines a,b] [--keep]
  cachy-research approve NAME                      after reading jobs/NAME/gate.md
  cachy-research build NAME                        creates builder-NAME (network = "none") with the approved dossier

Every scout VM is created for one run and destroyed afterwards (unless --keep). Only the exported files leave it, and
they pass gate.py before anything else sees them. Qwen must already be running (qwen --no-web); this tool never starts
or stops it.
"""
import argparse, hashlib, importlib.util, json, os, re, shlex, shutil, signal, socket, subprocess as sp, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = Path(os.environ.get('CACHY_REPO', HERE.parent))      # deepscout sits at search/ inside cachyos-replica (git submodule)
CACHY = [sys.executable, '-I', '-B', str(TOP / 'm5' / 'cachy.py')]
HOME = Path(os.environ.get('CACHY_RESEARCH_HOME', '/mnt/shared/AI/vm/cachy-research'))
JOBS = Path(os.environ.get('CACHY_RESEARCH_JOBS', '/mnt/shared/AI/vm/cachy-research-jobs'))
BASE = os.environ.get('CACHY_RESEARCH_BASE', 'base-20261216-node')
PI = 'pi-0.73.1'
NAME_RE = re.compile(r'[a-z0-9][a-z0-9-]{0,15}')
MODEL_RE = re.compile(r'[A-Za-z0-9._-]{1,80}')


def check_name(name):
    if not NAME_RE.fullmatch(str(name)): raise ResearchError('NAME must match [a-z0-9][a-z0-9-]{0,15}')
    return name
SCOUT_FILES = ['scout.py', 'agent_scout.py', 'engines.py', 'minidom.py', 'blocklist.txt', 'extras.py', 'sources.toml']
DEPS = Path(os.environ.get('DEEPSCOUT_DEPS', '/mnt/shared/AI/vm/deepscout-deps'))   # big files on the shared drive
DEPS_LOCK = HERE / 'deps' / 'deps.lock'                                            # their hashes, on the Linux disk
DEPS_MODEL = 'minilm-l6'           # bge-m3 (561 MB) is over the 64 MiB import cap per file; it needs its own disk image
EXPORTS = ['dossier.jsonl', 'searches.jsonl', 'pages.jsonl', 'report.md', 'run.json', 'transcript.jsonl', 'snapshots.jsonl', 'js_needed.jsonl']

_s = importlib.util.spec_from_file_location('gate', HERE / 'gate.py'); G = importlib.util.module_from_spec(_s); _s.loader.exec_module(G)


class ResearchError(Exception): pass


def stage_extras(stage, include_model=True):
    """Copy the page cleaner, PDF reader and (optionally) small reranker into the scout's import folder after checking
    every file against deps.lock. When bge-m3-int8 is mounted as a read-only disk image, include_model=False skips
    copying the small minilm-l6 model."""
    if not DEPS.is_dir(): return f'off ({DEPS} not found)'
    want = {}
    for line in DEPS_LOCK.read_text().splitlines():
        if line.strip() and not line.startswith('#'):
            h, rel = line.split(None, 1); want[rel.strip()] = h
    pick = [r for r in want if r.startswith('wheels/') or (include_model and r.startswith(f'models/{DEPS_MODEL}/'))]
    for rel in pick:
        src = DEPS / rel
        if not src.is_file() or src.is_symlink(): raise ResearchError(f'extras: {rel} missing in {DEPS} (or use --extras off)')
        h = hashlib.sha256()
        with open(src, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''): h.update(chunk)
        if h.hexdigest() != want[rel]: raise ResearchError(f'extras: {rel} does not match deps.lock - not using it (tampered or re-downloaded?)')
        dst = stage / 'deps' / rel; dst.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(src, dst)
    return f'on ({len(pick)} files checked)'


def env():
    if not Path('/mnt/shared/AI/vm').is_dir(): raise ResearchError('/mnt/shared is not mounted (no fallback to the Linux disk)')
    HOME.mkdir(parents=True, exist_ok=True); JOBS.mkdir(parents=True, exist_ok=True)
    return dict(os.environ, CACHY_HOME=str(HOME))


def cachy(*args, timeout=600, check=True):
    r = sp.run(['nice', '-n', '10'] + CACHY + list(args), env=env(), capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0: raise ResearchError(f'cachy {" ".join(args[:2])} failed: {(r.stdout + r.stderr)[-1500:]}')
    return r


def _stop_scout(sess, wait_s=20, force_s=20):
    """Stop a throwaway scout VM quickly; catch TimeoutExpired so --force and destroy always run."""
    try:
        cachy('stop', sess, timeout=wait_s, check=False)
    except sp.TimeoutExpired:
        pass
    if state(sess) not in (None, 'stopped'):
        try:
            cachy('stop', sess, '--force', timeout=force_s, check=False)
        except sp.TimeoutExpired:
            pass


def state(name):
    r = cachy('status', name, '--json', check=False)
    try: return json.loads(r.stdout).get('state')
    except ValueError: return None


def qwen_up():
    try: socket.create_connection(('127.0.0.1', 8095), 2).close(); return True
    except OSError: return False


def verify_engine(port=8095):
    """Run cachy's engine gate before booting a scout VM so misconfigured servers (e.g. missing --no-web) fail fast."""
    gp = TOP / 'm4' / 'engine_gate.py'
    if not gp.is_file():
        alt = Path.home() / 'cachyos-replica' / 'm4' / 'engine_gate.py'
        gp = alt if alt.is_file() else gp
    if not gp.is_file(): return False, f'engine gate not found ({gp}): run from cachyos-replica or set CACHY_REPO'   # fail closed
    spec = importlib.util.spec_from_file_location('engine_gate', gp)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    ok, detail = mod.verify_port(port)
    if ok: return True, ''
    probs = '; '.join(detail.get('problems', [])) or 'engine failed verification'
    return False, probs


# ---------------------------------------------------------------- SearXNG VM
def searxng(action):
    st = state('searxng')
    if st is None: raise ResearchError('no searxng session: install it first (docs/research/deep-search.md, "Install SearXNG")')
    if action == 'status': print(f'searxng: {st}'); return st
    if action == 'start' and st != 'running': cachy('start', 'searxng', timeout=300)
    if action == 'stop' and st == 'running': cachy('stop', 'searxng', timeout=300)
    print(f'searxng: {state("searxng")}')


# ---------------------------------------------------------------- run
def stage_prior_notes(stage, lib_path, question, limit=10):
    """Query an explicitly approved FTS5 library and stage background prior_notes.json (never bypasses fresh verification)."""
    lp = Path(lib_path)
    if not lp.is_file():
        raise ResearchError(f'library not found: {lp}')
    import library as L
    lib = L.Library(lp)
    try:
        hits = lib.search(question, limit=limit)
    finally:
        lib.close()
    cur_year = time.gmtime().tm_year
    out = []
    for h in hits:
        fetched = str(h.get('fetched') or '')[:10]
        yr = int(fetched[:4]) if len(fetched) >= 4 and fetched[:4].isdigit() else 0
        out.append({'claim': h.get('claim', '')[:500], 'url': h.get('url', '')[:200], 'prior_date': fetched,
                    'tag': h.get('tag', ''), 'stale': bool(yr and cur_year - yr > 2)})
    (stage / 'prior_notes.json').write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return len(out)


def _cachy_js_runner(JF, job_dir):
    """Build a live hardened sibling Lightpanda VM runner via cachy (always stops + destroys VM)."""
    def run_one(manifest, req, timeout_s):
        m = re.search(r'^name\s*=\s*"([^"]+)"', manifest, re.M)
        if not m:
            raise JF.JSFetchError('manifest missing session name')
        sess = m.group(1)
        mpath = Path(job_dir) / f'{sess}.toml'
        mpath.write_text(manifest)
        try:
            cachy('create', str(mpath), timeout=120)
            cachy('start', sess, timeout=120)
            url_q = shlex.quote(req['url'])
            cmd = (f'timeout {int(req.get("timeout_s", 25))} '
                   f'/opt/lp-1.0.10/lightpanda fetch --dump html {url_q}')
            r = cachy('exec', '--timeout', str(int(timeout_s)), sess, '--', cmd,
                      timeout=int(timeout_s) + 15, check=False)
            raw_html = (r.stdout or '')[:JF.MAX_BYTES]
            if r.returncode != 0 or not raw_html.strip():
                return json.dumps({
                    'ok': False, 'final_url': req['url'], 'title': '', 'text': '',
                    'links': [], 'sha256': '', 'truncated': False,
                    'error': f'lightpanda exit {r.returncode}: {(r.stderr or "")[:160]}',
                }).encode('utf-8')
            text = JF.strip_hidden_html(raw_html)
            truncated = False
            if len(text.encode('utf-8')) > JF.MAX_BYTES:
                text = text.encode('utf-8')[:JF.MAX_BYTES].decode('utf-8', 'ignore')
                truncated = True
            return json.dumps({
                'ok': True, 'final_url': req['url'], 'title': '',
                'text': text, 'links': [],
                'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                'truncated': truncated, 'error': None,
            }).encode('utf-8')
        finally:
            if state(sess) not in (None, 'stopped'):
                _stop_scout(sess, wait_s=20, force_s=20)
            cachy('destroy', sess, '--yes', check=False)
    return run_one


def run_js_fallback(export_out, run_id, network, profile, base_img=BASE, disks=('lp-1.0.10',), runner=None):
    """Run opt-in host-orchestrated Lightpanda sibling js-fetch VM for URLs queued in js_needed.jsonl."""
    needed_p = Path(export_out) / 'js_needed.jsonl'
    if not needed_p.is_file():
        return []
    jf_path = TOP / 'net' / 'jsfetch.py'
    if not jf_path.is_file():
        alt = Path.home() / 'cachyos-replica' / 'net' / 'jsfetch.py'
        jf_path = alt if alt.is_file() else jf_path
    if not jf_path.is_file():
        return []
    spec = importlib.util.spec_from_file_location('jsfetch', jf_path)
    JF = importlib.util.module_from_spec(spec); spec.loader.exec_module(JF)
    live_runner = runner if runner is not None else _cachy_js_runner(JF, Path(export_out).parent)
    orch = JF.JSFetchOrchestrator(run_id=re.sub(r'[^a-z0-9-]', '', str(run_id).lower())[:12] or 'job',
                                  network='tor' if network == 'tor' else 'internet',
                                  profile=profile, base=base_img, disks=disks, runner=live_runner)
    rows = []
    for line in needed_p.read_text('utf-8', 'replace').splitlines():
        if not line.strip(): continue
        try: item = json.loads(line)
        except ValueError: continue
        if not isinstance(item, dict) or not isinstance(item.get('url'), str): continue
        try:
            res = orch.render(item['url'])
            res['requested_url'] = item['url']
            rows.append(res)
        except JF.JSFetchError as e:
            rows.append({'ok': False, 'requested_url': item['url'], 'error': str(e)[:200]})
            if 'budget exhausted' in str(e) or 'not configured' in str(e):
                break
    if rows:
        out_p = Path(export_out) / 'js_snapshots.jsonl'
        with open(out_p, 'w') as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
    return rows


def run(a):
    check_name(a.name)
    if getattr(a, 'model', None) and not MODEL_RE.fullmatch(a.model): raise ResearchError('--model must match [A-Za-z0-9._-]{1,80}')
    if a.net not in ('tor', 'internet'): raise ResearchError('--net must be tor or internet')
    if not qwen_up(): raise ResearchError('Qwen is not running on 127.0.0.1:8095: start it with `qwen --no-web` first')
    ok_eng, why_eng = verify_engine(8095)
    if not ok_eng:
        raise ResearchError(f'model on 127.0.0.1:8095 failed relay engine gate ({why_eng}); '
                            f'restart offline with `qwen --stop && qwen --abliterated --no-web` (or `qwen --no-web`)')
    job = JOBS / a.name
    # Allow a pre-created ledger.json from cachy-ask's TaskLedger; still refuse any existing job artifacts.
    if job.exists() and (not job.is_dir() or any(p.name != 'ledger.json' for p in job.iterdir())):
        raise ResearchError(f'{job} exists: pick another NAME')
    if state('searxng') != 'running': searxng('start')
    stage = job / 'stage' / 'scout'; (stage / 'engines').mkdir(parents=True)
    for f in SCOUT_FILES: shutil.copy2(HERE / f, stage / f)
    for d in sorted((HERE / 'engines').iterdir()):
        if (d / 'engine.toml').exists(): shutil.copytree(d, stage / 'engines' / d.name, ignore=shutil.ignore_patterns('__pycache__'))
    if (HERE / 'engine').is_dir():
        shutil.copytree(HERE / 'engine', stage / 'engine', ignore=shutil.ignore_patterns('__pycache__'))
    reranker = getattr(a, 'reranker', 'bge-m3')
    use_bge = getattr(a, 'extras', 'on') == 'on' and reranker == 'bge-m3'
    extras = stage_extras(stage, include_model=not use_bge) if getattr(a, 'extras', 'on') == 'on' else 'off (--extras off)'
    tools_mode = getattr(a, 'tools', 'json')
    lib_count = stage_prior_notes(stage, a.use_library, a.question) if getattr(a, 'use_library', None) else 0
    print(f'cachy-research: extras {extras}; reranker {reranker}; tools {tools_mode}' + (f'; prior_notes {lib_count}' if lib_count else ''), file=sys.stderr)
    spec = dict(question=a.question, profile=a.profile, driver=a.driver, network='tor' if a.net == 'tor' else 'warp',
                health_check=not getattr(a, 'no_health_check', False),
                append_only=(a.driver in ('agent', 'hybrid')), inline_support=(a.driver in ('agent', 'hybrid')),
                native_tools=(tools_mode == 'native'),
                log_exit_ip=True, onion_liveness_check=getattr(a, 'onion_liveness', False),
                export_snapshots=not getattr(a, 'no_export_snapshots', False),
                js_fallback=(getattr(a, 'js_fallback', 'off') == 'on'))
    if a.engines: spec['engines'] = a.engines.split(',')
    (stage / 'job.json').write_text(json.dumps(spec, indent=1))
    sess = f'scout-{a.name}'
    manifest = job / 'scout.toml'
    disks = f'["{PI}", "bge-m3-int8"]' if use_bge else f'["{PI}"]'
    env_block = '\n[env]\nDEEPSCOUT_MODEL_DIR = "/opt/bge-m3-int8/bge-m3"\n' if use_bge else ''
    manifest.write_text(f'name = "{sess}"\nbase = "{BASE}"\ndisks = {disks}\nmodel = true\ntool_profile = "scout"\ncpus = 2\nmemory = "2048M"\n'
                        f'storage = "1G"\nnetwork = "{a.net}"\nservices = ["searxng"]\n{env_block}')
    t0 = time.monotonic(); log = []
    def step(*x, **k):
        print(f'cachy-research [{round(time.monotonic() - t0, 1)}s]: {" ".join(x[:2])}', file=sys.stderr, flush=True)
        r = cachy(*x, **k); log.append(' '.join(x[:2])); return r
    try:
        step('create', str(manifest))
        step('import', sess, str(stage), '--to', '/workspace/import')
        step('start', sess, timeout=300)
        minutes = {'plain': 15, 'short': 25, 'deep': 45}[a.profile]
        py_cmd = (('DEEPSCOUT_MODEL_DIR=/opt/bge-m3-int8/bge-m3 ' if use_bge else '')
                  + (f'SCOUT_MODEL={shlex.quote(a.model)} ' if getattr(a, 'model', None) else '')
                  + 'python3 /workspace/import/scout/scout.py /workspace/import/scout/job.json /workspace/out')
        r = cachy('exec', '--timeout', str(minutes * 60 + 600), sess, '--', py_cmd, timeout=minutes * 60 + 900, check=False)
        (job / 'scout.log').write_text(r.stdout[-200000:] + r.stderr[-20000:])
        present = cachy('exec', '--timeout', '60', sess, '--', 'ls /workspace/out', check=False).stdout.split()
        files = [f'out/{f}' for f in EXPORTS if f in present]
        if files: step('export', sess, *files, '--out', str(job / 'export'), timeout=600)
    finally:
        for sg in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT): signal.signal(sg, signal.SIG_IGN)   # cleanup is not interruptible
        if state(sess) not in (None, 'stopped'):
            _stop_scout(sess, wait_s=20, force_s=20)
        if not a.keep: cachy('destroy', sess, '--yes', check=False)
        if state(sess) not in (None, 'stopped'): print(f'cachy-research: WARNING {sess} is still {state(sess)}; stop it by hand', file=sys.stderr)
        for sg in (signal.SIGTERM, signal.SIGHUP): signal.signal(sg, _stop_on_signal)
        signal.signal(signal.SIGINT, signal.default_int_handler)
    if getattr(a, 'js_fallback', 'off') == 'on':
        js_rows = run_js_fallback(job / 'export' / 'out', a.name, a.net, a.profile)
        print(f'cachy-research: js-fallback processed {len(js_rows)} queued page(s)', file=sys.stderr)
    res = G.gate(job / 'export' / 'out', job / 'clean', require_snapshots=not getattr(a, 'no_export_snapshots', False),
                 minicheck=getattr(a, 'minicheck', False))
    res['wall_s'] = round(time.monotonic() - t0, 1)
    (job / 'gate.json').write_text(json.dumps(res, indent=1))
    print(f'{a.name}: gate {"OK" if res["ok"] else "PROBLEMS"}; {res["notes"]} verified note(s) from {len(res["sites"])} site(s); '
          f'{res["refused_notes"]} refused; {res["wall_s"]} s. Review: {job / "gate.md"}; then: cachy-research approve {a.name}')
    return res


def approve(a):
    check_name(a.name)
    job = JOBS / a.name; g = json.loads((job / 'gate.json').read_text())
    if not g.get('ok') and not getattr(a, 'force', False):
        raise ResearchError(f'gate reported PROBLEMS for {a.name}; review {job / "gate.md"} (or pass --force to override)')
    clean = job / 'clean'
    now = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(clean.iterdir())}
    if now != g['clean_sha256']: raise ResearchError('clean dossier changed since the gate ran; refusing')
    appr = job / 'approved'
    if appr.exists(): raise ResearchError('already approved')
    shutil.copytree(clean, appr)
    (appr / 'APPROVED.json').write_text(json.dumps(dict(files=now, approved=time.strftime('%Y-%m-%dT%H:%M:%S%z')), indent=1))
    for f in appr.iterdir(): os.chmod(f, 0o444)
    print(f'approved {a.name}: {len(now)} file(s); next: cachy-research build {a.name}')


def build(a):
    check_name(a.name)
    job = JOBS / a.name; appr = job / 'approved'
    if not (appr / 'APPROVED.json').exists(): raise ResearchError(f'{a.name} is not approved (cachy-research approve {a.name})')
    rec = json.loads((appr / 'APPROVED.json').read_text())['files']
    for f, h in rec.items():
        if hashlib.sha256((appr / f).read_bytes()).hexdigest() != h: raise ResearchError(f'approved/{f} changed after approval; refusing')
    sess = f'builder-{a.name}'
    m = job / 'builder.toml'
    m.write_text(f'name = "{sess}"\nbase = "{BASE}"\ndisks = ["{PI}"]\nmodel = true\ncpus = 2\nmemory = "2048M"\nstorage = "4G"\n'
                 f'network = "none"\n[import]\nfiles = {json.dumps([str(appr / f) for f in rec])}\nto = "/workspace/dossier"\n')
    cachy('create', str(m))
    print(f'{sess} created: no network; the approved dossier is at /workspace/dossier.\n'
          f'  CACHY_HOME={HOME} bin/cachy-dev start {sess} --attach   then run pi-agent inside')


def show(a):
    """Print gate.md with ANSI colors when stdout is a TTY (plain text otherwise). Strips control chars from file content."""
    check_name(a.name)
    p = JOBS / a.name / 'gate.md'
    if not p.is_file(): raise ResearchError(f'{p} not found')
    color = sys.stdout.isatty() and not os.environ.get('NO_COLOR')
    def c(code, s): return f'\033[{code}m{s}\033[0m' if color else s
    for raw_line in p.read_text('utf-8', 'replace').splitlines():
        line = G.RENDER_CTRL.sub('', raw_line)
        if line.startswith('# '): print(c('1;32' if '— OK' in line else '1;31', line))
        elif line.startswith('## '): print(c('1;36', line))
        elif line.startswith('> '): print(c('33', line))
        elif '[old:' in line or 'not in the cited notes' in line or 'negation' in line: print(c('33', line))
        elif line.startswith('- **n'): print(c('1', line))
        else: print(line)


def prune_jobs(days, root=None, dry_run=False):
    """Delete old unapproved raw exports/transcripts (and page lists) older than `days` days."""
    base = Path(root or JOBS)
    if not base.is_dir(): return []
    cutoff = time.time() - days * 86400
    removed = []
    for job in sorted(base.iterdir()):
        if not job.is_dir(): continue
        for rel in ('export/out/transcript.jsonl', 'export/out/searches.jsonl', 'export/out/pages.jsonl', 'scout.log'):
            f = job / rel
            if f.is_file() and f.stat().st_mtime < cutoff:
                removed.append(str(f))
                if not dry_run: f.unlink()
    return removed


def _stop_on_signal(signum, frame):
    # A plain `kill` (SIGTERM) or a closed terminal (SIGHUP) must still run the cleanup in run(): stop and destroy the
    # scout VM. Python's default for these signals exits at once and would leave a networked VM running.
    raise KeyboardInterrupt(f'signal {signum}')


def main(argv=None):
    for sig in (signal.SIGTERM, signal.SIGHUP): signal.signal(sig, _stop_on_signal)
    p = argparse.ArgumentParser(prog='cachy-research', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    x = sub.add_parser('searxng'); x.add_argument('action', choices=['start', 'stop', 'status'])
    x = sub.add_parser('run'); x.add_argument('name'); x.add_argument('question'); x.add_argument('--net', default='tor')
    x.add_argument('--profile', default='short', choices=['plain', 'short', 'deep']); x.add_argument('--engines'); x.add_argument('--keep', action='store_true')
    x.add_argument('--driver', default='script', choices=['script', 'agent', 'hybrid'], help='script: program plans; agent: Qwen plans; hybrid: script breadth -> agent depth')
    x.add_argument('--extras', default='on', choices=['on', 'off'], help='page cleaner + reranker (hash-checked, from DEEPSCOUT_DEPS)')
    x.add_argument('--reranker', default='bge-m3', choices=['bge-m3', 'minilm-l6'], help='reranker model (bge-m3 via ro disk image, or minilm-l6 imported)')
    x.add_argument('--no-health-check', action='store_true', help='skip probing engines with a benign query at run start')
    x.add_argument('--onion-liveness', action='store_true', help='short parallel liveness probe of onion candidates before reading')
    x.add_argument('--export-snapshots', action='store_true', help='deprecated no-op (snapshots.jsonl is now exported by default)')
    x.add_argument('--no-export-snapshots', action='store_true', help='skip exporting capped snapshots.jsonl (disables host quote re-verification)')
    x.add_argument('--js-fallback', default='off', choices=['on', 'off'], help='opt-in host-orchestrated sibling js-fetch fallback (Lightpanda, default off)')
    x.add_argument('--minicheck', action='store_true', help='run host-side independent MiniCheck-FT5 verifier (flags low-support notes)')
    x.add_argument('--use-library', default=None, help='opt-in path to approved FTS5 library.db for background prior notes')
    x.add_argument('--tools', default='json', choices=['json', 'native'], help='json: prompt-parsed JSON actions; native: OpenAI tool calling via relay scout profile')
    x.add_argument('--model', default=None, help='override model name sent to relay (e.g. mirothinker-v1.5-30b)')
    x = sub.add_parser('show'); x.add_argument('name')
    x = sub.add_parser('prune'); x.add_argument('--days', type=int, default=30); x.add_argument('--dry-run', action='store_true')
    x = sub.add_parser('approve'); x.add_argument('name'); x.add_argument('--force', action='store_true', help='allow approving even when gate.json ok=false')
    x = sub.add_parser('build'); x.add_argument('name')
    a = p.parse_args(argv)
    try:
        if a.cmd == 'searxng': searxng(a.action)
        elif a.cmd == 'run': run(a)
        elif a.cmd == 'show': show(a)
        elif a.cmd == 'prune':
            rem = prune_jobs(a.days, dry_run=a.dry_run)
            print(f'{"would remove" if a.dry_run else "removed"} {len(rem)} file(s) older than {a.days} day(s)')
        elif a.cmd == 'approve': approve(a)
        elif a.cmd == 'build': build(a)
    except ResearchError as e:
        print(f'cachy-research: {e}', file=sys.stderr); return 1
    except KeyboardInterrupt as e:
        print(f'cachy-research: stopped ({e or "Ctrl-C"}); the scout VM was stopped and removed', file=sys.stderr); return 130
    return 0


if __name__ == '__main__':
    sys.exit(main())
