"""JSON Schemas for CrossLayer's YAML files, for editor validation and autocomplete.

The Python loaders remain authoritative: they also check things a schema
cannot express (expression safety, ``min <= max``, cross-references between
contracts and cases). The schemas are kept *no stricter* than the loaders, so
an editor never flags a file that CrossLayer would accept;
``tests/core/test_schemas.py`` enforces this on every YAML file in the repository.

Regenerate the checked-in copies with ``crosslayer schema --write schemas/``.
"""

from __future__ import annotations

from typing import Any, Callable

BASE_URL = "https://raw.githubusercontent.com/Pranav-s79/Cross-Layer-Systems-Test-Platform/main/schemas"
DIALECT = "https://json-schema.org/draft/2020-12/schema"

_STR = {"type": "string", "minLength": 1}
_STR_OR_LIST = {"oneOf": [_STR, {"type": "array", "items": _STR, "minItems": 1}]}
_NON_NEG_INT = {"type": "integer", "minimum": 0}
_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]*(\.[a-z0-9_-]+)*$"}
_OPT_TEXT = {"type": ["string", "null"]}

_SELECTOR = {
    "type": "object",
    "description": "Conjunction of filters over normalized events.",
    "additionalProperties": False,
    "minProperties": 1,
    "properties": {
        "event_type": {**_STR_OR_LIST, "description": "Event type or shell pattern, e.g. packet.*"},
        "subsystem": {**_STR_OR_LIST, "description": "Subsystem name or shell pattern"},
        "source_system": _STR_OR_LIST,
        "severity": _STR_OR_LIST,
        "attributes": {"type": "object", "minProperties": 1, "description": "Exact-match attribute filters"},
        "where": {**_STR, "description": "Expression over the event `e`"},
    },
}
_SELECTORS = {"oneOf": [{"$ref": "#/$defs/selector"},
                        {"type": "array", "items": {"$ref": "#/$defs/selector"}, "minItems": 1}]}


def _rule(kind: str, required: list[str], properties: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", *required],
        "properties": {"kind": {"const": kind}, **properties},
        **extra,
    }


_RULES = [
    _rule("count", ["select"],
          {"select": {"$ref": "#/$defs/selector"}, "min": _NON_NEG_INT, "max": _NON_NEG_INT},
          anyOf=[{"required": ["min"]}, {"required": ["max"]}]),
    _rule("response", ["trigger", "response"], {
        "trigger": {"$ref": "#/$defs/selector"},
        "response": _SELECTORS,
        "correlate_by": {**_STR, "description": "Correlation-id key shared by trigger and response"},
        "within_ms": {"type": "number", "exclusiveMinimum": 0, "description": "Deadline in milliseconds"},
        "min_triggers": _NON_NEG_INT,
        "exclusive": {"type": "boolean", "description": "Each response satisfies at most one trigger"},
    }),
    _rule("transitions", ["select", "state", "allowed"], {
        "select": {"$ref": "#/$defs/selector"},
        "state": {"oneOf": [{"const": "event_type"},
                            {"type": "object", "additionalProperties": False, "required": ["attribute"],
                             "properties": {"attribute": _STR}}]},
        "group_by": _STR,
        "initial": _STR_OR_LIST,
        "final": _STR_OR_LIST,
        "allowed": {"type": "object", "minProperties": 1,
                    "additionalProperties": {"oneOf": [{"type": "null"}, {"type": "array", "items": _STR}]}},
        "allow_repeat": {"type": "boolean"},
        "min_events": _NON_NEG_INT,
    }),
    _rule("threshold", ["select", "aggregate", "op", "value"], {
        "select": {"$ref": "#/$defs/selector"},
        "attribute": _STR,
        "aggregate": {"enum": ["max", "min", "mean", "sum", "count", "p50", "p90", "p95", "p99"]},
        "op": {"enum": ["<", "<=", ">", ">=", "==", "!="]},
        "value": {"type": "number"},
        "min_samples": _NON_NEG_INT,
    }, **{"if": {"properties": {"aggregate": {"not": {"const": "count"}}}},
          "then": {"required": ["attribute"]}}),
    _rule("coverage", ["select", "attribute", "bins"], {
        "select": {"$ref": "#/$defs/selector"},
        "attribute": {**_STR, "description": "Attribute whose values are the bins"},
        "bins": {"type": "array", "minItems": 1, "uniqueItems": True,
                 "items": {"type": ["string", "number"]},
                 "description": "Values that must each be observed"},
        "min_hits": {"type": "integer", "minimum": 1, "description": "Hits each bin needs (default 1)"},
    }),
    _rule("invariant", ["select", "expect"], {
        "select": {"$ref": "#/$defs/selector"},
        "expect": {**_STR, "description": "Expression over the event `e` that must be true"},
        "min_matches": _NON_NEG_INT,
    }),
    _rule("successive", ["select", "expect"], {
        "select": {"$ref": "#/$defs/selector"},
        "expect": {**_STR, "description": "Expression over `prev` and `curr`"},
        "when": {**_STR, "description": "Only check pairs where this is true"},
        "group_by": _STR,
        "min_pairs": _NON_NEG_INT,
    }),
]

