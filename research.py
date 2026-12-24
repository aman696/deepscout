"""cachy-research: scout -> gate -> (the user approves).

  cachy-research searxng start|stop|status        the SearXNG VM (install once: searxng/install.sh)
  cachy-research run NAME "question" [--net tor|internet] [--profile plain|short|deep] [--driver script|agent] [--extras on|off] [--engines a,b] [--keep]
  cachy-research run NAME --footprint TOKEN --net tor     is ONE email, username or phone number mentioned on onion pages? (self-audit, no model)
  cachy-research approve NAME                      after reading jobs/NAME/gate.md

Every scout VM is created for one run and destroyed afterwards (unless --keep). Only the exported files leave it, and
they pass gate.py before anything else sees them. Qwen must already be running (kestrel engine); this tool never starts
or stops it.
"""
import argparse, hashlib, importlib.util, json, os, re, shlex, shutil, signal, socket, subprocess as sp, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = Path(os.environ.get('CACHY_REPO', HERE.parent))      # deepscout sits at search/ inside cachyos-replica (git submodule)
CACHY = [sys.executable, '-I', '-B', str(TOP / 'vm' / 'cachy.py')]
HOME = Path(os.environ.get('CACHY_RESEARCH_HOME') or '/mnt/shared/AI/vm/cachy-research')
JOBS = Path(os.environ.get('CACHY_RESEARCH_JOBS') or '/mnt/shared/AI/vm/cachy-research-jobs')
BASE = os.environ.get('CACHY_RESEARCH_BASE', 'base-20261216-node')
NAME_RE = re.compile(r'[a-z0-9][a-z0-9-]{0,15}')
MODEL_RE = re.compile(r'[A-Za-z0-9._-]{1,80}')


def check_name(name):
    if not NAME_RE.fullmatch(str(name)): raise ResearchError('NAME must match [a-z0-9][a-z0-9-]{0,15}')
    return name
# Everything the scout imports, copied flat into the VM. A module missing here fails only there; tests/search_staging_tests.py catches it.
SCOUT_FILES = ['scout.py', 'webfetch.py', 'engine_search.py', 'pageload.py', 'passages.py', 'model_chat.py', 'scout_steps.py', 'scout_output.py',
               'agent_scout.py', 'agent_actions.py', 'agent_context.py', 'pagetext.py', 'ranking.py', 'stoplist.py',
               'footprint.py', 'footprint_scout.py', 'engines.py', 'minidom.py', 'extras.py', 'blocklist.txt', 'sources.toml']
DEPS = Path(os.environ.get('DEEPSCOUT_DEPS') or '/mnt/shared/AI/vm/deepscout-deps')   # big files on the shared drive
DEPS_LOCK = HERE / 'deps' / 'deps.lock'                                            # their hashes, on the Linux disk
DEPS_MODEL = 'minilm-l6'           # bge-m3 (561 MB) is over the 64 MiB import cap per file; it needs its own disk image
EXPORTS = ['dossier.jsonl', 'searches.jsonl', 'pages.jsonl', 'report.md', 'run.json', 'transcript.jsonl', 'snapshots.jsonl']

_s = importlib.util.spec_from_file_location('gate', HERE / 'gate.py'); G = importlib.util.module_from_spec(_s); _s.loader.exec_module(G)
from footprint import token_kind          # noqa: E402  (gate.py has put this folder on the path)


class ResearchError(Exception): pass


def stage_scout(stage):
    """Copy the scout's own files and the engine plug-ins into its import folder."""
    (stage / 'engines').mkdir(parents=True)
    for f in SCOUT_FILES: shutil.copy2(HERE / f, stage / f)
    for d in sorted((HERE / 'engines').iterdir()):
        if (d / 'engine.toml').exists(): shutil.copytree(d, stage / 'engines' / d.name, ignore=shutil.ignore_patterns('__pycache__'))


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
    if any(p.is_relative_to('/mnt/shared') for p in (HOME, JOBS)) and not Path('/mnt/shared/AI/vm').is_dir(): raise ResearchError('/mnt/shared is not mounted (no fallback to the Linux disk)')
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
    gp = TOP / 'vm' / 'relay' / 'engine_gate.py'
    if not gp.is_file():
        alt = Path.home() / 'cachyos-replica' / 'vm' / 'relay' / 'engine_gate.py'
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
    if st is None: raise ResearchError('no searxng session: install it first (searxng/install.sh)')
    if action == 'status': print(f'searxng: {st}'); return st
    if action == 'start' and st != 'running': cachy('start', 'searxng', timeout=300)
    if action == 'stop' and st == 'running': cachy('stop', 'searxng', timeout=300)
    print(f'searxng: {state("searxng")}')


