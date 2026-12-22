"""Getting pages: GET through the guest proxy with caps, safe redirects, parallel prefetch, the Wayback fallback, exit IP."""
import json, os, re, ssl, urllib.error, urllib.request, zlib
from urllib.parse import urlsplit

from pagetext import parse_onion_location

UA = 'Mozilla/5.0 (Windows NT 10.0; rv:140.0) Gecko/20100101 Firefox/140.0'     # Tor Browser's generic ESR UA family
TEXT_TYPES = ('text/html', 'application/xhtml+xml', 'text/plain', 'application/json')
CA_FILES = ('/etc/ssl/certs/ca-certificates.crt', '/etc/ca-certificates/extracted/tls-ca-bundle.pem', '/etc/ssl/cert.pem')
PREFETCH = 3                 # pages downloaded ahead (in parallel) while Qwen reads the current one
PAGE_CAP = 2 * 2**20         # bytes downloaded per page
WAYBACK_CAP = 5              # max Wayback CDX archive fallback lookups per run (~60 req/min global limit)


class BudgetSpent(Exception): pass


class NoDowngrade(urllib.request.HTTPRedirectHandler):
    """Follow http(s) redirects only; refuse https->http on clear web and refuse non-public/loopback IPs."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme not in ('http', 'https') or not new.hostname:
            raise urllib.error.HTTPError(newurl, code, f'redirect to {new.scheme!r} refused', headers, fp)
        host = new.hostname.lower().strip('[]').rstrip('.')
        if not host.endswith('.onion') and host != 'searxng.cachy':
            if host == 'localhost' or host.endswith(('.local', '.cachy')):
                raise urllib.error.HTTPError(newurl, code, 'redirect to local host refused', headers, fp)
            import ipaddress
            try:
                if not ipaddress.ip_address(host).is_global:
                    raise urllib.error.HTTPError(newurl, code, 'redirect to non-public IP refused', headers, fp)
            except ValueError:
                pass
        if old.scheme == 'https' and new.scheme == 'http' and not host.endswith('.onion'):
            raise urllib.error.HTTPError(newurl, code, 'redirect from https to http refused', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class FetchMixin:
    """Scout's network side. State (bytes, lock, cookies, inflight, blocked_hosts ...) is set up in Scout.__init__."""
    def _get_ssl_ctx(self):
        with self.lock:
            if self._ssl_ctx is None:
                ca = next((f for f in CA_FILES if os.path.isfile(f) and os.path.getsize(f) > 0), None)
                self._ssl_ctx = ssl.create_default_context(cafile=ca)
            return self._ssl_ctx

    def _http_get(self, url, timeout):
        ctx = self._get_ssl_ctx()                                                # cached certificate bundle & TLS context
        # Allow HTTP/HTTPS handlers only (never FileHandler/FTPHandler/DataHandler).
        opener = urllib.request.OpenerDirector()
        for h in (urllib.request.ProxyHandler(), urllib.request.UnknownHandler(),
                  urllib.request.HTTPHandler(), urllib.request.HTTPSHandler(context=ctx),
                  urllib.request.HTTPDefaultErrorHandler(), NoDowngrade(),
                  urllib.request.HTTPErrorProcessor(),       # without it no redirect is followed and 403/404 pages count as text
                  urllib.request.HTTPCookieProcessor(self.cookies)):
            opener.add_handler(h)
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.5',
                                                   'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.9,application/json;q=0.8'})
        with opener.open(req, timeout=timeout) as r:
            ctype = (r.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            allow_pdf = bool(self.extras and getattr(self.extras, 'pdf', None))
            if ctype and ctype not in TEXT_TYPES and not (allow_pdf and ctype == 'application/pdf'):
                raise ValueError(f'content type {ctype} not allowed (text only)')
            ol = parse_onion_location(r.headers.get('Onion-Location')) or ''
            data = r.read(PAGE_CAP + 1)
            if len(data) > PAGE_CAP: data = data[:PAGE_CAP]
            if data.startswith(b'\x1f\x8b'): data = zlib.decompressobj(31).decompress(data, PAGE_CAP)   # Wayback sends the original gzip body
            if ctype == 'application/pdf' or data.startswith(b'%PDF-'):
                if not allow_pdf: raise ValueError('content type application/pdf not allowed (text only)')
                extracted = self.extras.extract_pdf(data)
                if not extracted: raise ValueError('PDF contained no extractable text')
                return extracted, 'text/plain', len(data), r.geturl(), ol
            cs = r.headers.get_content_charset() or 'utf-8'
            return data.decode(cs, 'replace'), ctype, len(data), r.geturl(), ol

    def fetch(self, url):
        text, final = self._get(url)
        self._local.last_final = final
        return text

    def _get(self, url):
        """Thread-safe fetch: returns (text, final URL after redirects)."""
        sp = urlsplit(url)
        if sp.scheme not in ('http', 'https') or not sp.hostname: raise ValueError('only http(s) URLs')
        if sp.hostname in self.blocked_hosts: raise ValueError('site blocked')
        if self.bytes > self.budget['mbytes'] * 2**20: raise BudgetSpent('download budget')
        self.check_time()
        timeout = 90 if (self.network == 'tor') else 30
        got = self.fetch_raw(url, timeout)
        text, ctype, n = got[:3]
        ol = got[4] if len(got) > 4 else ''
        if ol:
            with self.lock: self._onion_locs[url] = ol
        with self.lock: self.bytes += n
        final = got[3] if len(got) > 3 and got[3] else url
        if ol and final != url:
            with self.lock: self._onion_locs[final] = ol
        return text, final       # final URL after redirects (e.g. an engine's click-through link)

    def prefetch(self, urls):
        """Start downloading pages in the background (at most PREFETCH at a time) so they are ready when read."""
        for u in urls:
            if u not in self.inflight and u not in self.pages and urlsplit(u).hostname not in self.blocked_hosts:
                self.inflight[u] = self.pool.submit(self._get, u)

    def _get_waiting(self, url):
        t = self.clock()
        try:
            fut = self.inflight.pop(url, None)
            return fut.result() if fut else self._get(url)
        finally:
            dt = self.clock() - t
            with self.lock: self.timing['net_wait_s'] += dt

    def _wayback_get(self, url):
        """Fetch the latest HTTP-200 Wayback snapshot for a blocked/dead clear-web page, capped per run."""
        with self.lock:
            if self.wayback_used >= WAYBACK_CAP: return None
            self.wayback_used += 1
        sp = urlsplit(url)
        if sp.scheme not in ('http', 'https') or not sp.hostname or sp.hostname.endswith('.onion'): return None
        if sp.hostname == 'web.archive.org' or sp.hostname in self.blocked_hosts: return None
        from urllib.parse import quote
        cdx_url = (f'https://web.archive.org/cdx/search/cdx?url={quote(url, safe="")}'
                   f'&output=json&limit=-1&fl=timestamp,original&filter=statuscode:200')
        try:
            cdx_raw, _ = self._get(cdx_url)
            rows = json.loads(cdx_raw)
            if not isinstance(rows, list) or len(rows) < 2 or len(rows[-1]) < 2: return None
            ts, orig = str(rows[-1][0]), str(rows[-1][1])
            if not re.fullmatch(r'\d{14}', ts) or not orig.startswith(('http://', 'https://')): return None
            wb_url = f'https://web.archive.org/web/{ts}id_/{orig}'
            body, final = self._get(wb_url)
            date_str = f'{ts[:4]}-{ts[4:6]}-{ts[6:8]}'
            return body, final, date_str
        except BudgetSpent: raise
        except Exception: return None

    def record_exit_ip(self):
        """Best-effort exit IP check once per run (logged in run.json & gate.md; never fatal)."""
        url = 'https://check.torproject.org/api/ip' if self.network == 'tor' else 'https://api.ipify.org?format=json'
        try:
            body, _, _ = self.fetch_raw(url, 15)[:3]
            d = json.loads(body)
            ip = str(d.get('IP') or d.get('ip') or '').strip()
            if re.fullmatch(r'[0-9a-fA-F.:]{3,45}', ip):
                self.exit_ip = ip
                self.event('exit_ip', ip=ip, network=self.network)
        except Exception as x:
            self.event('exit_ip_failed', why=f'{x.__class__.__name__}: {str(x)[:100]}')
        return self.exit_ip
