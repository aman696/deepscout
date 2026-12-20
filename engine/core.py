"""Harness-neutral research engine wrapping deepscout's Scout / AgentScout core."""
import json, sys
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_scout as A      # noqa: E402
import gate as G             # noqa: E402
import scout as S            # noqa: E402

SCHEMA_PATH = HERE / 'tools.json'


def load_tool_schemas():
    return json.loads(SCHEMA_PATH.read_text())['tools']


def tool_definitions_openai():
    """Return OpenAI/Strata-compatible function tool definitions matching cachyos-replica's 'scout' relay profile."""
    return [{'type': 'function', 'function': {'name': t['name'], 'description': t['description'], 'parameters': t['parameters']}}
            for t in load_tool_schemas()]


def make_json_action_prompt():
    """Reference adapter: plain-chat system instructions matching the JSON Schema tool contract."""
    lines = ['Reply with ONE JSON object: {"thought": "...", "action": "<tool>", "args": {...}}', 'Available tools:']
    for t in load_tool_schemas():
        req = ', '.join(t['parameters'].get('required', []))
        lines.append(f'- {t["name"]} ({req}): {t["description"]}')
    return '\n'.join(lines)


def parse_json_action(text):
    obj = S.first_json(text)
    if not isinstance(obj, dict) or not isinstance(obj.get('action'), str):
        return None
    args = obj.get('args')
    if not isinstance(args, dict):
        args = {k: v for k, v in obj.items() if k not in ('action', 'args')}
    if 'thought' in obj and 'thought' not in args and 'thought' in obj:
        args['thought'] = str(obj['thought'])
    return obj['action'].strip().lower(), args


