"""Search engine plug-ins.

Each engine is a folder search/engines/<name>/ with:
  engine.toml   name, description, kind ("web" | "onion"), network ("service" | "warp" | "tor"), search_url with {q},
                optional home_url, max_results, skip_labels, mark_labels, enabled, filtered (does the engine itself filter abuse content),
                session_cookies (keep this engine's own cookies for one run, e.g. session-bound result links),
                max_age_days (drop results the engine last saw alive longer ago than this; 0 = no limit)
  parse.py      def parse(page_text, cfg) -> list of {title, url, snippet[, label]}
                optional def prepare(fetch, cfg) -> dict of extra query parameters (e.g. Ahmia's one-time form token)

Adding a new engine = adding a folder; nothing else changes. The scout calls Engine.search(fetch, query); results are
validated here (http/https URLs only, length caps, known labels) whatever the plug-in returns.
"""
import http.client, importlib.util, json, time, re, tomllib
from pathlib import Path
from urllib.parse import quote_plus, urlencode, urlsplit

import minidom

NOW = None       # tests pin the clock here (epoch seconds)
KEYS = {'name', 'description', 'kind', 'network', 'search_url', 'home_url', 'max_results', 'skip_labels', 'mark_labels',
        'enabled', 'filtered', 'session_cookies', 'max_age_days', 'supports_params', 'static'}
ALLOWED_PARAMS = {'categories', 'language', 'pageno', 'time_range'}
TIME_RANGES = {'day', 'week', 'month', 'year'}
KINDS = {'web', 'onion'}
NETWORKS = {'service', 'warp', 'tor'}
LABELS = {'', 'verified', 'warning', 'unverified', 'risky'}
NAME_RE = re.compile(r'[a-z][a-z0-9_-]{0,23}')
HEALTH = ('ok', 'timeout', 'http_err', 'parse_err')      # per-engine counters in run.json; gate.py accepts only these


class EngineError(Exception): pass


class PageError(EngineError): pass                       # the engine answered, but not with a results page


def outcome(err):
    """HEALTH counter for one Engine.search call: err is the exception it raised, or None."""
    if err is None: return 'ok'
    if isinstance(err, TimeoutError) or isinstance(getattr(err, 'reason', None), TimeoutError): return 'timeout'
    if isinstance(err, (http.client.HTTPException, OSError)): return 'http_err'      # URLError and HTTPError are OSErrors
    return 'parse_err'


