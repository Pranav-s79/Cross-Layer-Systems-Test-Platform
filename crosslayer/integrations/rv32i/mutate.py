"""Mutation generator for Verilog-2005 RTL: many small, single-site faults.

``generate`` lists every fault the operators in ``OPERATORS`` can plant in the
given regions of a source file; ``apply`` plants one. The result depends only
on the arguments, so a mutation id names the same fault for as long as the
source does not change. Every mutation keeps the file's line count.

The text is lexed the way a compiler would (comments, strings, attributes, and
preprocessor branches that are inactive under ``defines``), then walked by a
tolerant parser that knows just enough structure to tell an expression from a
declaration, a nonblocking assignment from a comparison, and a bit select from
a range. Only tokens written in the file itself are mutated, never what a
macro expands to nor the arguments of a macro call. Also left alone, because a
change there is not a logic fault: event controls, delays, part-selects,
declared ranges, replication counts, the headers of generate loops, and system
task calls (``$display`` and friends).
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import pairwise
from typing import Callable, Collection, NamedTuple, Sequence

OPERATORS: dict[str, str] = {
    "rel": "negate a comparison (== and !=, === and !==, < and >=, > and <=)",
    "logic": "swap && and ||",
    "bit": "swap binary & and |, or turn ^ into |",
    "arith": "swap binary + and -",
    "shift": "reverse a shift, or make an arithmetic right shift logical",
    "neg": "delete a unary ! or ~",
    "if_not": "negate the condition of an if",
    "if_false": "make the condition of an if constantly false",
    "sel_true": "make a conditional operator always select its first value",
    "sel_false": "make a conditional operator always select its second value",
    "const": "flip the least-significant bit of an integer literal",
    "index": "select the neighbouring bit in a constant bit-select",
    "drop": "delete a nonblocking assignment",
}
"""Operator name -> what it does. When two operators would produce the same
text, only the one listed first does."""

_BINARY = {
    "==": ("rel", "!="), "!=": ("rel", "=="), "===": ("rel", "!=="), "!==": ("rel", "==="),
    "<": ("rel", ">="), ">": ("rel", "<="), ">=": ("rel", "<"), "<=": ("rel", ">"),
    "&&": ("logic", "||"), "||": ("logic", "&&"),
    "&": ("bit", "|"), "|": ("bit", "&"), "^": ("bit", "|"),
    "+": ("arith", "-"), "-": ("arith", "+"),
    "<<": ("shift", ">>"), ">>": ("shift", "<<"), ">>>": ("shift", ">>"),
}

_TOKEN_RE = re.compile(
    r"""
      (?P<skip> \s+ | //[^\n]* | /\*.*?\*/ | \(\*(?!\s*\)).*?\*\) )
    | (?P<str> "(?:\\.|[^"\\\n])*" )
    | (?P<macro> `[A-Za-z_]\w* )
    | (?P<num> (?:\d[\d_]*[ \t]*)? ' [sS]?
        (?: [bB][ \t]*[01xXzZ?_]+ | [oO][ \t]*[0-7xXzZ?_]+ | [hH][ \t]*[\dA-Fa-fxXzZ?_]+
          | [dD][ \t]*(?:\d[\d_]*|[xXzZ?]_*) ) )
    | (?P<real> \d[\d_]*(?:\.\d[\d_]*(?:[eE][+-]?\d[\d_]*)?|[eE][+-]?\d[\d_]*) )
    | (?P<int> \d[\d_]* )
    | (?P<id> [A-Za-z_][\w$]* | \\\S+ )
    | (?P<sys> \$[\w$]+ )
    | (?P<op> <<< | >>> | === | !== | << | >> | <= | >= | == | != | && | \|\| | ~& | ~\| | ~\^ | \^~
        | \+: | -: | \*\* | -> | . )
    """,
    re.VERBOSE | re.DOTALL,
)
_NUMBER_RE = re.compile(r"(?:(.*'[sS]?)([bodhBODH])([ \t]*))?([0-9a-fA-FxXzZ?_]+)")
_DEFINE_RE = re.compile(r"[ \t]*([A-Za-z_]\w*)(?:\(([^)]*)\))?((?:\\\r?\n|//[^\n]*|/\*[\s\S]*?\*/|[^\n])*)")
_MACRO_NAME_RE = re.compile(r"\s*([A-Za-z_]\w*)?")
_REST_OF_LINE_RE = re.compile(r"(?:[^\n/]|/(?![/*]))*")

_CONDITIONALS = frozenset({"ifdef", "ifndef", "elsif", "else", "endif"})
_DIRECTIVES = frozenset({
    "include", "timescale", "default_nettype", "resetall", "celldefine", "endcelldefine", "line", "pragma",
    "unconnected_drive", "nounconnected_drive", "begin_keywords", "end_keywords",
})

_PARAMETERS = frozenset({"parameter", "localparam", "specparam", "defparam"})
_DECLARATIONS = _PARAMETERS | {
    "input", "output", "inout", "reg", "integer", "real", "realtime", "time", "event", "genvar", "wire", "tri",
    "tri0", "tri1", "triand", "trior", "trireg", "wand", "wor", "supply0", "supply1",
}
_LEFTOVERS = frozenset({
    "generate", "endgenerate", "endmodule", "endprimitive", "endfunction", "endtask", "end", "join", "else", "endcase",
    "default",
})
"""Keywords that open no construct where an item or a statement is expected."""
_OPAQUE_BLOCKS = {"specify": "endspecify", "table": "endtable"}
_CASES = frozenset({"case", "casex", "casez"})
_ITEMS = _DECLARATIONS | _LEFTOVERS | _CASES | _OPAQUE_BLOCKS.keys() | {
    "module", "macromodule", "primitive", "assign", "always", "initial", "function", "task", "begin", "if", "for",
}
_PAIRS = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = frozenset(_PAIRS.values())


@dataclass(frozen=True)
class Region:
    """A named stretch of one source file, from ``start`` up to but excluding ``end``.

    Both anchors must occur exactly once in the file.
    """

    file: str
    start: str
    end: str
    subsystem: str
    interface: str | None = None


@dataclass(frozen=True)
class Mutation:
    """One fault: replace ``original`` at ``offset`` with ``replacement``."""

    id: str
    operator: str
    file: str
    line: int
    column: int
    offset: int
    original: str
    replacement: str
    subsystem: str
    interface: str | None
    source_line: str

    @property
    def description(self) -> str:
        """One line, for example "pipeline6.v:222: `!=` -> `==` (rel)"."""
        edit = f"`{_brief(self.original)}` -> `{_brief(self.replacement)}`"
        return f"{self.file}:{self.line}: {edit} ({self.operator})"


class RegionError(ValueError):
    """A region's anchor is missing or not unique, or regions are reversed or overlap."""


class _Token(NamedTuple):
    kind: str
    """id, int, num (with a base), real, str, sys, macro (not expandable), or op."""
    text: str
    offset: int
    """-1 for a token out of a macro expansion: the file has nothing to edit there."""

    @property
    def is_operand(self) -> bool:
        """Whether an operator right after this token is binary."""
        return self.kind != "op" or self.text in _CLOSERS


def generate(file: str, text: str, regions: Sequence[Region], defines: Collection[str] = ()) -> list[Mutation]:
    """Every mutation inside the regions of ``file``, sorted by offset, then operator.

    ``defines`` are the compile-time macros, as ``NAME`` or ``NAME=VALUE``.
    """
    spans = _spans(file, text, regions)
    if not spans:
        return []
    starts = [start for start, _, _ in spans]
    newlines = [match.start() for match in re.finditer("\n", text)]
    lines = text.split("\n")
    order = list(OPERATORS)
    seen: set[tuple[int, str, str]] = set()
    ids: set[str] = set()
    result = []
    for site in sorted(_Walker(text, defines).sites(), key=lambda s: (order.index(s.operator), s.offset)):
        offset, end = site.offset, site.offset + len(site.original)
        index = bisect_right(starts, offset) - 1
        if index < 0 or end > spans[index][1]:
            continue
        edit = _minimal_edit(text, site)
        line = bisect_left(newlines, offset)
        column = offset - (newlines[line - 1] + 1 if line else 0)
        identity = f"{file}:{line + 1}:{column + 1}:{site.operator}"
        if edit in seen or identity in ids or edit[1:] == ("", ""):
            continue
        seen.add(edit)
        ids.add(identity)
        region = spans[index][2]
        result.append(Mutation(
            id=identity, operator=site.operator, file=file, line=line + 1, column=column + 1, offset=offset,
            original=site.original, replacement=site.replacement, subsystem=region.subsystem,
            interface=region.interface, source_line=lines[line].strip(),
        ))
    return sorted(result, key=lambda m: (m.offset, m.operator))


def apply(text: str, mutation: Mutation) -> str:
    """``text`` with the mutation planted."""
    end = mutation.offset + len(mutation.original)
    if text[mutation.offset:end] != mutation.original:
        raise ValueError(f"{mutation.id}: the text at offset {mutation.offset} is not {mutation.original!r}")
    return text[:mutation.offset] + mutation.replacement + text[end:]


def _brief(code: str) -> str:
    code = " ".join(code.split()) or " "
    return code if len(code) <= 60 else code[:57] + "..."


def _spans(file: str, text: str, regions: Sequence[Region]) -> list[tuple[int, int, Region]]:
    spans = []
    for region in regions:
        if region.file != file:
            continue
        start, end = _anchor(file, text, region.start), _anchor(file, text, region.end)
        if end <= start:
            raise RegionError(f"{file}: region end {region.end!r} is not after its start {region.start!r}")
        spans.append((start, end, region))
    spans.sort(key=lambda span: span[:2])
    for (_, end, first), (start, _, second) in pairwise(spans):
        if start < end:
            raise RegionError(f"{file}: region {second.start!r} overlaps region {first.start!r}")
    return spans


def _anchor(file: str, text: str, anchor: str) -> int:
    position = text.find(anchor)
    if position < 0:
        raise RegionError(f"{file}: region anchor {anchor!r} not found")
    if text.find(anchor, position + 1) >= 0:
        raise RegionError(f"{file}: region anchor {anchor!r} is not unique")
    return position


class _Site(NamedTuple):
    operator: str
    offset: int
    original: str
    replacement: str


def _minimal_edit(text: str, site: _Site) -> tuple[int, str, str]:
    """The smallest edit with the same effect; equal exactly when the resulting texts are."""
    _, offset, old, new = site
    while old and new and old[0] == new[0]:
        offset, old, new = offset + 1, old[1:], new[1:]
    while old and new and old[-1] == new[-1]:
        old, new = old[:-1], new[:-1]
    # A pure insertion or deletion reads the same wherever it can slide to: push it right.
    while new and not old and text[offset:offset + 1] == new[0]:
        offset, new = offset + 1, new[1:] + new[0]
    while old and not new and text[offset + len(old):offset + len(old) + 1] == old[0]:
        offset, old = offset + 1, old[1:] + old[0]
    return offset, old, new


def _flip_lsb(literal: str) -> str | None:
    """The literal with the LSB of its lowest known digit flipped, or None if it has none."""
    match = _NUMBER_RE.fullmatch(literal)
    if match is None:
        return None
    digits = match.start(4)
    for i in range(len(literal) - 1, digits - 1, -1):
        digit = literal[i]
        if digit not in "xXzZ?_":
            flipped = f"{int(digit, 16) ^ 1:x}"
            return literal[:i] + (flipped.upper() if digit.isupper() else flipped) + literal[i + 1:]
    return None


def _neighbour(literal: str) -> str | None:
    """The literal minus one (1 for 0), or None if its value is not a known integer."""
    match = _NUMBER_RE.fullmatch(literal)
    if match is None:
        return None
    prefix, base, space, digits = match.groups()
    digits = digits.replace("_", "")
    radix = {"b": 2, "o": 8, "d": 10, "h": 16}[(base or "d").lower()]
    try:
        value = int(digits, radix)
    except ValueError:
        return None
    value = value - 1 if value else 1
    if base is None:
        return str(value)
    changed = format(value, {2: "b", 8: "o", 10: "d", 16: "x"}[radix]).zfill(len(digits))
    return f"{prefix}{base}{space}{changed.upper() if digits.isupper() else changed}"


class _Source:
    """The active tokens of a file: conditionals resolved, macros expanded, comments and attributes gone."""

    def __init__(self, text: str, defines: Collection[str]) -> None:
        self.tokens: list[_Token] = []
        self.directives: list[int] = []
        """Offset of every directive, active or not; an edit must not swallow one."""
        self._macros: dict[str, tuple[list[str] | None, str]] = {}
        self._conditions: list[tuple[bool, bool]] = []
        """Per open conditional: whether its current branch is active, whether later ones are dead."""
        self._expanding: list[str] = []
        for define in defines:
            name, has_value, value = define.partition("=")
            self._macros[name] = (None, value if has_value else "1")
        self._lex(text)

    @property
    def _active(self) -> bool:
        return not self._conditions or self._conditions[-1][0]

    def _lex(self, text: str) -> None:
        pos = 0
        while (match := _TOKEN_RE.match(text, pos)) is not None:
            start, pos = pos, match.end()
            kind, lexeme = match.lastgroup or "", match.group()
            if kind == "macro":
                pos = self._backtick(lexeme[1:], text, start, pos)
            elif kind != "skip":
                self._add(kind, lexeme, start)

    def _add(self, kind: str, lexeme: str, start: int) -> None:
        if self._active:
            self.tokens.append(_Token(kind, lexeme, -1 if self._expanding else start))

    def _backtick(self, name: str, text: str, start: int, pos: int) -> int:
        """Handle a directive or macro use; returns where lexing resumes."""
        directive = name in _CONDITIONALS or name in _DIRECTIVES or name in ("define", "undef")
        if directive and not self._expanding:
            self.directives.append(start)
            return self._directive(name, text, pos)
        return self._expand(name, text, start, pos) if self._active else pos

    def _directive(self, name: str, text: str, pos: int) -> int:
        if name in _CONDITIONALS:
            if name in ("else", "endif"):
                self._conditional(name, "")
                return pos
            match = _MACRO_NAME_RE.match(text, pos)
            assert match is not None
            self._conditional(name, match.group(1) or "")
            return match.end()
        if name == "define":
            match = _DEFINE_RE.match(text, pos)
            if match is None:
                return pos
            if self._active:
                macro, params, body = match.groups()
                names = None if params is None else [param.strip() for param in params.split(",")]
                self._macros[macro] = (names, re.sub(r"\\\r?\n", "\n", body))
            return match.end()
        if name == "undef":
            match = _MACRO_NAME_RE.match(text, pos)
            assert match is not None
            if self._active:
                self._macros.pop(match.group(1) or "", None)
            return match.end()
        match = _REST_OF_LINE_RE.match(text, pos)
        assert match is not None
        return match.end()

    def _conditional(self, name: str, macro: str) -> None:
        if name in ("ifdef", "ifndef"):
            taken = self._active and (macro in self._macros) == (name == "ifdef")
            self._conditions.append((taken, taken or not self._active))
        elif self._conditions:
            _, done = self._conditions.pop()
            if name != "endif":
                taken = not done and (name == "else" or macro in self._macros)
                self._conditions.append((taken, done or taken))

    def _expand(self, name: str, text: str, start: int, pos: int) -> int:
        params, body = self._macros.get(name, (None, None))
        if body is None or name in self._expanding:
            # Not defined in this file or on the command line (perhaps in an include): an opaque operand.
            self._add("macro", "`" + name, start)
            return self._arguments(text, pos)[1] if text[pos:pos + 1] == "(" else pos
        if params is not None:
            arguments, pos = self._arguments(text, pos)
            values = dict(zip(params, arguments))
            body = re.sub(r"\\\S+|[A-Za-z_][\w$]*", lambda m: values.get(m.group(), m.group()), body)
        self._expanding.append(name)
        self._lex(body)
        self._expanding.pop()
        return pos

    @staticmethod
    def _arguments(text: str, pos: int) -> tuple[list[str], int]:
        """The arguments of a macro call whose name ends at ``pos``, and where the call ends."""
        arguments: list[str] = []
        current, depth, begin = "", 0, pos
        while (match := _TOKEN_RE.match(text, pos)) is not None:
            lexeme, pos = match.group(), match.end()
            if depth == 0 and lexeme != "(":
                if match.lastgroup == "skip":
                    continue
                return [], begin  # no argument list after all
            if lexeme in _PAIRS:
                depth += 1
            elif lexeme in _CLOSERS:
                depth -= 1
                if depth == 0:
                    return [*arguments, current.strip()], pos
            elif lexeme == "," and depth == 1:
                arguments.append(current.strip())
                current = ""
                continue
            if depth > 1 or lexeme != "(":
                current += lexeme
        return [], begin


class _Walker:
    """Walks a file's structure and collects the mutation sites in its expressions and statements.

    Every method that takes a token index and returns one consumes a construct
    and returns the index just after it, always making progress.
    """

    def __init__(self, text: str, defines: Collection[str]) -> None:
        source = _Source(text, defines)
        self._source_text = text
        self._tokens = source.tokens
        self._directives = source.directives
        self._count = len(self._tokens)
        self._sites: list[_Site] = []
        self._closer: dict[int, int] = {}
        open_brackets: list[int] = []
        for i, token in enumerate(self._tokens):
            if token.kind == "op" and token.text in _PAIRS:
                open_brackets.append(i)
            elif token.kind == "op" and token.text in _CLOSERS and open_brackets:
                self._closer[open_brackets.pop()] = i

    def sites(self) -> list[_Site]:
        i = 0
        while i < self._count:
            i = self._item(i)
        return self._sites

    # -- tokens ------------------------------------------------------------

    def _text(self, i: int) -> str:
        return self._tokens[i].text if i < self._count else ""

    def _kind(self, i: int) -> str:
        return self._tokens[i].kind if i < self._count else ""

    def _close(self, i: int) -> int:
        """Index of the bracket that closes the one at ``i``."""
        return self._closer.get(i, self._count)

    def _find(self, i: int, end: int, *stops: str) -> int:
        """The first token in ``[i, end)`` outside brackets with one of these texts, or ``end``."""
        while i < end and self._text(i) not in stops:
            i = self._close(i) + 1 if self._text(i) in _PAIRS else i + 1
        return min(i, end)

    def _skip_past(self, i: int, stop: str) -> int:
        return self._find(i, self._count, stop) + 1

    def _delay(self, i: int) -> int:
        """Skip ``#delay`` or ``@event`` at ``i``, if there is one."""
        if self._text(i) not in ("#", "@"):
            return i
        if self._text(i + 1) == "(":
            return self._close(i + 1) + 1
        i += 2
        while self._text(i) == ".":
            i += 2
        return i

    def _emit(self, operator: str, first: int, last: int, replacement: str | None) -> None:
        """Record a mutation that replaces tokens ``first`` to ``last``, both included."""
        begin, final = self._tokens[first], self._tokens[last]
        if replacement is None or begin.offset < 0 or final.offset < 0:
            return
        end = final.offset + len(final.text)
        self._sites.append(_Site(operator, begin.offset, self._source_text[begin.offset:end], replacement))

    def _emit_blank(self, operator: str, first: int, last: int, head: str, tail: str = "") -> None:
        """Like ``_emit``, keeping the line breaks; not if a directive is in the way."""
        begin, final = self._tokens[first].offset, self._tokens[last].offset
        if begin >= 0 and final >= 0 and bisect_left(self._directives, begin) == bisect_left(self._directives, final):
            newlines = self._source_text.count("\n", begin, final) - head.count("\n")
            self._emit(operator, first, last, head + "\n" * newlines + tail)

    # -- module items ------------------------------------------------------

    def _item(self, i: int) -> int:
        text, kind = self._text(i), self._kind(i)
        if text in ("module", "macromodule", "primitive"):
            i += 2
            if self._text(i) == "#":
                self._declarators(i + 2, self._close(i + 1), const=False)
                i = self._close(i + 1) + 1
            return self._skip_past(i, ";")
        if text in _OPAQUE_BLOCKS:
            return self._skip_past(i, _OPAQUE_BLOCKS[text])
        if text in _DECLARATIONS:
            return self._declaration(i)
        if text == "assign":
            return self._assign(i)
        if text in ("always", "initial"):
            return self._statement(i + 1)
        if text in ("function", "task"):
            return self._subroutine(i)
        if text == "begin":
            i += 3 if self._text(i + 1) == ":" else 1
            while i < self._count and self._text(i) != "end":
                i = self._item(i)
            return i + 1
        if text == "if":
            return self._if(i, self._item)
        if text in _CASES:
            return self._case(i, self._item)
        if text == "for":
            return self._item(self._close(i + 1) + 1)
        if kind not in ("id", "macro") or text in _LEFTOVERS or (kind == "macro" and self._text(i + 1) in _ITEMS):
            return i + 1
        return self._instance(i)

    def _declaration(self, i: int) -> int:
        end = self._find(i, self._count, ";")
        self._declarators(i, end, const=self._text(i) not in _PARAMETERS)
        return end + 1

    def _declarators(self, i: int, end: int, const: bool) -> None:
        """Walk the initializers of a declaration, and nothing else in it."""
        while i < end:
            if self._text(i) == "#":
                i = self._delay(i)
            elif self._text(i) in _PAIRS:
                i = self._close(i) + 1
            elif self._text(i) == "=":
                stop = self._find(i + 1, end, ",")
                self._expression(i + 1, stop, const)
                i = stop
            else:
                i += 1

    def _assign(self, i: int) -> int:
        """A continuous or procedural ``assign``, or a ``force``."""
        i += 1
        if self._text(i) == "(":
            i = self._close(i) + 1  # drive strength
        i = self._delay(i)
        end = self._find(i, self._count, ";")
        self._expression(i, end)
        return end + 1

    def _instance(self, i: int) -> int:
        end = self._find(i, self._count, ";")
        const = True
        while i < end:
            text = self._text(i)
            if text == "#":
                if self._text(i + 1) == "(":
                    self._connections(i + 2, self._close(i + 1), const=False)
                i = self._delay(i)
            elif text == "(":
                self._connections(i + 1, min(self._close(i), end), const)
                i = self._close(i) + 1
            elif text in _PAIRS:
                i = self._close(i) + 1
            else:
                i += 1
        return end + 1

    def _connections(self, i: int, end: int, const: bool) -> None:
        while i < end:
            stop = self._find(i, end, ",")
            if self._text(i) == ".":
                i += 2
                stop = self._find(i, end, ",")
            self._expression(i, stop, const)
            i = stop + 1

    def _subroutine(self, i: int) -> int:
        end = "end" + self._text(i)
        i = self._skip_past(i, ";")
        while i < self._count and self._text(i) != end:
            i = self._statement(i)
        return i + 1

    # -- statements --------------------------------------------------------

    def _statement(self, i: int) -> int:
        text, kind = self._text(i), self._kind(i)
        if text in ("begin", "fork"):
            end = "end" if text == "begin" else "join"
            i += 3 if self._text(i + 1) == ":" else 1
            while i < self._count and self._text(i) != end:
                i = self._statement(i)
            return i + 1
        if text in _LEFTOVERS:
            return i + 1
        if text in _DECLARATIONS:
            return self._declaration(i)
        if text == "if":
            return self._if(i, self._statement)
        if text in _CASES:
            return self._case(i, self._statement)
        if text in ("for", "while", "repeat", "wait"):
            self._expression(i + 2, self._close(i + 1))
            return self._statement(self._close(i + 1) + 1)
        if text == "forever":
            return self._statement(i + 1)
        if text in ("#", "@"):
            return self._statement(self._delay(i))
        if text in ("assign", "force"):
            return self._assign(i)
        if kind == "sys" or text in ("->", "disable", "deassign", "release"):
            return self._skip_past(i, ";")
        if kind == "macro" and self._kind(i + 1) not in ("op", ""):
            return i + 1  # an unknown macro that stands for whole statements
        if kind in ("id", "macro") or text == "{":
            return self._assignment(i)
        return i + 1

    def _assignment(self, i: int) -> int:
        """``target = value;``, ``target <= value;``, or a task call."""
        end = self._find(i, self._count, ";")
        operator = self._find(i, end, "=", "<=")
        self._expression(i, operator)
        if operator < end:
            value = operator + 1
            if self._text(value) == "repeat":
                value = self._close(value + 1) + 1
            self._expression(self._delay(value), end)
            if self._text(operator) == "<=" and end < self._count:
                self._emit_blank("drop", i, end, ";")
        return end + 1

    def _if(self, i: int, body: Callable[[int], int]) -> int:
        opened, closed = i + 1, self._close(i + 1)
        if self._text(opened) != "(" or closed >= self._count:
            return i + 1
        self._expression(opened + 1, closed)
        begin, inner, outer = (self._tokens[k].offset for k in (i, opened, closed))
        if min(begin, inner, outer) >= 0:
            head, condition = self._source_text[begin:inner + 1], self._source_text[inner + 1:outer]
            self._emit("if_not", i, closed, f"{head}!({condition}))")
            self._emit_blank("if_false", i, closed, head + "1'b0", ")")
        i = body(closed + 1)
        return body(i + 1) if self._text(i) == "else" else i

    def _case(self, i: int, body: Callable[[int], int]) -> int:
        self._expression(i + 2, self._close(i + 1))
        i = self._close(i + 1) + 1
        while i < self._count and self._text(i) != "endcase":
            if self._text(i) == "default":
                i += 2 if self._text(i + 1) == ":" else 1
            else:
                colon = self._label_end(i)
                self._expression(i, colon)
                i = colon + 1
            i = body(i)
        return i + 1

    def _label_end(self, i: int) -> int:
        """The colon after a case label, past those of any conditional operators in it."""
        nested = 0
        while i < self._count:
            i = self._find(i, self._count, "?", ":")
            if self._text(i) == "?":
                nested += 1
            elif nested == 0:
                break
            else:
                nested -= 1
            i += 1
        return i

    # -- expressions -------------------------------------------------------

    def _expression(self, i: int, end: int, const: bool = True) -> None:
        """Collect the sites in an expression, or a list of them, at tokens ``[i, end)``.

        An assignment's target, or a whole ``for`` header, can be walked as one too.
        """
        end = min(end, self._count)
        first = i  # of the operand that a conditional operator at this point would test
        previous: _Token | None = None
        while i < end:
            token, text = self._tokens[i], self._tokens[i].text
            last = i
            if text in _PAIRS:
                last = min(self._close(i), end)
                if text == "[":
                    self._select(i, last, const)
                elif text == "{":
                    self._concatenation(i, last, const)
                else:
                    self._expression(i + 1, last, const)
            elif token.kind in ("int", "num"):
                if const:
                    self._emit("const", i, i, _flip_lsb(text))
            elif token.kind != "op":
                pass
            elif text == "?":
                self._emit("sel_true", i, i, "|| 1'b1 ?")
                self._select_false(first, i)
                first = i + 1
            elif text in (":", ",", ";", "="):
                first = i + 1
            elif previous is not None and previous.is_operand:
                if text in _BINARY:
                    operator, replacement = _BINARY[text]
                    self._emit(operator, i, i, replacement)
            elif text in ("!", "~"):
                self._emit("neg", i, i, " ")
            previous = self._tokens[last] if last < end else None
            i = last + 1

    def _select_false(self, first: int, i: int) -> None:
        """Make the conditional operator at ``i`` false. && binds tighter than ||, so a condition with || needs
        parentheses."""
        if self._find(first, i, "||") == i:
            self._emit("sel_false", i, i, "&& 1'b0 ?")
            return
        begin, question = self._tokens[first].offset, self._tokens[i].offset
        if begin >= 0 and question >= 0:
            self._emit("sel_false", first, i, f"({self._source_text[begin:question]}) && 1'b0 ?")

    def _concatenation(self, i: int, end: int, const: bool) -> None:
        inner = self._find(i + 1, end, "{")
        if i + 1 < inner < end and self._tokens[inner - 1].is_operand:
            self._expression(inner + 1, self._close(inner), const)  # {count{...}}: the count is left alone
        else:
            self._expression(i + 1, end, const)

    def _select(self, i: int, end: int, const: bool) -> None:
        if end == i + 2 and end < self._count and self._kind(i + 1) in ("int", "num"):
            changed = _neighbour(self._text(i + 1))
            begin, literal, close = (self._tokens[k].offset for k in (i, i + 1, end))
            if changed is not None and min(begin, literal, close) >= 0:
                after = literal + len(self._text(i + 1))
                self._emit("index", i, end, self._source_text[begin:literal] + changed
                           + self._source_text[after:close + 1])
        elif not self._is_range(i + 1, end):
            self._expression(i + 1, end, const)

    def _is_range(self, i: int, end: int) -> bool:
        nested = 0
        while i < end:
            i = self._find(i, end, "?", ":", "+:", "-:")
            if i < end:
                if self._text(i) != "?" and nested == 0:
                    return True
                nested += 1 if self._text(i) == "?" else -1
            i += 1
        return False
