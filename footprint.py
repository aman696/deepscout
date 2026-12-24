"""Rules of a footprint run (a person checks their own exposure): what a token is, where a page mentions it, and what
must go before anything is written down. Pure functions, used by the scout in the VM and again by the host's gate.

The rules keep little on purpose: only the text around a mention, of that only plain words; on lines that look like a
data dump only the token itself. Unsure means removed. Inside this file the token and the marks are single private-use
characters, so that no rule can take them for text."""
import re
from urllib.parse import unquote, urlsplit

LIMIT = 300                 # characters of one quote
SPAN = 1200                 # characters on each side of a mention that the rules look at (bounds their work on huge pages)
PER_PAGE = 3                # quotes from one page
TRIES = 20                  # mentions looked at on one page

EMAIL_TOKEN = re.compile(r'[A-Za-z0-9._%][A-Za-z0-9._%-]{0,63}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{1,23}')
PHONE_TOKEN = re.compile(r'\+?[0-9]{7,15}')
HANDLE_TOKEN = re.compile(r'[A-Za-z0-9._-]{3,40}')


def token_kind(token):
    """'email', 'phone' or 'handle'; None if it is not exactly one of them. No '+' in an email: it could join two tokens."""
    if not isinstance(token, str) or not 3 <= len(token) <= 100 or token.startswith('-'): return None    # '-x': an option, or "without x"
    if PHONE_TOKEN.fullmatch(token): return 'phone'
    if EMAIL_TOKEN.fullmatch(token): return 'email'
    if not HANDLE_TOKEN.fullmatch(token) or not re.search(r'[A-Za-z0-9]', token): return None
    if not re.search(r'[A-Za-z]', token) and len(re.findall(r'\d', token)) > 15: return None             # a card number, not a name
    return 'handle'


def mention(token):
    """Pattern for the token as a whole word: any case for emails and handles, only the digits count for phones."""
    if token_kind(token) != 'phone':
        return re.compile(rf'(?<!\w)(?<!\w[.+%-])(?<![\w.-]@){re.escape(token)}(?!\w|@|[.-]\w)', re.I)
    digits = re.sub(r'^(?:\+|00)', '', token)
    return re.compile(r'(?<!\w)(?<!\d[ .,/-])(?:\+|00)?' + r'(?:[ ().\-/]|\(0\)){0,4}'.join(digits) + r'(?!\w|[ .,/-]\d)')


# ---------------------------------------------------------------- private marks
MAIN, REMOVED, OTHER, CUT = '\ue000', '\ue001', '\ue002', '\ue003'
WORDS = {REMOVED: '[removed]', OTHER: '[other person]', CUT: '[...]'}
T = '\ue000\ue010-\uf8ff'                    # the token, one character for each way it is spelled
M = '\ue001-\ue003'
HIDDEN = re.compile(r'[\ue000-\uf8ff\u200b-\u200f\u2060\u00ad\ufeff]')
WIDE = {i: i - 0xfee0 for i in range(0xff01, 0xff5f)}          # full-width letters and colons


def prepare(text):
    """Text without invisible characters that would split a word, and with columns marked by | as in a table."""
    def gap(m):
        inside = m.start() and m.end() < len(m.string) and m.string[m.start() - 1] != '\n' and m.string[m.end()] != '\n'
        return ' | ' if inside and ('\t' in m[0] or len(m[0]) > 2) else m[0]
    return re.sub(r'[ \t]+', gap, HIDDEN.sub('', text).translate(WIDE))


def columns(html):
    """The same for a page's source: table cells would otherwise stand side by side like words of a sentence."""
    return re.sub(r'(?i)<(?=t[dh][\s>])', ' | <', prepare(html)) if '<' in html[:2000] else html


def _shield(text, token):
    spelled = {}
    def one(m): return spelled.setdefault(m[0], chr(0xe010 + min(len(spelled), 5000)))
    return mention(token).sub(one, text), {c: s for s, c in spelled.items()}


def _expand(t, spelled):
    return ''.join(WORDS.get(c) or spelled.get(c, c) for c in t)


# ---------------------------------------------------------------- what a secret or another person looks like
LABEL = (r'(?:[\w-]{0,20}(?:password|passwort|passwd|passphrase|passcode|kennwort|contrase[nñ]a|senha|mot de passe|парол|secret|credential|mnemonic'
         r'|(?:api|private|access)[ _-]?key|seed[ _-]?phrase)[\w-]{0,20}'
         r'|(?<![^\W_])(?:pass|passe|pwd?|psw|pw|pin|token|hash|hashed|md5|sha-?\d{0,3}|ntlm|bcrypt|salt|cvv2?|cvc2?|ccn?|card(?: number)?|ssn|iban|otp|2fa'
         r'|session(?:[_ ]?id)?|cookie|auth|key|seed|answer|dob|birth ?(?:day|date))s?(?![^\W_]))')
