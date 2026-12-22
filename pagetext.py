"""Page text as data: cleaning, normalising for verbatim quotes, language and date detection, chunks, SimHash.
Pure functions, no network and no state."""
import hashlib, re

ONION_V3_RE = re.compile(r'https?://(?:[a-z0-9-]{1,63}\.)*[a-z2-7]{56}\.onion(?:/[^\s"\'<>]*)?', re.I)
DATE_RE = re.compile(r'(?:^|[^0-9])(20\d{2}-\d{2}-\d{2})(?:$|[^0-9])')

PUNCT = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'", '\u2032': "'", '\u00b4': "'", '`': "'",
                       '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u2033': '"', '\u00ab': '"', '\u00bb': '"',
                       '\u2010': '-', '\u2011': '-', '\u2012': '-', '\u2013': '-', '\u2014': '-', '\u2212': '-',
                       '\u00a0': ' ', '\u202f': ' ', '\u2009': ' ', '\u200b': '', '\u00ad': '', '\u2026': '...'})


def clean_text(s):
    """Page text without the characters gate.py refuses: PDF line ends become newlines, other controls and bidi marks go."""
    s = re.sub(r'\r\n?|[\x85\u2028\u2029]', '\n', s)
    return re.sub(r'[\u061c\u202a-\u202e\u2066-\u2069]', '', re.sub(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]', ' ', s))


def norm(s):
    """Text compared for verbatim quotes: case, whitespace and typographic quotes/dashes/spaces do not count."""
    return ' '.join(s.translate(PUNCT).split()).lower()


def detect_lang(text):
    """Lightweight script/stopword fallback when trafilatura doesn't supply language metadata."""
    sample = (text or '')[:4000]
    if not sample.strip(): return ''
    if len(re.findall(r'[\u0600-\u06FF]', sample)) >= 40:
        return 'fa' if re.search(r'[\u067E\u0686\u0698\u06AF\u06CC\u06A9]', sample) else 'ar'
    if len(re.findall(r'[\u0400-\u04FF]', sample)) >= 40: return 'ru'
    if len(re.findall(r'[\u4E00-\u9FFF]', sample)) >= 25: return 'zh'
    words = re.findall(r'[a-z]{2,}', sample.lower())
    if len(words) >= 20:
        s = set(words)
        if len(s & {'the', 'and', 'that', 'with', 'for', 'this', 'from'}) >= 3: return 'en'
        if len(s & {'der', 'die', 'das', 'und', 'ist', 'nicht', 'für'}) >= 3: return 'de'
        if len(s & {'les', 'des', 'est', 'une', 'pour', 'dans', 'avec'}) >= 3: return 'fr'
        if len(s & {'los', 'las', 'que', 'una', 'para', 'con', 'por'}) >= 3: return 'es'
    return ''


def simhash64(text):
    """64-bit SimHash over normalized 3-word shingles (stdlib only) for mirror/clone detection."""
    words = re.findall(r'[a-z0-9]{2,}', norm(text))
    if len(words) < 6: return 0
    shingles = {' '.join(words[i:i + 3]) for i in range(len(words) - 2)}
    acc = [0] * 64
    for sh in shingles:
        h = int.from_bytes(hashlib.blake2b(sh.encode('utf-8'), digest_size=8).digest(), 'big')
        for b in range(64): acc[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(64):
        if acc[b] > 0: out |= (1 << b)
    return out


def hamming(a, b):
    return (a ^ b).bit_count()


def chunk_text(text, size=800, overlap=120):
    """Split page text into paragraph-aligned chunks up to `size` chars with light overlap."""
    paras = [p.strip() for p in re.split(r'\n{2,}|\n', text) if p.strip()]
    if not paras: return []
    chunks, cur = [], ''
    for p in paras:
        while len(p) > size:
            if cur: chunks.append(cur); cur = ''
            cut = p.rfind(' ', 0, size)
            if cut < size // 2: cut = size
            chunks.append(p[:cut].strip())
            p = p[max(1, cut - overlap):].strip()
        if not cur: cur = p
        elif len(cur) + 1 + len(p) <= size: cur += '\n' + p
        else:
            chunks.append(cur)
            tail = cur[-overlap:].lstrip() if overlap else ''
            if tail and len(tail) + 1 + len(p) <= size:
                sp = tail.find(' ')
                if 0 < sp < len(tail) - 10: tail = tail[sp + 1:]
                cur = tail + '\n' + p
            else: cur = p
    if cur: chunks.append(cur)
    return chunks


def parse_onion_location(value):
    """Return a validated v3 .onion URL from an Onion-Location header/meta value, or None."""
    if not value: return None
    m = ONION_V3_RE.fullmatch(str(value).strip())
    return m.group(0)[:2000] if m else None


def extract_page_date(raw, doc=None):
    """Best-effort publication date (YYYY-MM-DD) from meta tags, time[datetime], or JSON-LD."""
    if doc:
        for m in doc.find_all('meta'):
            key = (m.get('property') or m.get('name') or m.get('itemprop') or '').lower()
            if key in ('article:published_time', 'og:published_time', 'datepublished', 'date', 'pubdate', 'dc.date', 'dc.date.issued'):
                hit = DATE_RE.search(m.get('content') or '')
                if hit: return hit.group(1)
        for t in doc.find_all('time'):
            hit = DATE_RE.search(t.get('datetime') or '')
            if hit: return hit.group(1)
    m = re.search(r'"datePublished"\s*:\s*"(20\d{2}-\d{2}-\d{2})', raw[:100000], re.I)
    return m.group(1) if m else ''
