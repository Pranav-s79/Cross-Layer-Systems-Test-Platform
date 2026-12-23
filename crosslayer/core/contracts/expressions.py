"""A small, safe expression language for contract rules.

Contracts need predicates such as::

    curr.attributes["rtl.pc"] == (prev.attributes["rtl.pc"] + 4) & 0xFFFFFFFF
    e.attributes["pipeline.crc_rx"] == e.attributes["pipeline.crc_calc"]

Python's ``eval`` would run arbitrary code from a YAML file, so instead the
expression is parsed with ``ast`` and checked against a whitelist when the
contract is *loaded*, so a bad contract fails before any experiment runs.
It is compiled to closures at the same time, once, and only those run per event.

Allowed: literals, names bound by the rule (``e``, ``prev``, ``curr``), event
field access, subscripts, arithmetic/bitwise/comparison/boolean operators,
conditional expressions, and the functions ``abs``, ``min``, ``max``, ``len``,
``int``, ``float``, ``round``.

A missing attribute or correlation id raises ``MissingEvidence``, which rules
report as *unresolved* rather than as a failure.
"""

from __future__ import annotations

import ast
import operator
from functools import partial
from typing import Any, Callable, Iterable, Mapping

from crosslayer.core.errors import CrossLayerError, ExpressionError, MissingEvidence
from crosslayer.core.telemetry.events import NormalizedEvent

EVENT_FIELDS = frozenset(
    {
        "event_id",
        "source_system",
        "subsystem",
        "timestamp_ns",
        "event_type",
        "severity",
        "correlation_ids",
        "attributes",
        "raw_artifact_ref",
    }
)

SAFE_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "min": min,
    "max": max,
    "len": len,
    "int": int,
    "float": float,
    "round": round,
}

_BINOPS: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
    ast.BitXor: operator.xor,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
}

_UNARYOPS: dict[type, Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
    ast.Invert: operator.invert,
}

_CMPOPS: dict[type, Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}

_ALLOWED_NODES: tuple[type, ...] = (
    ast.Expression,
    ast.BoolOp, ast.And, ast.Or,
    ast.BinOp, ast.UnaryOp, ast.Compare, ast.IfExp,
    ast.Call, ast.Constant, ast.Name, ast.Load,
    ast.Attribute, ast.Subscript, ast.Tuple, ast.List,
    *_BINOPS, *_UNARYOPS, *_CMPOPS,
)

_Context = Mapping[str, Any]
_Code = Callable[[_Context], Any]

_MAX_SHIFT = 256  # stops `1 << 10**9` from allocating gigabytes


class ExpressionRuntimeError(CrossLayerError):
    """The expression is well-formed but failed on real data (type error,
    division by zero). This indicates a contract bug, so it is an ERROR."""


