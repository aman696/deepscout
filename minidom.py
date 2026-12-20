"""Tiny HTML tree for engine plug-ins and page extraction (stdlib only; runs in the scout VM and in host tests).
Never executes anything: scripts, styles and comments are kept out of text. Tolerates broken HTML."""
from html.parser import HTMLParser

VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}
SKIP_TEXT = {'script', 'style', 'noscript', 'template', 'svg', 'head'}
BLOCK = {'p', 'div', 'li', 'ul', 'ol', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'tr', 'table', 'section', 'article', 'header',
         'footer', 'blockquote', 'pre', 'dd', 'dt', 'hr', 'main', 'aside', 'nav', 'form', 'cite'}
MAX_NODES = 200_000


class Node:
    __slots__ = ('tag', 'attrs', 'children', 'parent')
    def __init__(self, tag, attrs=None, parent=None):
        self.tag, self.attrs, self.children, self.parent = tag, dict(attrs or {}), [], parent

    def get(self, k, default=''):
        v = self.attrs.get(k); return default if v is None else v

    def classes(self): return set(self.get('class').split())

    def iter(self):
        stack = [self]
        while stack:
            n = stack.pop()
            if isinstance(n, Node):
                yield n
                stack.extend(reversed(n.children))

    def find_all(self, tag=None, cls=None, **attrs):
        out = []
        for n in self.iter():
            if n is self: continue
            if tag and n.tag != tag: continue
            if cls and cls not in n.classes(): continue
            if any(n.get(k) != v for k, v in attrs.items()): continue
            out.append(n)
        return out

    def find(self, tag=None, cls=None, **attrs):
        r = self.find_all(tag, cls, **attrs); return r[0] if r else None

    def text(self, sep=' '):
        parts = []
        def need_space():
            return bool(parts) and not parts[-1][-1:].isspace()
        # Explicit stack avoids RecursionError on deeply nested HTML (>1000 levels).
        stack = [('enter', c) for c in reversed(self.children)]
        while stack:
            kind, item = stack.pop()
            if kind == 'leave_block':
                if parts and parts[-1] == '\x00': parts.pop()
                parts.append('\n')
            elif kind == 'leave_inline':
                if need_space(): parts.append('\x00')
            elif isinstance(item, str):
                if item and not item[:1].isspace() and item[:1] not in '.,;:!?)]}' and parts and not parts[-1][-1:].isspace() and parts[-1][-1:] not in '([{':
                    if parts[-1] == '\x00': parts[-1] = ' '
                elif parts and parts[-1] == '\x00':
                    parts.pop()
                parts.append(item)
            elif item.tag not in SKIP_TEXT:
                if item.tag in BLOCK:
                    if parts and parts[-1] == '\x00': parts.pop()
                    parts.append('\n')
                    stack.append(('leave_block', None))
                    stack.extend(('enter', c) for c in reversed(item.children))
                else:
                    if need_space(): parts.append('\x00')
                    stack.append(('leave_inline', None))
                    stack.extend(('enter', c) for c in reversed(item.children))
        cleaned = ''.join(p for p in parts if p != '\x00')
        lines = [' '.join(l.split()) for l in cleaned.split('\n')]
        return '\n'.join(l for l in lines if l) if sep == '\n' else ' '.join(' '.join(lines).split())


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node('#root'); self.cur = self.root; self.count = 0; self.open_tags = {}

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > MAX_NODES: return
        n = Node(tag, attrs, self.cur); self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n
            self.open_tags[tag] = self.open_tags.get(tag, 0) + 1

    def handle_startendtag(self, tag, attrs):
        self.count += 1
        if self.count <= MAX_NODES: self.cur.children.append(Node(tag, attrs, self.cur))

    def handle_endtag(self, tag):
        if not self.open_tags.get(tag): return          # O(1) skip for unmatched closing tags
        n = self.cur
        popped = []
        while n is not self.root and n.tag != tag:
            popped.append(n.tag); n = n.parent
        if n is not self.root:
            for t in popped:
                self.open_tags[t] -= 1
            self.open_tags[tag] -= 1
            self.cur = n.parent

    def handle_data(self, data):
        if self.count <= MAX_NODES: self.cur.children.append(data)


def parse(html):
    b = _Builder()
    try: b.feed(html); b.close()
    except Exception: pass                      # broken HTML: keep what was parsed
    return b.root
