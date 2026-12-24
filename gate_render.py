"""gate.md for Aman, and making web text inert in Markdown viewers and terminals. Security-critical: safe(), safe_report(), code()."""
import re
from urllib.parse import urlsplit

from gate_review import STALE_YEARS

# Strip LRM/RLM (U+200E/U+200F) at render time only: they occur normally in Arabic/Hebrew/Persian web text.
RENDER_CTRL = re.compile(r'[\x00-\x08\x0b-\x0d\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]')


def health_line(h):
    """'engines: ahmia 2 ok, 1 timeout; searxng 4 ok' from clean_health() output; '' when there is nothing to say."""
    parts = [f'{n} ' + ', '.join(f'{v} {k}' for k, v in c.items() if v) for n, c in h.items() if any(c.values())]
    return 'engines: ' + '; '.join(parts) if parts else ''


def verifier_line(mc, esc=str):
    """One line on what the independent verifier did, from verify_notes() output; a failure never reads like a result."""
    name = 'Independent verifier (MiniCheck-FT5)'
    if mc['status'] == 'ok': return f'{name}: {len(mc["flagged"])} flagged below {mc["threshold"]}'
    return f'{name}: {mc["status"]} ({esc(mc["reason"])}); it checked no notes'


def _defang_urls(t):
    t = re.sub(r'(?<![A-Za-z0-9])(https?)://', r'\1\\://', t, flags=re.I)
    return re.sub(r'(?<![A-Za-z0-9])www\.', r'www\\.', t, flags=re.I)


def safe(t):
    """Text from the web or untrusted VM, made inert for Markdown viewers and terminals: strips C0/C1/bidi controls,
    escapes images/HTML/link syntax, and breaks bare http(s):// and www. autolinks (clicking goes out from your real IP)."""
    t = RENDER_CTRL.sub('', str(t)).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    t = re.sub(r'([!\[\]()`*_|])', r'\\\1', t)
    return _defang_urls(t)


def safe_report(text):
    """Qwen's Markdown report keeps headings, lists and bold; control chars, images, HTML, links and bare URLs are made inert."""
    t = RENDER_CTRL.sub('', str(text)).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    t = re.sub(r'\\*!\[', r'!\\[', t)                  # handle escaped backslashes before ![
    t = re.sub(r'\\*\]\(', r'\\](', t)                 # handle [click\](https://evil) bypass
    t = re.sub(r'^(\s*(?:(?:&gt;|[-*+])\s+)*)\[([^\]]+)\]:\s*\S+', r'\1\\[\2]: ', t, flags=re.M)
    return _defang_urls(t)


def code(t): return '`' + RENDER_CTRL.sub('', str(t)).replace('`', "'") + '`'


