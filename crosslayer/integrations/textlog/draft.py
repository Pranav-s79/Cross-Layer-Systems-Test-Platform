"""Draft a log profile from a sample log, for ``crosslayer new profile``.

Finds the timestamp, replaces the parts of each line that vary by typed groups, and
writes one rule for each kind of line that is left. The draft reads the sample
as it is; names, units and which numbers are ids are guesses that a person has to check.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

import yaml

from crosslayer.core.errors import ConfigError
from crosslayer.integrations.textlog.adapter import _ANSI_RE

MAX_LINES = 50_000
MAX_RULES = 100
_DIRECTIVES = {"%Y": r"\d{4}", "%m": r"\d{1,2}", "%d": r"\d{1,2}", "%b": "[A-Z][a-z]{2}", "%H": r"\d{2}", "%M": r"\d{2}", "%S": r"\d{2}",
               "%f": r"\d{1,9}", "%z": r"(?:Z|[+-]\d{2}:?\d{2})"}
_FORMATS = [f"{date}{sep}%H:%M:%S{fraction}{zone}"
            for date, seps in (("%Y-%m-%d", "T "), ("%Y/%m/%d", " "), ("%d/%b/%Y", ": "), ("%d.%m.%Y", " "), ("%b %d", " "), ("%m/%d", " "), ("%m-%d", " "))
            for sep in seps for fraction in (".%f", ",%f", "") for zone in ("%z", " %z", "")]
_LEVELS = {"TRACE": "debug", "DEBUG": "debug", "INFO": "info", "NOTICE": "info", "WARN": "warning", "WARNING": "warning", "ERR": "error",
           "ERROR": "error", "CRIT": "critical", "CRITICAL": "critical", "FATAL": "critical"}
_ID_NAMES = re.compile(r"(^|_)(id|req|request|seq|session|packet|conn|txn|trace|span|imsi|supi)$")
_VALUE = r"0x[0-9A-Fa-f]+|[-+]?\d+(?:\.\d+)?"
_TOKEN_RE = re.compile(
    rf"(?P<key>[A-Za-z_][\w.-]*)(?P<eq>=|: ?)(?P<quoted>\"[^\"]*\")"
    rf"|(?P<key2>[A-Za-z_][\w.-]*)=(?P<value>[^\s,;\]\)]+)"
    rf"|(?P<address>\b\d{{1,3}}(?:\.\d{{1,3}}){{3}}(?::\d+)?\b)"
    rf"|(?P<uuid>\b[0-9a-f]{{8}}-(?:[0-9a-f]{{4}}-){{3}}[0-9a-f]{{12}}\b)"
    rf"|(?P<number>(?<![\w.])(?:{_VALUE})(?![\w.]*[A-Za-z_]\w*\.)(?=\D|$))")


@dataclass
class Draft:
    text: str
    lines: int
    matched: int
    rules: int
    needs: tuple[str, ...]
    """What the profile does not know and a source has to say."""


def _pattern(format: str) -> str:
    parts = re.split(r"(%[a-zA-Z])", format)
    return "".join(_DIRECTIVES[p] if p in _DIRECTIVES else r"\s+" if p == " " else re.escape(p) for p in parts if p)


def _timestamp(lines: list[str]) -> tuple[str, re.Pattern[str]]:
    """The first format that finds a time in the most lines, near the start of each."""
    sample, best = lines[:500], (0, "", re.compile(""))
    for format in _FORMATS:
        pattern = re.compile(rf"^(?P<head>\D{{0,8}}?)(?P<ts>{_pattern(format)})(?![\d.,]*\d)")
        hits = sum(pattern.match(line) is not None for line in sample)
        if hits > best[0]:
            best = (hits, format, pattern)
    if best[0] * 2 < len(sample):
        raise ConfigError("no timestamp that a profile can read (date and time) at the start of most lines", location="new profile")
    return best[1], best[2]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _template(rest: str) -> tuple[tuple[str, ...], list[tuple[str, str]]]:
    """The line's constant parts, and between them (name or "", text) of what varies."""
    constants, values, at = [], [], 0
    for m in _TOKEN_RE.finditer(rest):
        group = next(g for g in ("quoted", "value", "address", "uuid", "number") if m[g] is not None)
        constants.append(rest[at:m.start(group)])
        values.append((_slug(m["key"] or m["key2"] or {"address": "address", "uuid": "uuid"}.get(group, "")), m[group]))
        at = m.end(group)
    return (*constants, rest[at:]), values