class Engine:
    def __init__(self, folder):
        folder = Path(folder)
        try: cfg = tomllib.loads((folder / 'engine.toml').read_text())
        except (OSError, tomllib.TOMLDecodeError) as e: raise EngineError(f'{folder.name}: engine.toml: {e}')
        extra = set(cfg) - KEYS
        if extra: raise EngineError(f'{folder.name}: unknown key(s) {sorted(extra)}')
        if not NAME_RE.fullmatch(str(cfg.get('name', ''))) or cfg['name'] != folder.name: raise EngineError(f'{folder.name}: name must match the folder')
        if cfg.get('kind') not in KINDS: raise EngineError(f'{folder.name}: kind must be web or onion')
        if cfg.get('network') not in NETWORKS: raise EngineError(f'{folder.name}: network must be service, warp or tor')
        cfg.setdefault('max_results', 10); cfg.setdefault('skip_labels', []); cfg.setdefault('mark_labels', []); cfg.setdefault('enabled', True); cfg.setdefault('filtered', False); cfg.setdefault('session_cookies', False); cfg.setdefault('max_age_days', 0); cfg.setdefault('supports_params', []); cfg.setdefault('static', False)
        if not isinstance(cfg['static'], bool): raise EngineError(f'{folder.name}: static must be true or false')
        u = str(cfg.get('search_url', ''))
        if (not cfg['static'] and '{q}' not in u) or urlsplit(u.replace('{q}', 'x')).scheme not in ('http', 'https'):
            raise EngineError(f'{folder.name}: search_url needs http(s) and {{q}}')
        if not isinstance(cfg['supports_params'], list) or not set(cfg['supports_params']) <= ALLOWED_PARAMS:
            raise EngineError(f'{folder.name}: supports_params must be a subset of {sorted(ALLOWED_PARAMS)}')
        if not isinstance(cfg['max_age_days'], int) or not 0 <= cfg['max_age_days'] <= 3650: raise EngineError(f'{folder.name}: max_age_days 0..3650 (0 = no limit)')
        if not isinstance(cfg['session_cookies'], bool): raise EngineError(f'{folder.name}: session_cookies must be true or false')
        if not isinstance(cfg['filtered'], bool): raise EngineError(f'{folder.name}: filtered must be true or false')
        for k in ('skip_labels', 'mark_labels'):
            if not set(cfg[k]) <= LABELS: raise EngineError(f'{folder.name}: {k} must use labels {sorted(LABELS - {""})}')
        if not isinstance(cfg['max_results'], int) or not 1 <= cfg['max_results'] <= 50: raise EngineError(f'{folder.name}: max_results 1..50')
        spec = importlib.util.spec_from_file_location(f'engine_{cfg["name"]}', folder / 'parse.py')
        mod = importlib.util.module_from_spec(spec)
        try: spec.loader.exec_module(mod)
        except Exception as e: raise EngineError(f'{folder.name}: parse.py: {e.__class__.__name__}: {e}')
        if not callable(getattr(mod, 'parse', None)): raise EngineError(f'{folder.name}: parse.py has no parse()')
        self.name, self.cfg, self.mod, self.kind = cfg['name'], cfg, mod, cfg['kind']
        self._static_cache = None

    def usable(self, network):
        """network = the scout's mode: 'warp' or 'tor'. Services are reachable in both; tor engines only in tor mode."""
        n = self.cfg['network']
        return self.cfg['enabled'] and (n == 'service' or n == network or (n == 'warp' and network == 'tor'))

    def _clean_params(self, params):
        if not params: return {}
        sup = set(self.cfg.get('supports_params') or ())
        out = {}
        for k, v in params.items():
            if k not in sup or v in (None, ''): continue
            if k == 'pageno':
                if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 10: out[k] = str(v)
            elif k == 'time_range':
                if str(v) in TIME_RANGES: out[k] = str(v)
            elif k == 'categories':
                cats = re.sub(r'[^a-z0-9_ ,-]', '', str(v).lower()).strip()[:64]
                if cats: out[k] = cats
            elif k == 'language':
                lang = re.sub(r'[^a-zA-Z0-9_-]', '', str(v)).strip()[:16]
                if lang: out[k] = lang
        return out

    def _check_page(self, page):
        """No results: an honest "nothing found", or not a results page at all (not JSON from a JSON engine, no HTML tags)?"""
        if getattr(self.mod, 'json', None) is json:      # the plug-in reads JSON
            try: json.loads(page)
            except ValueError: raise PageError('answer is not JSON') from None
        elif not any(isinstance(c, minidom.Node) for c in minidom.parse(page).children): raise PageError('answer is not HTML')

    def search(self, fetch, query, params=None):
        extra = {}
        if callable(getattr(self.mod, 'prepare', None)): extra = dict(self.mod.prepare(fetch, self.cfg) or {})
        extra.update(self._clean_params(params))
        if self.cfg.get('static'):
            url = self.cfg['search_url']
            if self._static_cache is None: self._static_cache = fetch(url)
            page = self._static_cache
            try: raw = self.mod.parse(page, self.cfg, query) or []
            except TypeError: raw = self.mod.parse(page, self.cfg) or []
        else:
            url = self.cfg['search_url'].replace('{q}', quote_plus(query))
            if extra: url += ('&' if '?' in url else '?') + urlencode(extra)
            page = fetch(url)
            raw = self.mod.parse(page, self.cfg) or []
        if not raw: self._check_page(page)
        out, seen = [], set()
        for r in raw:
            if not isinstance(r, dict): continue
            u = str(r.get('url', '')).strip()
            sp = urlsplit(u)
            if sp.scheme not in ('http', 'https') or not sp.hostname or len(u) > 2000 or u in seen: continue
            age = r.get('seen')                         # optional: when the engine last saw the site alive (epoch seconds)
            if self.cfg['max_age_days'] and isinstance(age, (int, float)) and (NOW or time.time()) - age > self.cfg['max_age_days'] * 86400: continue
            label = str(r.get('label', '') or '')
            if label not in LABELS: label = 'unverified'
            if label in self.cfg['skip_labels']: continue
            seen.add(u)
            out.append({'engine': self.name, 'kind': self.kind, 'url': u, 'title': ' '.join(str(r.get('title', '')).split())[:300],
                        'snippet': ' '.join(str(r.get('snippet', '')).split())[:1000], 'label': label,
                        'marked': label in self.cfg['mark_labels']})
            if len(out) >= self.cfg['max_results']: break
        return out


def load(folder):
    engines, errors = {}, {}
    for d in sorted(Path(folder).iterdir()):
        if d.is_dir() and (d / 'engine.toml').exists():
            try: e = Engine(d); engines[e.name] = e
            except EngineError as x: errors[d.name] = str(x)
    return engines, errors