CLOSE = r'["\'\])}>*_`]*'
OPEN = r'["\'\[({]*'
SECRET_LINE = re.compile(rf'({LABEL}{CLOSE}[ \t]*(?:[:=|]+>?\s*|->\s*|\n\s*))([^\n{T}]*)', re.I)
TOKEN_AS_SECRET = re.compile(rf'({LABEL}{CLOSE}[ \t]*[:=]+\s*{OPEN})[{T}](?!{CLOSE}\s*[:|;,=])', re.I)
LABEL_PAIR = re.compile(rf'({LABEL}{CLOSE}(?: *(?:[:=|]+>?|->)\s*| +(?:is|was) +| +(?=\d)){OPEN})(\w[^\s{T}{M}]*)', re.I)
TOKEN_PAIR = re.compile(rf'([{T}]{CLOSE}\s*(?:(?:[:=|]\s*)+>?|->|-{{2,}}|»|[;,/](?=\S))\s*{OPEN})(\w[^\s{T}{M}]*)')
BEFORE_PAIR = re.compile(rf'([^\W_]+)(["\']?[:;=|,/]["\']?[{T}])')
EMAIL = re.compile(r'[\w.+%-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){0,5}|(?<!\w)@\w{2,}')
NUMBER = re.compile(r'(?<!\w)\+?\(?\d(?:[ .()/-]{0,3}\d){6,}(?!\w)')
HARMLESS_NUMBER = re.compile(r'\d{4}-\d{2}-\d{2}(?: \d{1,2})?|\d{1,3}(?:\.\d{3})+')
BENIGN = set('user username login email e-mail mail mailto phone tel telephone mobile nick nickname name handle contact account member seller author by from to '
             'id telegram icq jabber xmpp profile benutzer konto telefon'.split())
FUNCTION = set('the a an is are was were be been by of to in on at and or from with for as has have had this that it its i we you he she they my your our his her '
               'their not but if der die das und ist nicht von mit für ein eine ich zu im auf le la les des une et est pour dans avec el los las que por con del '
               'и в не на что с по это как'.split())
PUNCT = r'["\'“”‘’«»*_.,;:!?…=|>/()\[\]{}#-]*'
LETTERS = re.compile(rf'{PUNCT}([^\W\d_]{{1,30}}(?:[\'’-][^\W\d_]{{1,30}}){{0,3}}){PUNCT}')
PLAIN = re.compile(rf'{PUNCT}(?:[$€£]?\d{{1,4}}(?:[.,]\d{{1,3}}){{0,2}}(?:st|nd|rd|th|k|m|b|kb|mb|gb|tb|%|€)?|\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}:\d{{2}}(?::\d{{2}})?'
                   rf'|(?:https?://)?(?:[a-z0-9-]{{1,63}}\.){{1,4}}(?:com|org|net|onion|info|biz|io|ru|de|uk|co|fr|eu|me|xyz))?{PUNCT}|[^\w\s]{{1,3}}', re.I)


def _plain(word):
    """An ordinary word, short number, date or site name; a word around the token or a mark is looked at in its parts."""
    return all(LETTERS.fullmatch(p) or PLAIN.fullmatch(p) for p in re.split(f'[{T}{M}]', word))


def _words(s): return ' '.join(w if _plain(w) else REMOVED for w in s.split())