class Expression:
    def __init__(self, source: str, names: Iterable[str], *, location: str | None = None) -> None:
        if not isinstance(source, str) or not source.strip():
            raise ExpressionError("expression must be a non-empty string", location=location)
        self.source = source
        self.names = frozenset(names)
        self._location = location
        try:
            tree = ast.parse(source.strip(), mode="eval")
        except SyntaxError as exc:
            raise ExpressionError(f"syntax error in {source!r}: {exc.msg}", location=location) from None
        self._validate(tree)
        self._body = tree.body
        self._run = self._compile(tree.body)

    def __reduce__(self) -> tuple[Any, ...]:
        return partial(Expression, self.source, self.names, location=self._location), ()  # closures do not pickle

    def __repr__(self) -> str:
        return f"Expression({self.source!r})"

    def references(self) -> set[tuple[str, str]]:
        """Constant keys the expression reads, as ``(field, key)`` pairs.

        ``e.attributes["rtl.pc"]`` gives ``("attributes", "rtl.pc")`` and
        ``prev.correlation_ids["ue"]`` gives ``("correlation_ids", "ue")``.
        Used by the linter to check keys against an adapter's event catalog.
        """
        refs: set[tuple[str, str]] = set()
        for node in ast.walk(self._body):
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr in ("attributes", "correlation_ids")
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
            ):
                refs.add((node.value.attr, node.slice.value))
        return refs

    # -- static validation -------------------------------------------------

    def _fail(self, message: str) -> None:
        raise ExpressionError(f"{message} in {self.source!r}", location=self._location)

    def _validate(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            if not isinstance(node, _ALLOWED_NODES):
                self._fail(f"'{type(node).__name__}' is not allowed")
            if isinstance(node, ast.Name):
                if node.id not in self.names and node.id not in SAFE_FUNCTIONS:
                    allowed = ", ".join(sorted(self.names)) or "(none)"
                    self._fail(f"unknown name '{node.id}' (available: {allowed})")
            elif isinstance(node, ast.Attribute):
                if node.attr not in EVENT_FIELDS:
                    self._fail(f"unknown event field '.{node.attr}'")
            elif isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in SAFE_FUNCTIONS:
                    self._fail("only abs/min/max/len/int/float/round may be called")
                if node.keywords:
                    self._fail("keyword arguments are not allowed")
                if any(isinstance(arg, ast.Starred) for arg in node.args):
                    self._fail("star arguments are not allowed")
            elif isinstance(node, ast.Constant):
                if not isinstance(node.value, (int, float, str, bool, type(None))):
                    self._fail(f"constant {node.value!r} is not allowed")

    # -- evaluation ----------------------------------------------------------

    def evaluate(self, **context: Any) -> Any:
        missing = self.names - context.keys()
        if missing:
            raise ExpressionRuntimeError(f"{self.source!r}: unbound names {sorted(missing)}")
        try:
            return self._run(context)
        except (MissingEvidence, ExpressionRuntimeError):
            raise
        except (TypeError, ValueError, ZeroDivisionError, OverflowError) as exc:
            raise ExpressionRuntimeError(f"{self.source!r}: {type(exc).__name__}: {exc}") from exc

    def _compile(self, node: ast.AST) -> _Code:
        """The node as a closure over its compiled children, so that evaluating
        an event does not inspect the tree again."""
        if isinstance(node, ast.Constant):
            value = node.value
            return lambda ctx: value
        if isinstance(node, ast.Name):
            name = node.id
            if name in self.names:
                return lambda ctx: ctx[name]
            function = SAFE_FUNCTIONS[name]
            return lambda ctx: function
        if isinstance(node, ast.Attribute):
            return self._compile_field(self._compile(node.value), node.attr)
        if isinstance(node, ast.Subscript):
            return self._compile_subscript(self._compile(node.value), self._compile(node.slice))
        if isinstance(node, ast.BoolOp):
            parts = [self._compile(value) for value in node.values]
            decided_by = isinstance(node.op, ast.Or)

            def bool_op(ctx: _Context) -> Any:
                result: Any = None
                for part in parts:
                    result = part(ctx)
                    if bool(result) is decided_by:
                        break
                return result

            return bool_op
        if isinstance(node, ast.BinOp):
            return self._compile_binary(node.op, self._compile(node.left), self._compile(node.right))
        if isinstance(node, ast.UnaryOp):
            unary, operand = _UNARYOPS[type(node.op)], self._compile(node.operand)
            return lambda ctx: unary(operand(ctx))
        if isinstance(node, ast.Compare):
            first = self._compile(node.left)
            steps = [(_CMPOPS[type(op)], self._compile(c)) for op, c in zip(node.ops, node.comparators)]

            def compare(ctx: _Context) -> bool:
                left = first(ctx)
                for holds, comparator in steps:
                    right = comparator(ctx)
                    if not holds(left, right):
                        return False
                    left = right
                return True

            return compare
        if isinstance(node, ast.IfExp):
            test, body, orelse = self._compile(node.test), self._compile(node.body), self._compile(node.orelse)
            return lambda ctx: body(ctx) if test(ctx) else orelse(ctx)
        if isinstance(node, ast.Call):
            func = SAFE_FUNCTIONS[node.func.id]  # type: ignore[attr-defined]
            args = [self._compile(arg) for arg in node.args]
            return lambda ctx: func(*[arg(ctx) for arg in args])
        if isinstance(node, (ast.Tuple, ast.List)):
            elements = [self._compile(elt) for elt in node.elts]
            return lambda ctx: tuple([element(ctx) for element in elements])
        raise ExpressionError(f"unsupported node {type(node).__name__} in {self.source!r}", location=self._location)

    def _compile_field(self, target: _Code, field: str) -> _Code:
        def read(ctx: _Context) -> Any:
            event = target(ctx)
            if not isinstance(event, NormalizedEvent):
                raise ExpressionRuntimeError(f"{self.source!r}: '.{field}' can only be used on an event")
            return getattr(event, field)

        return read

    def _compile_subscript(self, container: _Code, index: _Code) -> _Code:
        def subscript(ctx: _Context) -> Any:
            values, key = container(ctx), index(ctx)
            try:
                return values[key]
            except (KeyError, IndexError):
                raise MissingEvidence(f"{self.source!r}: {key!r} was not observed") from None

        return subscript

    def _compile_binary(self, op: ast.operator, left: _Code, right: _Code) -> _Code:
        apply = _BINOPS[type(op)]
        if isinstance(op, ast.Mult):
            def multiply(ctx: _Context) -> Any:
                a, b = left(ctx), right(ctx)
                if isinstance(a, (str, list, tuple)) or isinstance(b, (str, list, tuple)):
                    raise ExpressionRuntimeError(f"{self.source!r}: sequence repetition is not allowed")
                return a * b

            return multiply
        if isinstance(op, ast.LShift):
            def shift(ctx: _Context) -> Any:
                a, b = left(ctx), right(ctx)
                if isinstance(b, int) and b > _MAX_SHIFT:
                    raise ExpressionRuntimeError(f"{self.source!r}: shift amount {b} too large")
                return a << b

            return shift
        return lambda ctx: apply(left(ctx), right(ctx))
