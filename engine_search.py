"""Asking the search engines: parallel search, health counters, merging of results, reranking."""
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest

import engines as E
from ranking import TIER_BOOST, canon_url, rank, topic_tier
from stoplist import blocked
from webfetch import BudgetSpent


class SearchMixin:
    """Scout's engine side: search() for one query, order() for the merged candidates."""
    def order(self, question, cands):
        """Rank candidates with RRF + authority tier (sources.toml) + multi-engine consensus + cross-encoder."""
        kinds = list(dict.fromkeys(c['kind'] for c in cands))
        if len(kinds) > 1:                             # web and onion results each get their own places in the reranker
            lists = [self.order(question, [c for c in cands if c['kind'] == k]) for k in kinds]
            return [c for row in zip_longest(*lists) for c in row if c]
        base = rank(question, cands)
        rr = self.extras.rr if self.extras else None
        if not rr or len(base) < 2: return base
        cap = 24 if (self.extras and 'bge' in str(self.extras.status.get('reranker', '')).lower()) else 60
        top, rest = base[:cap], base[cap:]
        t = self.clock()
        try: sc = rr.score(question, [f"{c['title']}. {c['snippet']}"[:600] for c in top])
        except Exception as x: self.event('rerank_failed', why=f'{x.__class__.__name__}: {str(x)[:200]}'); return base
        self.event('reranked', n=len(top), seconds=round(self.clock() - t, 2))
        # Blend cross-encoder rank with base rank (RRF) + authority tier + consensus + verified/warning label.
        rr_order = sorted(range(len(top)), key=lambda i: -sc[i])
        rr_rank = {i: r for r, i in enumerate(rr_order)}
        adj = []
        for i, c in enumerate(top):
            tier = topic_tier(question, c)
            rrf = (2.0 / (20 + rr_rank[i])) + (0.4 / (20 + i))
            bonus = (0.015 * TIER_BOOST.get(tier, 0.0)
                     + 0.01 * (c.get('consensus', 1) - 1)
                     - (0.03 if c.get('marked') else 0.0))
            adj.append(rrf + bonus)
        return [c for _, c in sorted(zip(adj, top), key=lambda z: -z[0])] + rest

    def _ask_engine(self, e, query, params=None):
        """One request to one engine, counted in engine_health (probes and page 2 too; a spent budget is not the engine's fault)."""
        err = None
        try: return e.search(self.fetch, query, params=params) if params else e.search(self.fetch, query)
        except Exception as x: err = x; raise
        finally:
            if not isinstance(err, BudgetSpent):
                with self.lock: self.engine_health.setdefault(e.name, dict.fromkeys(E.HEALTH, 0))[E.outcome(err)] += 1

    def check_engines(self, probe='securedrop'):
        """Optional pre-run probe: skip engines that error out on a benign query.
        Only probes kinds that the job budget can actually use (avoids unnecessary Tor circuits on plain runs)."""
        usable_kinds = {k for k in ('web', 'onion') if self.budget.get('queries', {}).get(k, 0) > 0}
        active = [e for e in self.engines.values() if e.kind in usable_kinds]
        if not active: return {}
        def one(e):
            t = self.clock()
            try: res = self._ask_engine(e, probe); return e.name, len(res), None, round(self.clock() - t, 1)
            except Exception as x: return e.name, 0, f'{x.__class__.__name__}: {str(x)[:160]}', round(self.clock() - t, 1)
        with ThreadPoolExecutor(max_workers=len(active), thread_name_prefix='health') as pool:
            rows = list(pool.map(one, active))
        status = {}
        for name, n, err, sec in rows:
            status[name] = dict(ok=err is None, n=n, error=err, seconds=sec)
            if err:
                self.dead_engines.add(name); self.event('engine_unhealthy', engine=name, error=err, seconds=sec)
        return status

    def search(self, kind, query, params=None):
        cat = blocked(query)
        if cat: self.event('query_blocked', category=cat); self.blocked_counts[cat] = self.blocked_counts.get(cat, 0) + 1; return []
        engines = [e for e in self.engines.values() if e.kind == kind and e.name not in self.dead_engines]

        def one(e):                                   # runs in a thread: one engine, one query
            t = self.clock()
            try:
                res = self._ask_engine(e, query, params)
                # Auto page-2 fallback when page 1 returned fewer than 4 hits on a pageno-capable engine.
                if (len(res) < 4 and 'pageno' in (e.cfg.get('supports_params') or ())
                        and not (params and params.get('pageno')) and self.job.get('auto_page2', True)):
                    p2 = dict(params or {}, pageno=2)
                    try:
                        more = self._ask_engine(e, query, p2)
                        seen_u = {r['url'] for r in res}
                        res = res + [r for r in more if r['url'] not in seen_u]
                    except BudgetSpent: raise
                    except Exception: pass
                return res, None, t, self.clock()
            except BudgetSpent as x: return [], x, t, self.clock()
            except Exception as x: return [], f'{x.__class__.__name__}: {str(x)[:200]}', t, self.clock()

        t0 = self.clock()
        try:
          if len(engines) > 1:                          # all engines at once; results merged in engine order, not arrival order
            with ThreadPoolExecutor(max_workers=len(engines), thread_name_prefix='engine') as pool: answers = list(pool.map(one, engines))
          else: answers = [one(e) for e in engines]
        finally:
            dt = self.clock() - t0
            with self.lock: self.timing['net_wait_s'] += dt
        if len(engines) > 1: self.event('parallel_search', search=kind, engines=len(engines), seconds=round(self.clock() - t0, 1))
        merged, by_url = [], {}
        for e, (res, err, t, t_end) in zip(engines, answers):
            if isinstance(err, BudgetSpent): raise err
            kept = []
            for r in res:
                cat = blocked(r['title'] + ' ' + r['snippet'] + ' ' + r['url'], r['url'])
                if cat: self.blocked_counts[cat] = self.blocked_counts.get(cat, 0) + 1
                else: kept.append(r)
            res = kept
            self.searches.append(dict(round=self.round, kind=kind, engine=e.name, query=query, n=len(res), error=err,
                                      seconds=round(t_end - t, 1), results=res))
            for r in res:
                key = canon_url(r['url'])
                if key in by_url:
                    prev = by_url[key]
                    if e.name not in prev['engines']:
                        prev['engines'].append(e.name); prev['consensus'] = len(prev['engines'])
                    if not prev.get('snippet') and r.get('snippet'): prev['snippet'] = r['snippet']
                    if prev.get('label') != 'verified' and r.get('label') == 'verified': prev['label'] = 'verified'; prev['marked'] = False
                else:
                    item = dict(r, engines=[e.name], consensus=1)
                    by_url[key] = item; merged.append(item)
        return merged