def _type(texts: Iterable[str]) -> tuple[str, str]:
    """The type and the regular expression that fit every text."""
    texts = list(texts)
    for kind, expression in (("int", r"[-+]?\d+"), ("hex", "0x[0-9A-Fa-f]+"), ("float", r"[-+]?\d+(?:\.\d+)?")):
        if all(re.fullmatch(expression, t) for t in texts):
            return kind, expression
    return ("str", r"\"[^\"]*\"") if all(t[0] == t[-1] == '"' and len(t) > 1 for t in texts) else ("str", r"[^\s,;\]\)]+")


def _constant(text: str) -> str:
    return r"\s+".join(re.escape(part) for part in re.split(r"\s+", text))


def _unique(name: str, used: set[str]) -> str:
    candidate, n = name, 2
    while candidate in used:
        candidate, n = f"{name}_{n}", n + 1
    used.add(candidate)
    return candidate


def draft(name: str, raw: Iterable[str], source: str) -> Draft:
    """A profile called ``name`` for the log lines ``raw``, which came from ``source``."""
    lines = [text for text in (_ANSI_RE.sub("", line).rstrip("\r\n") for line, _ in zip(raw, range(MAX_LINES))) if text.strip()]
    if not lines:
        raise ConfigError("the log has no lines", location=source)
    format, stamp = _timestamp(lines)
    kinds: dict[tuple[str, tuple[str, ...], tuple[str, ...]], list[list[str]]] = defaultdict(list)
    for line in lines:
        if m := stamp.match(line):
            constants, values = _template(line[m.end():])
            kinds[m["head"], constants, tuple(n for n, _ in values)].append([v for _, v in values])
    rules: list[dict[str, Any]] = []
    names: set[str] = set()
    matched = 0
    for (head, constants, keys), rows in sorted(kinds.items(), key=lambda kind: -len(kind[1]))[:MAX_RULES]:
        matched += len(rows)
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9_]+", " ".join(constants))]
        level = next((_LEVELS[w.upper()] for w in words if w.upper() in _LEVELS), None)
        spoken = [w for w in words if w.upper() not in _LEVELS and _slug(w) not in keys]
        rule_name = _unique(re.sub(r"^(?=\d)", "line_", _slug("_".join(spoken[:4])))[:48].strip("_") or "line", names)
        expression, groups = rf"^{_constant(head)}(?P<ts>{_pattern(format)})", {"ts"}
        attributes: dict[str, Any] = {}
        correlation: dict[str, Any] = {}
        for i, key in enumerate(keys):
            kind, value = _type(row[i] for row in rows)
            group = _unique(re.sub(r"^(?=\d)|^$", "value", key), groups)
            expression += f"{_constant(constants[i])}(?P<{group}>{value})"
            field = group if kind == "str" else {"group": group, "type": kind}
            if _ID_NAMES.search(key) and kind in ("str", "int", "hex"):
                correlation[group] = field
            else:
                attributes[f"{_slug(name)}.{group}"] = field
        rule: dict[str, Any] = {"name": rule_name, "description": f"{len(rows)} line(s) of the sample",
                                "match": f"{expression}{_constant(constants[-1])}$", "event_type": f"{_slug(name)}.{rule_name}"}
        rules.append(rule | ({"severity": level} if level and level != "info" else {})
                     | ({"attributes": attributes} if attributes else {}) | ({"correlation": correlation} if correlation else {}))
    needs = tuple(n for n, missing in (("utc_offset", "%z" not in format), ("year", "%Y" not in format)) if missing)
    document = {"schema_version": 1, "name": name, "description": f"Drafted from {source}; check the names, the units and which values are ids.",
                "source_system": name, "subsystem": _slug(name), "timestamp": {"group": "ts", "format": format},
                "clock": {"source": "unknown"}, "unmatched": "diagnostic", "rules": rules}
    text = yaml.safe_dump(document, sort_keys=False, width=1000, allow_unicode=True)
    return Draft(text, len(lines), matched, len(rules), needs)


def why_unmatched(profile: Any, lines: Iterable[str], limit: int = 5) -> tuple[int, list[str]]:
    """How many lines no rule matches, and the most frequent of them with their digits blanked."""
    left = Counter(re.sub(r"\d", "0", text)[:160] for text in (_ANSI_RE.sub("", line).rstrip("\r\n") for line, _ in zip(lines, range(MAX_LINES)))
                   if text.strip() and profile.match(text) is None)
    return sum(left.values()), [text for text, _ in left.most_common(limit)]
