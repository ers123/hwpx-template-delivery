"""Byte-level XML spans for HWPX parts, so that edits can splice new bytes into the ORIGINAL bytes.

Re-serialising a whole section with an XML library rewrites quotes, entities, empty-element style and
namespace placement everywhere. Hancom (and diff tools) then see a rewritten part. This module finds the exact
byte span of every element instead; callers replace only the spans they changed and copy everything else
verbatim. Pure standard library, works on bytes.
"""
import re

_TOKEN = re.compile(
    rb"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<![^>]*>|</[^>]*>|<(?:[^>\"']|\"[^\"]*\"|'[^']*')*>", re.S)
_NAME = re.compile(rb"<\s*/?\s*([^\s/>]+)")


class Node:
    __slots__ = ("name", "start", "end", "open_end", "close_start", "children", "parent")

    def __init__(self, name, start, parent):
        self.name, self.start, self.parent = name, start, parent
        self.end = self.open_end = self.close_start = -1
        self.children = []

    @property
    def local(self):
        return self.name.rsplit(b":", 1)[-1]


def scan(data):
    """Parse `data` into a Node tree; returns the root element node."""
    root, cur = None, None
    for m in _TOKEN.finditer(data):
        tok = m.group(0)
        if tok.startswith((b"<!", b"<?")):
            continue
        if tok.startswith(b"</"):
            cur.close_start, cur.end = m.start(), m.end()
            cur = cur.parent
            continue
        name = _NAME.match(tok).group(1)
        node = Node(name, m.start(), cur)
        if cur is not None:
            cur.children.append(node)
        elif root is None:
            root = node
        if tok.endswith(b"/>"):
            node.open_end = node.end = node.close_start = m.end()
        else:
            node.open_end = m.end()
            cur = node
    if root is None or cur is not None:
        raise ValueError("not well-formed XML (unbalanced tags)")
    return root


def find_all(node, local):
    """Descendants (document order) whose local name is `local`."""
    out = []
    for c in node.children:
        if c.local == local:
            out.append(c)
        out.extend(find_all(c, local))
    return out


def splice(data, replacements):
    """replacements: [(start, end, new_bytes)] non-overlapping; everything else is copied verbatim."""
    out, pos = [], 0
    for s, e, new in sorted(replacements, key=lambda r: r[0]):
        if s < pos:
            raise ValueError("overlapping replacements")
        out.append(data[pos:s])
        out.append(new)
        pos = e
    out.append(data[pos:])
    return b"".join(out)


def root_namespaces(data, root):
    """{prefix-or-'': uri bytes} declared on the root start tag."""
    return {m.group(1) or b"": m.group(2) for m in re.finditer(rb'\sxmlns(?::([^=\s]+))?\s*=\s*"([^"]*)"', data[root.start:root.open_end])}


def strip_redundant_ns(fragment, root_ns):
    """A fragment serialised on its own repeats xmlns declarations the root already has; drop exactly those."""
    m = _TOKEN.match(fragment)
    first = m.group(0)

    def keep(d):
        prefix, uri = d.group(1) or b"", d.group(2)
        return b"" if root_ns.get(prefix) == uri else d.group(0)

    cleaned = re.sub(rb'\sxmlns(?::([^=\s]+))?\s*=\s*"([^"]*)"', keep, first)
    return cleaned + fragment[m.end():]
