"""One search result -> one accepted page: fetch, stop-list, readable text, mirror check, metadata, index."""
import hashlib, time
from urllib.parse import urlsplit

import minidom
from pagetext import clean_text, detect_lang, extract_page_date, hamming, norm, parse_onion_location, simhash64
from ranking import source_tier
from stoplist import blocked
from webfetch import BudgetSpent

MIN_TEXT = 200              # a page with less readable text than this counts as a failed fetch


class LoadMixin:
    """Scout's page side: load() runs the steps above it in order."""
    min_text = MIN_TEXT

    def _fetch_page(self, cand):
        """The page as text, from the site itself or the Wayback Machine: (raw, final URL, archive date); raw is None if both failed."""
        url = cand['url']; self.outcome[url] = 'skipped'
        tries = [url]
        sp = urlsplit(url); onion = (sp.hostname or '').endswith('.onion')
        if sp.scheme == 'https' and onion:
            tries.append('http://' + url[len('https://'):])      # many onion sites serve plain http only (Tor already encrypts)
        if sp.scheme == 'http' and not onion and self.network == 'tor':
            # Fail closed on clear-web plaintext http over Tor: an exit relay can read or alter it. Rely on HTTPS or Wayback CDX.
            tries = ['https://' + url[len('http://'):]]
        raw = None; archive_date = None
        for u in tries:
            try:
                got, final = self._get_waiting(u)
                fin = urlsplit(final)
                if final != u:
                    if fin.scheme not in ('http', 'https') or not fin.hostname:
                        raise ValueError(f'redirect to non-http(s) scheme refused: {fin.scheme}')
                    if fin.hostname in self.blocked_hosts: raise ValueError('redirect to a blocked site')
                    self.event('redirected', url=u[:200], to=final[:200]); u = final
                    onion = fin.hostname.lower().endswith('.onion')
                raw = got; url = u
                if u.startswith('http://') and not onion and self.network == 'tor': self.event('insecure_http', url=u)
                break
            except BudgetSpent: raise
            except Exception as x: self.event('fetch_failed', url=u, why=f'{x.__class__.__name__}: {str(x)[:200]}')
        # Wayback CDX fallback for dead/Tor-blocked clear-web pages (same network mode; never mixes WARP and Tor).
        if raw is None and not onion and self.job.get('wayback_fallback', True):
            wb = self._wayback_get(cand['url'])
            if wb:
                raw, url, archive_date = wb
                self.archived_pages += 1
                self.event('archive_fallback', url=cand['url'][:200], archive_date=archive_date, archive_url=url[:200])
        return raw, url, archive_date

    def _page_text(self, cand, raw, url, archive_date):
        """(doc, title, full page text), or None if the page is blocked or has almost no text."""
        doc = minidom.parse(raw) if '<' in raw[:2000] else None
        title = (doc.find('title').text() if doc and doc.find('title') else cand['title'])[:300]
        if archive_date: title = f'[Archived {archive_date}] {title}'[:300]
        text = doc.find('body').text('\n') if doc and doc.find('body') else (doc.text('\n') if doc else raw)
        if doc and len(' '.join(text.split())) < self.min_text:                # forums (Discourse) keep the readable page in <noscript>
            text = '\n'.join([text] + [n.text('\n') for n in doc.find_all('noscript')]).strip()
        title, text = clean_text(title), clean_text(text)
        cat = blocked(title + ' ' + text, url)                                 # scan the full page text, not just the first 20k chars
        if cat:
            self.blocked_counts[cat] = self.blocked_counts.get(cat, 0) + 1
            self.outcome[cand['url']] = 'blocked'
            self.blocked_hosts.add(urlsplit(url).hostname); self.event('page_blocked', host=urlsplit(url).hostname, category=cat); return None
        if len(' '.join(text.split())) < self.min_text:
            self.outcome[cand['url']] = 'could not be loaded'
            self.event('fetch_failed', url=url, why='almost no text (JavaScript-only or error page)'); return None
        return doc, title, text

    def _main_text(self, raw, url, doc, text):
        """Drop menus and footers where the cleaner can; returns (text, date, author, language)."""
        meta_date = extract_page_date(raw, doc); meta_author = ''; meta_lang = ''
        if doc and self.extras and self.extras.trafilatura:           # main text only: no menus, footers or cookie banners
            meta = self.extras.extract_meta(raw, url) if hasattr(self.extras, 'extract_meta') else None
            main = meta['text'] if meta else self.extras.clean(raw, url)
            if meta:
                meta_date = meta_date or meta.get('date') or ''
                meta_author = meta.get('author') or ''
                meta_lang = meta.get('lang') or ''
            n_main, n_full = len(' '.join((main or '').split())), len(' '.join(text.split()))
            if n_main >= MIN_TEXT and n_main >= 0.3 * n_full: text = clean_text(main); self.cleaned += 1   # not when it throws away most of the page (lists, directories)
        if not meta_lang: meta_lang = detect_lang(text)
        return text, meta_date, meta_author, meta_lang

    def _page_simhash(self, url, text):
        """SimHash of a new page (0 for short ones), or None if it is a copy of a page already read."""
        # Near-duplicate / mirror collapse (e.g. cloned .onion sites).
        sh = simhash64(text) if len(text) >= 400 else 0
        if sh:
            for prev_url, prev_sh in self.seen_simhashes.items():
                if urlsplit(prev_url).hostname != urlsplit(url).hostname or prev_url != url:
                    dist = hamming(sh, prev_sh)
                    if dist <= 6:
                        self.mirrors_skipped += 1
                        self.event('mirror_skipped', url=url[:200], same_as=prev_url[:200], dist=dist)
                        return None
            self.seen_simhashes[url] = sh
        return sh

    def _find_onion_location(self, cand, url, title, doc):
        """The site's own onion address (header or meta tag), queued as a candidate in Tor mode."""
        with self.lock:
            ol = self._onion_locs.pop(url, None) or self._onion_locs.pop(cand['url'], None)
        if not ol and doc:
            for m in doc.find_all('meta'):
                if (m.get('http-equiv') or '').lower() == 'onion-location':
                    ol = parse_onion_location(m.get('content'))
                    if ol: break
        if ol:
            self.event('onion_location', url=url[:200], onion=ol)
            if not hasattr(self, 'discovered_onions'): self.discovered_onions = []
            if self.network == 'tor' and ol not in self.pages and all(d['url'] != ol for d in self.discovered_onions):
                self.discovered_onions.append(dict(url=ol, title=f'{title} (official Onion-Location)', snippet='',
                                                   kind='onion', label='verified', engine='onion-location', marked=False, consensus=2))
        return ol

    def load(self, cand):
        """Fetch and parse one page (onion https -> http retry). Returns (page, text, doc) or None; logs why it failed."""
        raw, url, archive_date = self._fetch_page(cand)
        if raw is None: self.outcome[cand['url']] = 'could not be loaded'; return None
        # Post-redirect deduplication: Excavator click-throughs and aliases can land on an already-read URL.
        if url in self.pages or any(url.rstrip('/').lower() == p.rstrip('/').lower() for p in self.pages):
            self.event('duplicate_url_skipped', url=url[:200]); return None
        got = self._page_text(cand, raw, url, archive_date)
        if not got: return None
        doc, title, text = got
        text, meta_date, meta_author, meta_lang = self._main_text(raw, url, doc, text)
        sh = self._page_simhash(url, text)
        if sh is None: return None
        ol = self._find_onion_location(cand, url, title, doc)
        sha = hashlib.sha256(raw.encode('utf-8', 'replace')).hexdigest()
        page = dict(url=url, title=title, sha256=sha, fetched=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), kind=cand['kind'],
                    label=cand['label'], engine=cand['engine'], chars=len(text), norm=norm(text),
                    simhash=f'{sh:016x}' if sh else '', onion_location=ol or '', archive_date=archive_date or '',
                    published=meta_date or archive_date or '', author=meta_author[:120], lang=meta_lang[:16],
                    tier=source_tier(url, cand.get('label', '')))
        self.pages[url] = page; self.outcome[cand['url']] = 'read'
        self.db.execute('INSERT INTO pages VALUES (?, ?, ?)', (url, title, text))
        self.index_page(url, text)
        return page, text, doc
