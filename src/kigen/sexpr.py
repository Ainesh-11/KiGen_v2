"""Minimal, dependency-free S-expression reader/writer for KiCad files."""

import gc
import re
from dataclasses import dataclass, field
from typing import Union


@dataclass
class Atom:
    value: str
    # Whether the atom was written as a quoted string.  Not part of equality:
    # ``Atom("x") == Atom("x", quoted=True)``.
    quoted: bool = field(default=False, compare=False)


@dataclass
class ListNode:
    items: list["Node"]


Node = Union[Atom, ListNode]


_TOKEN = re.compile(
    r'(\()'                      # 1: open
    r'|(\))'                     # 2: close
    r'|"((?:[^"\\]|\\[\s\S])*)"'   # 3: quoted string
    r'|([^\s()"][^\s()]*)'        # 4: bare atom
    r'|(\S)'                     # 5: anything else (error)
)
# Whole tokens, for the fast path (dispatch on the first character).
_FAST_TOKEN = re.compile(r'[()]|"[^"\\]*(?:\\[\s\S][^"\\]*)*"|[^\s()"][^\s()]*|\S')
_ESCAPE = re.compile(r"\\([\s\S])")
_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}


def _unescape(text: str) -> str:
    if "\\" not in text:
        return text

    return _ESCAPE.sub(lambda match: _ESCAPES.get(match.group(1), match.group(1)), text)


class SExprParser:
    """Parses exactly one S-expression (a list or an atom) from ``text``.

    Quoted strings become ``Atom(value, quoted=True)`` with ``\\"``,
    ``\\\\``, ``\\n``, ``\\r`` and ``\\t`` unescaped."""

    def __init__(self, text: str):
        self.text = text

    def parse(self) -> Node:
        # A schematic is millions of small objects; pausing the cyclic garbage
        # collector while building them makes loading 3-5x faster (nothing
        # here creates reference cycles).
        enabled = gc.isenabled()
        gc.disable()

        try:
            root = self._parse_fast()
        finally:
            if enabled:
                gc.enable()

        if root is None:
            # Malformed input: re-parse slowly for a precise error message.
            return self._parse_precise()

        return root

    def _parse_fast(self) -> Node | None:
        """Returns ``None`` on any syntax error."""
        stack: list[list[Node] | None] = []
        current: list[Node] | None = None
        root: Node | None = None

        for token in _FAST_TOKEN.findall(self.text):
            first = token[0]

            if first == "(":
                node = ListNode([])

                if current is not None:
                    current.append(node)
                elif root is None:
                    root = node
                else:
                    return None

                stack.append(current)
                current = node.items
            elif first == ")":
                if current is None:
                    return None

                current = stack.pop()
            else:
                if first == '"':
                    if len(token) == 1:
                        return None

                    body = token[1:-1]
                    atom = Atom(_unescape(body), quoted=True)
                else:
                    atom = Atom(token)

                if current is not None:
                    current.append(atom)
                elif root is None:
                    root = atom
                else:
                    return None

        if current is not None:
            return None

        return root

    def _parse_precise(self) -> Node:
        stack: list[list[Node]] = []
        root: Node | None = None

        for match in _TOKEN.finditer(self.text):
            kind = match.lastindex

            if kind == 1:
                node = ListNode([])

                if stack:
                    stack[-1].append(node)
                elif root is None:
                    root = node
                else:
                    raise ValueError(f"Unexpected data at position {match.start()}")

                stack.append(node.items)
            elif kind == 2:
                if not stack:
                    raise ValueError(f"Unexpected data at position {match.start()}")

                stack.pop()
            elif kind == 3 or kind == 4:
                atom = Atom(_unescape(match.group(3)), quoted=True) if kind == 3 else Atom(match.group(4))

                if stack:
                    stack[-1].append(atom)
                elif root is None:
                    root = atom
                else:
                    raise ValueError(f"Unexpected data at position {match.start()}")
            elif match.group(5) == '"':
                raise ValueError("Unterminated quoted string")
            else:
                raise ValueError(f"Unexpected data at position {match.start()}")

        if stack:
            raise ValueError("Unclosed list")

        if root is None:
            raise ValueError("Unexpected end of input")

        return root


def parse(text: str) -> Node:
    """Parse one S-expression."""
    return SExprParser(text).parse()


_BARE_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.+-*/:#!<>=?@$%&^~|")


def _quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _atom_text(atom: Atom) -> str:
    if atom.quoted or not atom.value or any(char not in _BARE_SAFE for char in atom.value):
        return _quote(atom.value)

    return atom.value


def _is_xy(node: Node) -> bool:
    return (
        isinstance(node, ListNode)
        and bool(node.items)
        and isinstance(node.items[0], Atom)
        and node.items[0].value == "xy"
        and all(isinstance(item, Atom) for item in node.items)
    )


def _flat(node: Node) -> str:
    if isinstance(node, Atom):
        return _atom_text(node)

    return "(" + " ".join(_flat(item) for item in node.items) + ")"


def dumps(node: Node, indent: str = "\t") -> str:
    """Serialise a node in KiCad's layout: one list per line, nested lists
    indented, atoms kept on the line of their parent list."""
    lines: list[str] = []

    def write(current: Node, depth: int) -> None:
        if isinstance(current, Atom):
            lines.append(indent * depth + _atom_text(current))
            return

        head: list[str] = []
        children: list[ListNode] = []

        for item in current.items:
            if isinstance(item, Atom) and not children:
                head.append(_atom_text(item))
            else:
                children.append(item)

        if not children:
            lines.append(indent * depth + "(" + " ".join(head) + ")")
            return

        lines.append(indent * depth + "(" + " ".join(head))

        if all(_is_xy(child) for child in children):
            # KiCad keeps point lists such as (pts (xy ..) (xy ..)) on one line.
            lines.append(indent * (depth + 1) + " ".join(_flat(child) for child in children))
            lines.append(indent * depth + ")")
            return

        for child in children:
            write(child, depth + 1)

        lines.append(indent * depth + ")")

    write(node, 0)
    return "\n".join(lines) + "\n"