def _prose(s):
    """A sentence, not a row of data: at least four plain words, some of them the small words of a language."""
    ws = [m[1].lower() for m in map(LETTERS.fullmatch, s.split()) if m]
    return len(ws) >= 4 and sum(w in FUNCTION for w in ws) >= max(1, len(ws) // 6)


def _number(m):
    if HARMLESS_NUMBER.fullmatch(m[0]): return m[0]
    d = [int(c) for c in re.sub(r'\D', '', m[0])]
    luhn = sum(d[-1::-2]) + sum(sum(divmod(2 * x, 10)) for x in d[-2::-2])
    return REMOVED if len(d) > 15 or (len(d) > 12 and luhn % 10 == 0) else OTHER


def _side(seg, before_token, sentence):
    """The part of a line on one side of the token, field by field: sentences and labels stay, data goes."""
    fields = re.split(r'([|;=]|:(?=\S)(?!\d\d\b)|,(?=\S)|-{2,}|->)', seg)
    for i in range(0, len(fields), 2):
        f = fields[i]
        if not re.search(r'\w', f): continue
        name = f.strip(' "\'([{:').lower() in BENIGN
        label = name and (before_token and i == len(fields) - 1 or i + 1 < len(fields) and fields[i + 1] in ':=')
        if label or _prose(f) or (sentence and len(fields) == 1):
            fields[i] = f' {_words(f)} ' if label or not i else re.sub(r'\S+', REMOVED, _words(f), count=1) + ' '      # `bob:secret and then a sentence`
        else: fields[i] = re.match(r'[\s:]*', f)[0] + REMOVED + ' '
    return ''.join(fields)


def _line(line):
    if not re.search(f'[{T}]', line): return _words(line) if _prose(line) and '|' not in line else CUT     # another record, a list, a menu
    parts = re.split(f'([{T}])', line); sentence = _prose(line)
    return ''.join(p if i % 2 else _side(p, i + 1 < len(parts), sentence) for i, p in enumerate(parts))


def _pairs(t):
    """Last look at the joined text, with the patterns the gate uses: nothing may follow a label or the token as its value."""
    t = LABEL_PAIR.sub(lambda m: m[1] + REMOVED, t)
    t = TOKEN_PAIR.sub(lambda m: m[1] + REMOVED, t)
    return BEFORE_PAIR.sub(lambda m: m[0] if m[1].lower() in BENIGN else REMOVED + m[2], t)


def _people(t): return NUMBER.sub(_number, EMAIL.sub(OTHER, t))


def _clean(t):
    t = SECRET_LINE.sub(lambda m: m[1] + REMOVED + ' ' if re.search(r'\w', m[2]) else m[0], t)
    t = _people(TOKEN_AS_SECRET.sub(lambda m: m[1] + REMOVED, t))
    t = _pairs(' '.join(' '.join(map(_line, t.split('\n'))).split()))
    return re.sub(rf'([{M}])(?: \1)+', r'\1', t)


def _window(t, spelled):
    """At most LIMIT characters of whole words around the mention."""
    ws = t.split(); lo = next(i for i, w in enumerate(ws) if MAIN in w); hi = lo + 1
    size = lambda a, b: len(_expand(' '.join(ws[a:b]), spelled))
    grown = True
    while grown:
        grown = False
        if lo and size(lo - 1, hi) <= LIMIT: lo -= 1; grown = True
        if hi < len(ws) and size(lo, hi + 1) <= LIMIT: hi += 1; grown = True
    return ' '.join(ws[lo:hi]).strip(f' {CUT}')


def excerpts(text, token, most=PER_PAGE):
    """The passages that mention the token, already without secrets and other people; [] if there is no exact mention."""
    text = prepare(text); out = []; last = -1
    for n, m in enumerate(mention(token).finditer(text)):
        if n >= TRIES or len(out) >= most: break
        s, e = m.span()
        if s < last: continue
        a, b = max(0, s - SPAN), min(len(text), e + SPAN)
        left, right = text[a:s], text[e:b]
        if a: left = left.split('\n', 1)[1] if '\n' in left else left[100:]             # not from the middle of a line:
        if b < len(text): right = right.rsplit('\n', 1)[0] if '\n' in right else right[:-100]    # its label would be missing
        t, spelled = _shield(left + MAIN + right, token); spelled[MAIN] = m[0]
        t = _clean(t)
        if MAIN not in t: continue                       # the token was itself the value of a secret
        q = _expand(_window(t, spelled), spelled)
        if len(q) > LIMIT or problem(q, token): q = f'{m[0]} {WORDS[REMOVED]}'          # never less strict than the gate
        if q not in out: out.append(q)
        last = e + LIMIT // 2
    return out


def title(text, token):
    """A page title by the same rules, but without the need for a sentence; '' if something doubtful is left."""
    t, spelled = _shield(prepare(text), token)
    t = _people(SECRET_LINE.sub(lambda m: m[1] + REMOVED + ' ', t))
    t = _expand(_pairs(_line(t) if re.search(f'[{T}]', t) else _words(t)), spelled)[:LIMIT]
    return '' if problem(t, token) else t


def problem(text, token):
    """Why this text of a footprint run may not be kept, or None. The gate asks this about everything from the VM."""
    if HIDDEN.search(text): return 'hidden characters'
    for mark, word in WORDS.items(): text = text.replace(word, mark)
    t, _ = _shield(text, token)
    if EMAIL.search(t): return "another person's address"
    if any(_number(m) != m[0] for m in NUMBER.finditer(t)): return 'a phone or card number'
    if LABEL_PAIR.search(t) or TOKEN_PAIR.search(t) or any(m[1].lower() not in BENIGN for m in BEFORE_PAIR.finditer(t)): return 'a value beside a label or the token'
    if not all(map(_plain, t.split())): return 'looks like a secret'
    return None


# ---------------------------------------------------------------- addresses
URL_DATA = re.compile(rf'[?&;/](?:pass\w*|pwd|pw|token|session\w*|sid|auth|key|hash|phone|tel|e?mail|user\w*|name)=[^&{T}]|[{T}][:|;]\w|\+\d{{7}}', re.I)


def url_ok(url, token):
    """May this address be opened and written down? Not if it carries a login or another person's data."""
    try: sp = urlsplit(url)
    except ValueError: return False
    if '@' in sp.netloc or HIDDEN.search(url): return False
    t, _ = _shield(unquote(unquote(url)), token)
    return not EMAIL.search(t) and not URL_DATA.search(t)


def safe_url(url, token):
    """The address itself, or only its site."""
    if url_ok(url, token): return url
    try: sp = urlsplit(url); return f'{sp.scheme}://{sp.hostname}/' if sp.scheme in ('http', 'https') and sp.hostname else ''
    except ValueError: return ''