class ResearchEngine:
    """Stateful, harness-neutral interface: search · open · read · find · note · check · report_check · verify · track · status."""

    def __init__(self, job, out_dir, chat=None, fetcher=None, engines=None, extras=None, clock=None):
        job = dict(job)
        job.setdefault('inline_support', True)
        job.setdefault('append_only', True)
        kw = dict(chat=chat, fetcher=fetcher, engines=engines, extras=extras)
        if clock is not None:
            kw['clock'] = clock
        self._s = A.AgentScout(job, out_dir, **kw)

    @property
    def notes(self):
        return self._s.notes

    @property
    def pages(self):
        return self._s.pages

    def search(self, kind, q, categories=None, language=None, time_range=None, pageno=None):
        s = self._s
        kinds = [k for k in ('web', 'onion') if any(e.kind == k for e in s.engines.values())]
        if kind not in kinds:
            return {'ok': False, 'error': f'kind must be one of {kinds}'}
        q = ' '.join(str(q).split())[:200]
        if not q:
            return {'ok': False, 'error': 'empty query'}
        if s.used[kind] >= s.budget['queries'][kind]:
            return {'ok': False, 'error': f'no {kind} queries left'}
        params = {k: v for k, v in dict(categories=categories, language=language, time_range=time_range, pageno=pageno).items() if v not in (None, '')}
        s.used[kind] += 1
        res = s.order(s.job['question'] + ' ' + q, S.dedupe([c for c in s.search(kind, q, params=params or None) if c['url'] not in s.pages]))
        out = []
        for c in res[:15]:
            rid = f'R{len(s.results) + 1}'
            s.results[rid] = c
            out.append({
                'id': rid, 'kind': c['kind'], 'engine': c['engine'], 'title': c['title'][:150],
                'url': c['url'][:300], 'snippet': c['snippet'][:240], 'label': c.get('label', ''),
                'tier': S.source_tier(c['url'], c.get('label', '')), 'consensus': c.get('consensus', 1),
            })
        return {'ok': True, 'kind': kind, 'query': q, 'results': out}

    def open(self, ident):
        s = self._s
        ident = str(ident).strip().upper()
        cand = s.results.get(ident) or s.links.get(ident)
        if not cand:
            return {'ok': False, 'error': f'{ident[:20]} is not a shown R#/L# id'}
        if cand['url'] in s.pages:
            return {'ok': True, 'already_opened': True, 'page_id': s._pid(cand['url'])}
        if len(s.pages) >= s.budget['pages']:
            return {'ok': False, 'error': 'page budget reached'}
        if urlsplit(cand['url']).hostname in s.blocked_hosts:
            return {'ok': False, 'error': 'site blocked'}
        got = s.load(cand)
        if not got:
            why = next((e['why'] for e in reversed(s.events) if e['kind'] == 'fetch_failed'), 'failed')
            return {'ok': False, 'error': str(why)[:200]}
        page, text, doc = got
        pid = f'P{len(s.opened) + 1}'
        s.opened[pid] = dict(page=page, text=text, part=1)
        raw_links = s._links(page, doc)
        links = []
        for line in raw_links:
            lid = line.split()[0]
            c = s.links[lid]
            links.append({'id': lid, 'title': c['title'], 'url': c['url'], 'kind': c['kind']})
        parts = max(1, -(-len(text) // A.CHUNK))
        return {
            'ok': True, 'page_id': pid, 'title': page['title'], 'url': page['url'],
            'published': page.get('published', ''), 'lang': page.get('lang', ''),
            'tier': page.get('tier', ''), 'parts': parts, 'text': text[:A.CHUNK], 'links': links,
        }

    def read(self, page, part=None):
        s = self._s
        pid = str(page).strip().upper()
        o = s.opened.get(pid)
        if not o:
            return {'ok': False, 'error': f'{pid[:20]} is not an opened page'}
        parts = max(1, -(-len(o['text']) // A.CHUNK))
        if part is None:
            part = o['part'] + 1
        else:
            try:
                part = int(part)
            except (TypeError, ValueError):
                return {'ok': False, 'error': 'part must be an integer'}
        if part < 1 or part > parts:
            return {'ok': False, 'error': f'part must be between 1 and {parts}'}
        o['part'] = part
        start = (part - 1) * A.CHUNK
        return {'ok': True, 'page_id': pid, 'part': part, 'parts': parts, 'text': o['text'][start:start + A.CHUNK]}

    def find(self, q, page=None):
        s = self._s
        q = ' '.join(str(q).split())[:200]
        if not q:
            return {'ok': False, 'error': 'empty query'}
        url = None
        if page:
            o = s.opened.get(str(page).strip().upper())
            if not o:
                return {'ok': False, 'error': f'{str(page)[:20]} is not an opened page'}
            url = o['page']['url']
        hits = s.top_passages(q, url=url, limit=6, max_chars=A.CHUNK)
        return {'ok': True, 'query': q, 'passages': hits}

    def note(self, page, notes):
        s = self._s
        pid = str(page).strip().upper()
        if pid not in s.opened:
            return {'ok': False, 'error': f'{pid[:20]} is not an opened page'}
        if not isinstance(notes, list) or not notes:
            return {'ok': False, 'error': 'notes list required'}
        results = []
        for item in notes[:5]:
            if not isinstance(item, dict):
                continue
            msg = s.a_note(pid, item.get('claim', ''), item.get('quote', ''), item.get('translation', ''))
            results.append({'saved': msg.startswith('Saved note'), 'message': msg, 'claim': str(item.get('claim', ''))[:200]})
        return {'ok': True, 'results': results, 'total_notes': len(s.notes)}

    def check(self, claim):
        """Return saved notes supporting or contradicting `claim`, plus independent site count."""
        s = self._s
        ct = G.terms(claim)
        c_neg = bool(G.NEG_RE.search(claim))
        supporting, contradicting = [], []
        for n in s.notes:
            nt = G.terms(n['claim'])
            if not ct or not nt:
                continue
            inter = len(ct & nt)
            if inter >= 2 and inter / min(len(ct), len(nt)) >= 0.4:
                entry = {'id': f'n{n["id"]}', 'claim': n['claim'], 'url': n['url'], 'site': urlsplit(n['url']).hostname}
                if bool(G.NEG_RE.search(n['claim'])) != c_neg:
                    contradicting.append(entry)
                else:
                    supporting.append(entry)
        indep = len({x['site'] for x in supporting if x['site']})
        return {'ok': True, 'supporting': supporting, 'contradicting': contradicting, 'independent_sources': indep}

    def report_check(self, report):
        s = self._s
        return {
            'ok': True,
            'issues': G.report_check(str(report), s.notes, s.job.get('question', '')),
            'contradictions': G.find_contradictions(s.notes),
        }

    def verify(self, mode, text):
        if mode == 'report':
            return self.report_check(text)
        return self.check(text)

    def track(self, items):
        msg = self._s.a_track(items)
        return {'ok': msg.startswith('Sub-questions'), 'message': msg, 'items': self._s.subquestions}

    def status(self):
        s = self._s
        return {
            'ok': True,
            'budget': s.budget,
            'used': s.used,
            'pages': len(s.pages),
            'notes': len(s.notes),
            'subquestions': s.subquestions,
            'blocked_hosts': sorted(s.blocked_hosts),
        }

    def execute(self, tool_name, args=None):
        a = dict(args or {})
        a.pop('thought', None)
        a.pop('evidence', None)
        name = str(tool_name).strip().lower()
        if name == 'search': return self.search(**a)
        if name == 'open':
            if 'id' in a and 'ident' not in a:
                a['ident'] = a.pop('id')
            return self.open(**a)
        if name == 'read': return self.read(**a)
        if name == 'find': return self.find(**a)
        if name == 'note': return self.note(**a)
        if name == 'verify': return self.verify(**a)
        if name == 'check': return self.check(**a)
        if name == 'report_check': return self.report_check(**a)
        if name == 'track': return self.track(**a)
        if name == 'status': return self.status()
        if name == 'finish': return {'ok': True, 'finished': True}
        return {'ok': False, 'error': f'unknown tool: {name[:40]}'}

    def save_state(self, path=None):
        return self._s.save_state(path)

    def close(self):
        self._s.pool.shutdown(wait=False, cancel_futures=True)
        self._s.transcript.close()
