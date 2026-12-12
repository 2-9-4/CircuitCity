"""Span-based KiCad S-expression reader. Never reserialize an existing tree."""
from __future__ import annotations

from dataclasses import dataclass
import re

_TOKEN = re.compile(r'\s+|"(?:\\.|[^"\\])*"|[()]|[^\s()"]+', re.DOTALL)


@dataclass(frozen=True)
class Atom:
    raw: str
    start: int
    end: int

    @property
    def value(self) -> str:
        if not self.raw.startswith('"'):
            return self.raw
        # KiCad string escapes: preserve unknown escapes rather than silently dropping them.
        return re.sub(r'\\(["\\nrt])', lambda m: {
            '"': '"', '\\': '\\', 'n': '\n', 'r': '\r', 't': '\t',
        }[m[1]], self.raw[1:-1])


@dataclass(frozen=True)
class Node:
    items: tuple[Atom | Node, ...]
    start: int
    end: int

    @property
    def tag(self) -> str:
        return self.atom(0).value

    def atom(self, index: int) -> Atom:
        if index >= len(self.items) or not isinstance(a := self.items[index], Atom):
            raise ValueError("Expected atom")
        return a

    def children(self, tag: str | None = None) -> tuple[Node, ...]:
        return tuple(n for n in self.items if isinstance(n, Node)
                     and (tag is None or n.tag == tag))

    def one(self, tag: str) -> Node:
        nodes = self.children(tag)
        if len(nodes) != 1:
            raise ValueError(f"Expected exactly one {tag}, got {len(nodes)}")
        return nodes[0]

    def key(self) -> tuple[object, ...]:
        """Whitespace-independent, order-preserving structural identity."""
        return tuple(x.key() if isinstance(x, Node) else x.value for x in self.items)


def parse(source: str) -> Node:
    stack: list[tuple[int, list[Atom | Node]]] = []
    root: Node | None = None
    pos = 0
    for match in _TOKEN.finditer(source):
        if match.start() != pos:
            raise ValueError(f"Invalid token at {pos}")
        pos = match.end()
        token = match.group()
        if token.isspace():
            continue
        if root is not None:
            raise ValueError("Trailing expression")
        if token == "(":
            if len(stack) >= 256:
                raise ValueError("Excessive nesting")
            stack.append((match.start(), []))
        elif token == ")":
            if not stack:
                raise ValueError("Unexpected close")
            start, items = stack.pop()
            n = Node(tuple(items), start, pos)
            n.tag  # reject empty or headless lists
            if stack:
                stack[-1][1].append(n)
            else:
                root = n
        else:
            if not stack:
                raise ValueError("Atom outside root")
            stack[-1][1].append(Atom(token, match.start(), pos))
    if pos != len(source) or stack or root is None:
        raise ValueError("Incomplete expression")
    return root


def quote(value: str) -> str:
    if any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise ValueError("Control character in string")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace(
        "\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + '"'


def splice(source: str, start: int, end: int, replacement: str) -> str:
    return source[:start] + replacement + source[end:]