_CONTRACT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "title", "owner", "source", "destination", "rule"],
    "properties": {
        "id": _ID,
        "version": {"type": "integer", "minimum": 1,
                    "description": "Bump on any change to what the contract checks"},
        "title": _STR,
        "owner": {**_STR, "description": "Team or subsystem accountable for this boundary"},
        "source": _STR,
        "destination": _STR,
        "description": _OPT_TEXT,
        "severity": {"enum": ["critical", "major", "minor"]},
        "on_fail": {"enum": ["fail_run", "warn"]},
        "precondition": {"$ref": "#/$defs/selector"},
        "evidence": _SELECTORS,
        "tags": {"type": "array", "items": {"type": "string"}},
        "rule": {"oneOf": _RULES},
    },
}


def _defs() -> dict[str, Any]:
    return {"selector": _SELECTOR, "contract": _CONTRACT}


def _document(name: str, title: str, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "$schema": DIALECT,
        "$id": f"{BASE_URL}/{name}.schema.json",
        "title": title,
        **body,
        "$defs": _defs(),
    }


def contracts_schema() -> dict[str, Any]:
    return _document("contracts", "CrossLayer contracts", {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version"],
        "properties": {
            "schema_version": {"const": 1},
            "contracts": {"type": "array", "items": {"$ref": "#/$defs/contract"}},
        },
    })


_GROUND_TRUTH = {
    "type": "object",
    "additionalProperties": False,
    "required": ["subsystem"],
    "description": "Where the fault in the inputs really is; scores localization only",
    "properties": {"subsystem": _STR, "interface": _STR, "note": _STR},
}


def experiment_schema() -> dict[str, Any]:
    fault = {"oneOf": [_STR, {"type": "object", "additionalProperties": False, "required": ["name"],
                              "properties": {"name": _STR, "params": {"type": "object"}}}]}
    return _document("experiment", "CrossLayer experiment", {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "name", "adapter", "seed"],
        "properties": {
            "schema_version": {"const": 1},
            "name": _STR,
            "description": _OPT_TEXT,
            "adapter": {**_STR, "description": "Registered adapter name or package.module:Class"},
            "seed": _NON_NEG_INT,
            "timeout_s": {"type": "number", "exclusiveMinimum": 0},
            "parameters": {"type": ["object", "null"], "description": "Adapter-specific parameters"},
            "faults": {"type": ["array", "null"], "items": fault},
            "contracts": {"type": ["array", "null"],
                          "items": {"oneOf": [_STR, {"$ref": "#/$defs/contract"}]}},
            "include_adapter_contracts": {"type": "boolean"},
            "inputs": {"type": ["array", "null"], "items": {"type": "string"}},
            "base_dir": {"type": "string"},
            "ground_truth": _GROUND_TRUTH,
        },
    })


def contract_tests_schema() -> dict[str, Any]:
    t = {"type": "number"}
    event = {
        "type": "object",
        "additionalProperties": False,
        "required": ["type"],
        "oneOf": [{"required": ["t_ns"]}, {"required": ["t_us"]}, {"required": ["t_ms"]}],
        "properties": {
            "t_ns": {"type": "integer"}, "t_us": t, "t_ms": t,
            "type": _STR, "subsystem": _STR, "source": _STR, "severity": _STR,
            "ids": {"type": "object"}, "attrs": {"type": "object"},
        },
    }
    verdict = {"enum": ["pass", "fail", "inconclusive", "skipped", "error"]}
    case = {
        "type": "object",
        "additionalProperties": False,
        "required": ["name", "contract", "expect"],
        "oneOf": [{"required": ["events"]}, {"required": ["trace"]}],
        "properties": {
            "name": _STR, "contract": _STR, "expect": verdict, "description": _OPT_TEXT,
            "events": {"type": "array", "items": event},
            "trace": {**_STR, "description": "Path to a normalized_events.jsonl file"},
            "expect_violations": _NON_NEG_INT, "expect_unresolved": _NON_NEG_INT,
        },
    }
    return _document("contract-tests", "CrossLayer contract tests", {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "cases"],
        "properties": {
            "schema_version": {"const": 1},
            "adapter": _STR,
            "contracts": {"type": "array", "items": _STR},
            "cases": {"type": "array", "items": case, "minItems": 1},
        },
    })