def render(res, notes, report):
    r = res['run']; L = [f'# Gate report — {"OK" if res["ok"] else "PROBLEMS"}', '',
                         '> Web text below is shown as plain text. URLs are not links on purpose: opening one in a normal browser '
                         'goes out from your real IP; open .onion addresses only in Tor Browser.', '']
    L.append(f'- Run: {safe(r.get("status"))}, profile {safe(r.get("profile"))}, network {safe(r.get("network"))}{", exit IP " + code(r["exit_ip"]) if r.get("exit_ip") else ""}, {safe(r.get("rounds"))} round(s), '
             f'queries {safe(r.get("used_queries"))}, {safe(r.get("pages"))} pages, {safe(r.get("mbytes"))} MB, {safe(r.get("seconds"))} s, '
             f'{safe(r.get("model_calls"))} Qwen calls, tokens {safe(r.get("tokens"))}')
    L.append(f'- Notes kept: {res["notes"]} (kinds {safe(res["kinds"])}, labels {safe(res["labels"])}); refused by the gate: {res["refused_notes"]}; '
             f'quotes the scout rejected as not verbatim: {safe(r.get("rejected_quotes"))}; '
             f'notes dropped because the quote did not support the claim: {safe(r.get("unsupported_notes"))}')
    if isinstance(r.get('timing'), dict):
        tm = r['timing']
        L.append(f'- Time: Qwen {safe(tm.get("model_s"))} s, waiting for the network {safe(tm.get("net_wait_s"))} s, other {safe(tm.get("other_s"))} s; extras {safe(r.get("extras"))}; pages cleaned {safe(r.get("pages_cleaned"))}')
    if res.get('stale_pages'): L.append(f'- Stale pages (>{STALE_YEARS}y old): {len(res["stale_pages"])}')
    if res.get('minicheck'): L.append('- ' + verifier_line(res['minicheck'], safe))
    if res['notes']: L.append(f'- Facts confirmed by 2+ sites: {res["multi_source_notes"]} of {res["notes"]} notes (the rest are single-source)')
    if res.get('contradictions'): L.append(f'- Possible contradictions: {len(res["contradictions"])} pair(s) (see below)')
    if res['report_check']: L.append(f'- Report check: {len(res["report_check"])} sentence(s) to look at (see below)')
    if r.get('engine_errors') or r.get('blocked_hosts'): L.append(f'- Engine errors: {safe(r.get("engine_errors"))}; blocked sites: {safe(r.get("blocked_hosts"))}')
    if health_line(res['engine_health']): L.append('- ' + health_line(res['engine_health']))
    if res['unexpected']: L.append(f'- Unexpected files (refused): {safe(res["unexpected"])}')
    L += ['', '## Sources', ''] + [f'- {code(h)} [{safe(res["source_tags"].get(h, "unknown"))}]: {c} note(s)' for h, c in res['sites'].items()]
    if res['refused']: L += ['', '## Refused', ''] + [f'- {safe(x["file"])}{":" + str(x["line"]) if "line" in x else ""}: {safe(x["why"])}' for x in res['refused'][:100]]
    cb = res['confirmed_by']
    stale = res.get('stale_pages') or {}
    mc_flagged = set((res.get('minicheck') or {}).get('flagged') or [])
    mc_scores = (res.get('minicheck') or {}).get('scores') or {}
    def conf(n):
        nid = f'n{n["id"]}'
        return f' ✓ also {len(cb[nid])} other site(s)' if cb.get(nid) else ' (single source)'
    def old(n): return f' [old: {safe(stale[n["url"]])}]' if n['url'] in stale else ''
    def mcf(n):
        nid = f'n{n["id"]}'
        return f' [verifier-flag: {mc_scores.get(nid, 0):.2f}]' if nid in mc_flagged else ''
    def tr(n): return f'\n  *(EN translation: {safe(n["translation"])})*' if n.get('translation') else ''
    L += ['', '## Notes', ''] + [f'- **n{n["id"]}** ({safe(n["kind"])}{", " + safe(n["label"]) if n["label"] else ""}; {safe(res["source_tags"].get(urlsplit(n["url"]).hostname, "unknown"))}{conf(n)}{old(n)}{mcf(n)}) {safe(n["claim"])}\n  > {safe(n["quote"][:400])}{tr(n)}\n  — {code(n["url"])}' for n in notes]
    if res.get('contradictions'):
        L += ['', '## Possible contradictions (check both sides)', ''] + [
            f'- {", ".join(safe(x) for x in c["notes"])} ({", ".join(code(s) for s in c["sites"])}): {safe(c["claims"][0])} **vs** {safe(c["claims"][1])}'
            for c in res['contradictions'][:20]]
    if res['report_check']:
        L += ['', '## Report check (sentences to look at)', ''] + [f'- {safe(x["why"])}{": " + ", ".join(safe(t) for t in x.get("terms", [])) if x.get("terms") else ""} — {safe(x["sentence"])}' for x in res['report_check'][:50]]
    L += ['', '## Scout report (citations checked)', '', safe_report(report)]
    return '\n'.join(L) + '\n'