# ---------------------------------------------------------------- run
def _need_model():
    if not qwen_up(): raise ResearchError('Qwen is not running on 127.0.0.1:8095: start it with `kestrel engine` first')
    ok_eng, why_eng = verify_engine(8095)
    if not ok_eng:
        raise ResearchError(f'model on 127.0.0.1:8095 failed relay engine gate ({why_eng}); '
                            f'restart it with `kestrel stop` and `kestrel engine`')


def check_footprint(a):
    """The token of a footprint run, or None for a normal run. Runs before anything is started; the scout checks the token again."""
    token = getattr(a, 'footprint', None)
    if token is None: return None
    if not token_kind(token):            # the token is not repeated in the message: it may be a whole name or a password
        raise ResearchError('--footprint takes exactly one email address (without +), one username ([A-Za-z0-9._-], 3 to 40) or one phone number (+ and 7 to 15 digits)')
    if a.question is not None: raise ResearchError('--footprint takes no question: only the token is searched for')
    if a.net != 'tor': raise ResearchError('--footprint needs --net tor')
    if a.driver != 'script': raise ResearchError('--footprint works without a model: no agent or hybrid driver')
    return token


def run(a):
    check_name(a.name); footprint = check_footprint(a)
    if getattr(a, 'model', None) and not MODEL_RE.fullmatch(a.model): raise ResearchError('--model must match [A-Za-z0-9._-]{1,80}')
    if a.net not in ('tor', 'internet'): raise ResearchError('--net must be tor or internet')
    if not footprint: _need_model()
    job = JOBS / a.name
    if job.exists(): raise ResearchError(f'{job} exists: pick another NAME')
    if not footprint and state('searxng') != 'running': searxng('start')
    stage = job / 'stage' / 'scout'
    stage_scout(stage)
    reranker = getattr(a, 'reranker', 'bge-m3')
    want_extras = getattr(a, 'extras', 'on') == 'on' and not footprint
    use_bge = want_extras and reranker == 'bge-m3'
    extras = stage_extras(stage, include_model=not use_bge) if want_extras else 'off (footprint)' if footprint else 'off (--extras off)'
    print(f'cachy-research: extras {extras}; reranker {reranker}', file=sys.stderr)
    spec = dict(question=a.question, profile=a.profile, driver=a.driver, network='tor' if a.net == 'tor' else 'warp',
                health_check=not getattr(a, 'no_health_check', False),
                append_only=(a.driver in ('agent', 'hybrid')), inline_support=(a.driver in ('agent', 'hybrid')),
                log_exit_ip=True,
                export_snapshots=not getattr(a, 'no_export_snapshots', False))
    if footprint: spec = dict(footprint=footprint, network='tor', log_exit_ip=True, export_snapshots=spec['export_snapshots'])
    if a.engines: spec['engines'] = a.engines.split(',')
    (stage / 'job.json').write_text(json.dumps(spec, indent=1))
    sess = f'scout-{a.name}'
    manifest = job / 'scout.toml'
    disks = '["bge-m3-int8"]' if use_bge else '[]'
    env_block = '\n[env]\nDEEPSCOUT_MODEL_DIR = "/opt/bge-m3-int8/bge-m3"\n' if use_bge else ''
    model, services = ('false', '[]') if footprint else ('true', '["searxng"]')       # a footprint VM reaches neither Qwen nor SearXNG
    manifest.write_text(f'name = "{sess}"\nbase = "{BASE}"\ndisks = {disks}\nmodel = {model}\ntool_profile = "scout"\ncpus = 2\nmemory = "2048M"\n'
                        f'storage = "1G"\nnetwork = "{a.net}"\nservices = {services}\n{env_block}')
    t0 = time.monotonic(); log = []
    def step(*x, **k):
        print(f'cachy-research [{round(time.monotonic() - t0, 1)}s]: {" ".join(x[:2])}', file=sys.stderr, flush=True)
        r = cachy(*x, **k); log.append(' '.join(x[:2])); return r
    try:
        step('create', str(manifest))
        step('import', sess, str(stage), '--to', '/workspace/import')
        step('start', sess, timeout=300)
        minutes = 15 if footprint else {'plain': 15, 'short': 25, 'deep': 45}[a.profile]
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
    res = G.gate(job / 'export' / 'out', job / 'clean', require_snapshots=not getattr(a, 'no_export_snapshots', False),
                 minicheck=getattr(a, 'minicheck', False), footprint=footprint)
    if G.health_line(res['engine_health']): print(f'cachy-research: {G.health_line(res["engine_health"])}', file=sys.stderr)
    if res['minicheck']: print(f'cachy-research: {G.verifier_line(res["minicheck"])}', file=sys.stderr)
    res['wall_s'] = round(time.monotonic() - t0, 1)
    (job / 'gate.json').write_text(json.dumps(res, indent=1))
    print(f'{a.name}: gate {"OK" if res["ok"] else "PROBLEMS"}; {res["notes"]} note(s) kept from {len(res["sites"])} site(s); '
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
    print(f'approved {a.name}: {len(now)} file(s)')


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
    argv = sys.argv[1:] if argv is None else argv
    # The question is left out only with --footprint. Always optional, argparse would lose it in `run NAME --net tor "question"`.
    no_question = '?' if any(x.split('=')[0] == '--footprint' for x in argv) else None
    p = argparse.ArgumentParser(prog='cachy-research', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    x = sub.add_parser('searxng'); x.add_argument('action', choices=['start', 'stop', 'status'])
    x = sub.add_parser('run'); x.add_argument('name'); x.add_argument('question', nargs=no_question); x.add_argument('--net', default='tor')
    x.add_argument('--profile', default='short', choices=['plain', 'short', 'deep']); x.add_argument('--engines'); x.add_argument('--keep', action='store_true')
    x.add_argument('--driver', default='script', choices=['script', 'agent', 'hybrid'], help='script: program plans; agent: Qwen plans; hybrid: script breadth -> agent depth')
    x.add_argument('--footprint', metavar='TOKEN', help='instead of a question: one email, username or phone number, searched alone on onion engines (own exposure)')
    x.add_argument('--extras', default='on', choices=['on', 'off'], help='page cleaner + reranker (hash-checked, from DEEPSCOUT_DEPS)')
    x.add_argument('--reranker', default='bge-m3', choices=['bge-m3', 'minilm-l6'], help='reranker model (bge-m3 via ro disk image, or minilm-l6 imported)')
    x.add_argument('--no-health-check', action='store_true', help='skip probing engines with a benign query at run start')
    x.add_argument('--no-export-snapshots', action='store_true', help='skip exporting capped snapshots.jsonl (disables host quote re-verification)')
    x.add_argument('--minicheck', action='store_true', help='run host-side independent MiniCheck-FT5 verifier (flags low-support notes)')
    x.add_argument('--model', default=None, help='override model name sent to relay (e.g. mirothinker-v1.5-30b)')
    x = sub.add_parser('show'); x.add_argument('name')
    x = sub.add_parser('prune'); x.add_argument('--days', type=int, default=30); x.add_argument('--dry-run', action='store_true')
    x = sub.add_parser('approve'); x.add_argument('name'); x.add_argument('--force', action='store_true', help='allow approving even when gate.json ok=false')
    a = p.parse_args(argv)
    try:
        if a.cmd == 'searxng': searxng(a.action)
        elif a.cmd == 'run': run(a)
        elif a.cmd == 'show': show(a)
        elif a.cmd == 'prune':
            rem = prune_jobs(a.days, dry_run=a.dry_run)
            print(f'{"would remove" if a.dry_run else "removed"} {len(rem)} file(s) older than {a.days} day(s)')
        elif a.cmd == 'approve': approve(a)
    except ResearchError as e:
        print(f'cachy-research: {e}', file=sys.stderr); return 1
    except KeyboardInterrupt as e:
        print(f'cachy-research: stopped ({e or "Ctrl-C"}); the scout VM was stopped and removed', file=sys.stderr); return 130
    return 0


if __name__ == '__main__':
    sys.exit(main())