_SEEDS = {
    "description": "Run once per seed (ids become <id>@<seed>): a list, or {count, start}",
    "oneOf": [
        {"type": "array", "items": {"type": "integer", "minimum": 0}, "minItems": 1,
         "maxItems": 1000, "uniqueItems": True},
        {"type": "object", "additionalProperties": False, "required": ["count"],
         "properties": {"count": {"type": "integer", "minimum": 1, "maximum": 1000},
                        "start": {"type": "integer", "minimum": 0}}},
    ],
}


def mutation_schema() -> dict[str, Any]:
    item = {
        "type": "object", "additionalProperties": False, "required": ["id", "path"],
        "properties": {
            "id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]*$"},
            "path": {**_STR, "description": "Experiment file, relative to the campaign; it must pass unmutated"},
            "seeds": _SEEDS,
        },
    }
    equivalent = {
        "type": "object", "additionalProperties": False, "required": ["id", "line", "reason"],
        "properties": {
            "id": {**_STR, "description": "Mutant id, from the campaign's results.json or `crosslayer mutate --list`"},
            "line": {**_STR, "description": "The reviewed source line; the entry is stale if it changes"},
            "reason": {**_STR, "description": "Why no experiment of this kind can detect it"},
        },
    }
    return _document("mutation", "CrossLayer mutation campaign", {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "name", "battery"],
        "properties": {
            "schema_version": {"const": 1},
            "name": _STR,
            "description": _OPT_TEXT,
            "battery": {"type": "array", "items": item, "minItems": 1,
                        "description": "Experiments on the unmodified system, run in order until one detects the mutant"},
            "parameters": {"type": "object", "description": "Overrides merged into every battery experiment"},
            "timeout_s": {"type": "number", "exclusiveMinimum": 0},
            "sample": {"type": ["integer", "null"], "minimum": 1, "description": "Run a seeded random subset"},
            "seed": {"type": ["integer", "null"], "minimum": 0},
            "operators": {"type": ["array", "null"], "items": {"type": "string"}, "minItems": 1},
            "diagnose": {"type": "boolean", "description": "Run guided follow-ups on every localized kill"},
            "equivalent": {"type": ["array", "null"], "items": equivalent},
            "challenge": {"type": ["array", "null"], "items": item,
                          "description": "More experiments, run only against reviewed equivalents (faults allowed)"},
        },
    })


def suite_schema() -> dict[str, Any]:
    entry = {
        "type": "object",
        "additionalProperties": False,
        "required": ["id", "path"],
        "properties": {
            "id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]*$"},
            "path": {**_STR, "description": "Experiment file, relative to the suite"},
            "expect": {"enum": ["pass", "fail", "inconclusive", "skipped", "error"],
                       "description": "Verdict this experiment should produce (default pass)"},
            "expect_contracts": {"type": "array", "items": _ID,
                                 "description": "With expect: fail, contracts that must be among the FAILs"},
            "depends_on": _STR_OR_LIST,
            "seeds": _SEEDS,
            "resources": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 1},
                          "description": "What it occupies while it runs, e.g. {bench: 1}; never used twice at once"},
            "labels": {"type": "array", "items": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]*$"},
                       "description": "What a queue worker must offer to run it, e.g. [linux, iverilog]"},
        },
    }
    return _document("suite", "CrossLayer experiment suite", {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "name", "experiments"],
        "properties": {
            "schema_version": {"const": 1},
            "name": _STR,
            "description": _OPT_TEXT,
            "experiments": {"type": "array", "items": entry, "minItems": 1},
        },
    })


def waivers_schema() -> dict[str, Any]:
    waiver = {
        "type": "object",
        "additionalProperties": False,
        "required": ["contract", "reason", "approver", "expires"],
        "properties": {
            "contract": {**_ID, "description": "The contract whose FAIL is known"},
            "experiment": {**_STR, "description": "Shell pattern over experiment names (default: every experiment)"},
            "reason": {**_STR, "description": "Why it fails, ideally with a ticket"},
            "approver": {**_STR, "description": "Who accepted the risk"},
            "expires": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "description": "Last day it holds (UTC); after that it fails the command"},
            "max_violations": {"type": "integer", "minimum": 1,
                               "description": "More violations than this are a new problem and fail"},
            "intermittent": {"type": "boolean", "description": "A flaky contract: no warning when it passes"},
        },
    }
    return _document("waivers", "CrossLayer waivers", {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "waivers"],
        "properties": {
            "schema_version": {"const": 1},
            "waivers": {"type": "array", "items": waiver},
        },
    })


SCHEMAS: dict[str, Callable[[], dict[str, Any]]] = {
    "contracts": contracts_schema,
    "experiment": experiment_schema,
    "contract-tests": contract_tests_schema,
    "suite": suite_schema,
    "mutation": mutation_schema,
    "waivers": waivers_schema,
}
