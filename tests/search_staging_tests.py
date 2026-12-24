"""The scout as it arrives in the VM: exactly the files research.py stages, in an empty folder, in a fresh Python.
A module missing from SCOUT_FILES works on the host and fails only inside a VM; this finds it here."""
import json, os, subprocess, sys

from search_base import SRC, check, tmp
import research as R

# Runs in the fresh Python: import both scouts with only the staged folder added, and list every module that came from elsewhere.
PROBE = '''
import json, sys
stage = sys.argv[1]; std = list(sys.path); sys.path.insert(0, stage)
import scout, agent_scout, footprint_scout, stoplist
inside = lambda f, d: f == d or f.startswith(d.rstrip('/') + '/')
own = sorted(n for n, m in sys.modules.items() if inside(getattr(m, '__file__', None) or '', stage))
stray = sorted(n for n, m in sys.modules.items() if getattr(m, '__file__', None) and not any(inside(m.__file__, d) for d in [stage] + std))
engines, errors = scout.E.load(scout.HERE / 'engines')
print(json.dumps(dict(own=own, stray=stray, engines=len(engines), errors=errors, here=str(scout.HERE),
                      sources=sorted(stoplist.SOURCES), blocklist=(stoplist.HERE / 'blocklist.txt').is_file())))
'''


def run():
    # ------------------------------------------------------------------ staging
    stage = (tmp / 'staged' / 'scout').resolve(); R.stage_scout(stage)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'SCOUT_'))}
    p = subprocess.run([sys.executable, '-I', '-B', '-c', PROBE, str(stage)], capture_output=True, text=True, cwd=stage.parent, env=env, timeout=60)
    got = json.loads(p.stdout) if p.returncode == 0 else {}
    modules = {f[:-3] for f in R.SCOUT_FILES if f.endswith('.py')}
    check('staging: SCOUT_FILES alone are enough to import scout and agent_scout, and every staged module is used',
          got and got['here'] == str(stage) and modules <= set(got['own']) and not got['stray'] and str(SRC) not in p.stdout, (got, p.stderr[-600:]))
    check('staging: every engine plug-in loads from the staged folder', got and got['engines'] == 10 and not got['errors'], got)
    check('staging: blocklist.txt and sources.toml arrive too (without them the stop-list would silently be weaker)',
          got and got['blocklist'] and 'onion_reporting' in got['sources'], got)

    # The real entry point with a budget of nothing: no search, no page, no model call (and the relay address is a dead port).
    done = {}
    for driver in ('script', 'agent', 'hybrid'):
        job = tmp / 'staged' / f'{driver}.json'; out = tmp / 'staged' / f'out-{driver}'
        job.write_text(json.dumps(dict(question='q', network='tor', driver=driver, budget=dict(queries={'web': 0, 'onion': 0}, pages=0, steps=0))))
        r = subprocess.run([sys.executable, '-I', '-B', str(stage / 'scout.py'), str(job), str(out)], capture_output=True, text=True, cwd=stage.parent,
                           env=dict(env, SCOUT_RELAY='http://127.0.0.1:1/'), timeout=60)
        rj = json.loads((out / 'run.json').read_text()) if r.returncode == 0 else {}
        done[driver] = (r.returncode, r.stdout.strip(), rj.get('model_calls'), len(rj.get('engines', [])), r.stderr[-300:])
    check('staging: scout.py JOB OUT runs from the staged folder with all three drivers',
          all(d[0] == 0 and d[1].startswith('SCOUT ') and d[2] == 0 and d[3] > 0 for d in done.values()), done)

    # The same for a footprint run: no model, the engines cannot be reached, still a clean end; a bad token never becomes a normal run.
    res = {}
    for name, token in (('good', 'anna@example.com'), ('bad', 'anna example'), ('empty', '')):
        job = tmp / 'staged' / f'fp-{name}.json'; out = tmp / 'staged' / f'out-fp-{name}'
        job.write_text(json.dumps(dict(footprint=token, network='tor', budget=dict(queries={'web': 0, 'onion': 0}, pages=0))))
        res[name] = subprocess.run([sys.executable, '-I', '-B', str(stage / 'scout.py'), str(job), str(out)], capture_output=True, text=True, cwd=stage.parent, env=env, timeout=60)
    rj = json.loads((tmp / 'staged' / 'out-fp-good' / 'run.json').read_text()) if res['good'].returncode == 0 else {}
    check('staging: a footprint job runs from the staged folder', res['good'].stdout.strip() == 'SCOUT complete' and rj.get('model_calls') == 0 and rj.get('profile') == 'footprint', res['good'].stderr[-300:])
    check('staging: a footprint job with a bad or empty token stops', all(res[k].returncode != 0 and 'ValueError' in res[k].stderr for k in ('bad', 'empty')))
