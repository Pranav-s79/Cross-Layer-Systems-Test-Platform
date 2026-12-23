"""Core profiles: a declarative description of one CPU core for the rv32i adapter.

A profile is a ``core.yaml`` next to the core's RTL. It names the sources,
the testbench, the trace format, compile-time defines, provenance, and the
RTL mutants the core supports. Optional keys cover RTL that is not a plain
list of modules: ``includes`` (files pulled in with `` `include``, copied but
not compiled on their own), ``top`` (the root module, for sources that
define more than one), and ``memory_images`` (fixed file names the RTL loads
its memories from with ``$readmemh``). Built-in profiles live in ``cores/<name>/``;
an experiment can also point ``parameters.core`` at any ``core.yaml`` (or
the directory that holds one), so a new core needs no Python changes.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Mapping

from crosslayer.core.errors import ConfigError
from crosslayer.core.yamlio import YAMLError, load_yaml
from crosslayer.integrations.rv32i.mutate import Region
from crosslayer.integrations.rv32i.traces import RETIRE_FIELDS, TRACE_FORMATS

CORES_DIR = Path(__file__).resolve().parent / "cores"
PROFILE_NAME = "core.yaml"
DEFAULT_CORE = "picorv32"
SCHEMA_VERSION = 1
ISAS = frozenset({"rv32i"})

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_DEFINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(=[^\s]*)?$")
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
MAX_IMAGE_WORDS = 1 << 20
_TOP_KEYS = {
    "schema_version", "name", "description", "isa", "trace", "testbench", "sources", "includes", "top",
    "memory_images", "defines", "clock_period_ns", "pipeline", "provenance", "signals", "mutants",
    "mutation_regions", "trap_deviations", "cycles",
}
TRAP_DEVIATIONS = {
    "jump_link_write": "a jump that traps on its misaligned target still reports writing its link register",
    "store_reaches_bus": "a store that traps on its misaligned address still performs the (aligned) bus write",
}
"""Known ways a core departs from "a trapping instruction has no effect". A
profile must name each one its core has; anything else fails."""
_REGION_KEYS = {"file", "from", "to", "subsystem", "interface"}
_PIPELINE_KEYS = {"stages", "bypass_window", "load_use_penalty", "redirect_penalty"}
CYCLE_KINDS = ("alu", "upper", "branch", "branch_taken", "jal", "jalr", "load", "store", "shift")
_SIGNAL_KEYS = {"clock", "valid", "fields"}
_SIGNAL_NAME_RE = re.compile(r"^[A-Za-z_][\w$]*(\.[A-Za-z_][\w$]*)*$")
_REQUIRED = ("schema_version", "name", "isa", "trace", "testbench", "sources")
_MUTANT_KEYS = {"description", "target_subsystem", "target_interface", "model_fault", "edits", "defines"}
_EDIT_KEYS = {"file", "find", "replace"}


@dataclass(frozen=True)
class Edit:
    file: str
    find: str
    replace: str


@dataclass(frozen=True)
class Mutant:
    name: str
    description: str
    target_subsystem: str
    target_interface: str | None
    model_fault: str | None
    edits: tuple[Edit, ...]
    defines: tuple[str, ...]


@dataclass(frozen=True)
class CoreProfile:
    name: str
    path: Path
    description: str
    isa: str
    traces: tuple[str, ...]
    """Trace formats the testbench can produce; the first is the default."""
    testbench: str
    sources: tuple[str, ...]
    defines: tuple[str, ...]
    clock_period_ns: int
    provenance: Mapping[str, Any]
    mutants: Mapping[str, Mutant] = field(default_factory=dict)
    signals: Mapping[str, Any] | None = None
    """Waveform signal map for ``trace: vcd-signals`` (clock, valid, fields)."""
    includes: tuple[str, ...] = ()
    """Files the sources `` `include``: copied next to them, never compiled alone."""
    top: str | None = None
    """Root module to elaborate (``iverilog -s``); None lets the simulator pick."""
    memory_images: Mapping[str, int] = field(default_factory=dict)
    """File name -> memory depth in words: the program image is written under
    each name, zero-padded to that depth, for RTL that loads its own memory."""
    regions: tuple[Region, ...] = ()
    """Source spans automatic mutants come from, labeled with the subsystem they
    implement ("" where ownership is ambiguous: mutated, but not localized)."""
    trap_deviations: Mapping[str, str] = field(default_factory=dict)
    """Named departures from "a trapping instruction has no effect" -> where they were observed."""
    pipeline: Mapping[str, int] | None = None
    """For a pipelined core: ``stages`` and ``bypass_window`` (how many of the
    previous instructions' results can reach execute by forwarding), and
    optionally ``load_use_penalty`` and ``redirect_penalty``, the extra cycles
    after a load whose result the next instruction reads and after a taken jump
    or branch, which make the core's timing checkable cycle by cycle. None for
    a core that finishes each instruction before starting the next."""
    cycles: Mapping[str, Any] | None = None
    """For a multi-cycle core: the cycles each kind of instruction takes
    (``CYCLE_KINDS``) when memory answers in the first cycle of a request, which
    the testbench must offer as ``+lookahead``. A shift takes ``shift`` cycles plus
    one per step, and steps by each of ``shift_units`` bits in turn."""

    @property
    def trace(self) -> str:
        return self.traces[0]

    @property
    def root(self) -> Path:
        return self.path.parent

    def file(self, name: str) -> Path:
        return self.root / name

    def files(self) -> tuple[Path, ...]:
        """The profile file, testbench, sources, and includes, in digest order."""
        return (self.path, self.file(self.testbench), *(self.file(s) for s in (*self.sources, *self.includes)))

    def digest(self) -> str:
        """Short SHA-256 over the profile, testbench, sources, and includes, in order."""
        stamps = _stamps(self.files())
        cached = _DIGESTS.get(stamps)
        if cached is None:
            h = hashlib.sha256()
            for name in (PROFILE_NAME, self.testbench, *self.sources, *self.includes):
                h.update(name.encode() + b"\0")
                h.update(self.file(name).read_bytes())
            cached = _DIGESTS[stamps] = h.hexdigest()[:12]
        return cached

    def summary(self) -> dict[str, Any]:
        out = {
            "name": self.name, "isa": self.isa, "traces": list(self.traces), "sources": list(self.sources),
            "testbench": self.testbench, "sha256": self.digest(), "provenance": dict(self.provenance),
        }
        if self.includes:
            out["includes"] = list(self.includes)
        if self.top is not None:
            out["top"] = self.top
        if self.memory_images:
            out["memory_images"] = dict(self.memory_images)
        if self.pipeline is not None:
            out["pipeline"] = dict(self.pipeline)
        if self.cycles is not None:
            out["cycles"] = dict(self.cycles)
        if self.trap_deviations:
            out["trap_deviations"] = dict(self.trap_deviations)
        return out


def builtin_cores() -> list[str]:
    return sorted(p.parent.name for p in CORES_DIR.glob(f"*/{PROFILE_NAME}"))


def profile_path(core: str, base_dir: Path | None = None) -> Path:
    """Resolve a built-in core name, a ``core.yaml`` path, or a directory holding one."""
    if _NAME_RE.match(core) and (CORES_DIR / core / PROFILE_NAME).is_file():
        return CORES_DIR / core / PROFILE_NAME
    path = Path(core)
    if not path.is_absolute() and base_dir is not None:
        path = base_dir / path
    if path.is_dir():
        path = path / PROFILE_NAME
    if not path.is_file():
        raise ConfigError(f"unknown core {core!r} (built-in: {builtin_cores()}, or a path to a {PROFILE_NAME})",
                          location="parameters.core")
    return path.resolve()


_Stamps = tuple[tuple[str, int, int], ...]
_PROFILES: dict[tuple[Any, ...], tuple[CoreProfile, _Stamps]] = {}
_DIGESTS: dict[_Stamps, str] = {}


def _stamps(paths: Collection[Path]) -> _Stamps:
    """(path, mtime_ns, size) of each file: a cheap check that none changed."""
    out = []
    for p in paths:
        st = p.stat()
        out.append((str(p), st.st_mtime_ns, st.st_size))
    return tuple(out)


def load_profile(
    core: str,
    base_dir: Path | None = None,
    *,
    subsystems: Collection[str] = (),
    interfaces: Collection[str] = (),
    model_faults: Collection[str] = (),
) -> CoreProfile:
    """Load and validate a profile. Empty ``subsystems`` / ``interfaces`` /
    ``model_faults`` skip the corresponding cross-checks.

    Results are cached per process and reused while the profile, testbench,
    and sources are unchanged on disk (same mtime and size); a run plans,
    builds, and normalizes with the same profile several times.
    """
    path = profile_path(core, base_dir)
    key = (path, frozenset(subsystems), frozenset(interfaces), frozenset(model_faults))
    hit = _PROFILES.get(key)
    if hit is not None:
        try:
            if _stamps(hit[0].files()) == hit[1]:
                return hit[0]
        except OSError:
            pass
    profile = _load_profile(path, subsystems, interfaces, model_faults)
    _PROFILES[key] = (profile, _stamps(profile.files()))
    return profile


def _load_profile(
    path: Path, subsystems: Collection[str], interfaces: Collection[str], model_faults: Collection[str],
) -> CoreProfile:
    where = str(path)
    try:
        doc = load_yaml(path.read_text(encoding="utf-8"))
    except YAMLError as exc:
        raise ConfigError(f"invalid YAML: {exc}", location=where) from None
    if not isinstance(doc, dict):
        raise ConfigError("must be a mapping", location=where)
    _keys(doc, _TOP_KEYS, where)
    for key in _REQUIRED:
        if key not in doc:
            raise ConfigError("is required", location=f"{where}: {key}")
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ConfigError(f"unsupported schema_version (expected {SCHEMA_VERSION})", location=f"{where}: schema_version")
    name = _str(doc["name"], f"{where}: name")
    if not _NAME_RE.match(name):
        raise ConfigError("must be lowercase letters, digits, '_' or '-'", location=f"{where}: name")
    isa = _choice(doc["isa"], ISAS, f"{where}: isa")
    raw_traces = doc["trace"] if isinstance(doc["trace"], list) else [doc["trace"]]
    traces = [_choice(v, TRACE_FORMATS, f"{where}: trace") for v in raw_traces]
    if not traces or len(set(traces)) != len(traces):
        raise ConfigError("must be a format or a non-empty list of distinct formats", location=f"{where}: trace")
    root = path.parent
    testbench = _file(root, doc["testbench"], f"{where}: testbench")
    raw_sources = _str_list(doc.get("sources"), f"{where}: sources", nonempty=True)
    sources = [_file(root, s, f"{where}: sources[{i}]") for i, s in enumerate(raw_sources)]
    if len(set(sources)) != len(sources) or testbench in sources:
        raise ConfigError("must list each file once, separate from the testbench", location=f"{where}: sources")
    raw_includes = _str_list(doc.get("includes", []), f"{where}: includes")
    includes = [_file(root, s, f"{where}: includes[{i}]") for i, s in enumerate(raw_includes)]
    if len(set(includes)) != len(includes) or set(includes) & {testbench, *sources}:
        raise ConfigError("must list each file once, separate from the testbench and sources",
                          location=f"{where}: includes")
    top = doc.get("top")
    if top is not None and (not isinstance(top, str) or not _MODULE_RE.match(top)):
        raise ConfigError("must be a Verilog module name", location=f"{where}: top")
    memory_images = _memory_images(doc.get("memory_images", {}), f"{where}: memory_images")
    pipeline = _pipeline(doc["pipeline"], f"{where}: pipeline") if "pipeline" in doc else None
    cycles = _cycles(doc["cycles"], f"{where}: cycles") if "cycles" in doc else None
    if cycles and pipeline:
        raise ConfigError("is for cores without a pipeline (a pipeline declares penalties)", location=f"{where}: cycles")
    defines = _defines(doc.get("defines", []), f"{where}: defines")
    period = doc.get("clock_period_ns", 10)
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ConfigError("must be a positive integer", location=f"{where}: clock_period_ns")
    provenance = doc.get("provenance", {})
    if not isinstance(provenance, dict):
        raise ConfigError("must be a mapping", location=f"{where}: provenance")
    signals = _signals(doc.get("signals"), f"{where}: signals") if "signals" in doc else None
    if "vcd-signals" in traces and signals is None:
        raise ConfigError("is required when trace lists vcd-signals", location=f"{where}: signals")

    raw_mutants = doc.get("mutants", {}) or {}
    if not isinstance(raw_mutants, dict):
        raise ConfigError("must be a mapping of mutant name to definition", location=f"{where}: mutants")
    mutants: dict[str, Mutant] = {}
    for mname, spec in raw_mutants.items():
        loc = f"{where}: mutants.{mname}"
        if not isinstance(mname, str) or not _NAME_RE.match(mname):
            raise ConfigError("mutant names must be lowercase identifiers", location=loc)
        mutants[mname] = _mutant(mname, spec, loc, sources, subsystems, interfaces, model_faults)

    return CoreProfile(
        name=name, path=path, description=str(doc.get("description", "")), isa=isa, traces=tuple(traces),
        testbench=testbench, sources=tuple(sources), defines=tuple(defines), clock_period_ns=period,
        provenance=provenance, mutants=mutants, signals=signals, includes=tuple(includes), top=top,
        memory_images=memory_images, pipeline=pipeline, cycles=cycles,
        trap_deviations=_deviations(doc.get("trap_deviations") or {}, f"{where}: trap_deviations"),
        regions=_regions(doc.get("mutation_regions") or [], f"{where}: mutation_regions", sources, subsystems,
                         interfaces),
    )


def _deviations(value: Any, loc: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError("must map a known deviation to where it was observed", location=loc)
    unknown = sorted(map(str, set(value) - set(TRAP_DEVIATIONS)))
    if unknown:
        raise ConfigError(f"unknown deviations {unknown} (known: {sorted(TRAP_DEVIATIONS)})", location=loc)
    return {k: _str(v, f"{loc}.{k}") for k, v in value.items()}


def _regions(value: Any, loc: str, sources: list[str], subsystems: Collection[str],
             interfaces: Collection[str]) -> tuple[Region, ...]:
    if not isinstance(value, list):
        raise ConfigError("must be a list", location=loc)
    out = []
    for i, raw in enumerate(value):
        rloc = f"{loc}[{i}]"
        if not isinstance(raw, dict):
            raise ConfigError("must be a mapping with file, from and to", location=rloc)
        _keys(raw, _REGION_KEYS, rloc)
        file = _str(raw.get("file"), f"{rloc}.file")
        if file not in sources:
            raise ConfigError(f"must name one of the core's sources {sources}", location=f"{rloc}.file")
        subsystem, interface = raw.get("subsystem"), raw.get("interface")
        if subsystem is not None and (not isinstance(subsystem, str) or (subsystems and subsystem not in subsystems)):
            raise ConfigError(f"unknown subsystem {subsystem!r} (adapter declares {sorted(subsystems)})",
                              location=f"{rloc}.subsystem")
        if interface is not None and (subsystem is None or not isinstance(interface, str)
                                      or (interfaces and interface not in interfaces)):
            raise ConfigError(f"unknown interface {interface!r}, or given without a subsystem",
                              location=f"{rloc}.interface")
        out.append(Region(file, _str(raw.get("from"), f"{rloc}.from"), _str(raw.get("to"), f"{rloc}.to"),
                          subsystem or "", interface))
    return tuple(out)


def _pipeline(value: Any, loc: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise ConfigError("must be a mapping with stages and bypass_window", location=loc)
    _keys(value, _PIPELINE_KEYS, loc)
    out: dict[str, int] = {}
    for key, low in (("stages", 2), ("bypass_window", 0)):
        v = value.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v < low:
            raise ConfigError(f"must be an integer of at least {low}", location=f"{loc}.{key}")
        out[key] = v
    if out["bypass_window"] >= out["stages"]:
        raise ConfigError("must be smaller than stages", location=f"{loc}.bypass_window")
    penalties = [k for k in ("load_use_penalty", "redirect_penalty") if k in value]
    if len(penalties) == 1:
        raise ConfigError("load_use_penalty and redirect_penalty must be given together", location=loc)
    for key in penalties:
        v = value[key]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ConfigError("must be a non-negative integer", location=f"{loc}.{key}")
        out[key] = v
    return out


def _cycles(value: Any, loc: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError("must be a mapping of instruction kinds to cycles", location=loc)
    _keys(value, {*CYCLE_KINDS, "shift_units"}, loc)
    units = value.get("shift_units")
    if not isinstance(units, list) or not units:
        raise ConfigError("must be a list of positive integers", location=f"{loc}.shift_units")
    for key, v in [*((k, value.get(k)) for k in CYCLE_KINDS), *(("shift_units", u) for u in units)]:
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ConfigError("must be a positive integer", location=f"{loc}.{key}")
    if units != sorted(set(units), reverse=True) or units[-1] != 1:
        raise ConfigError("must be in falling order and end in 1", location=f"{loc}.shift_units")
    return dict(value)


def _memory_images(value: Any, loc: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise ConfigError("must map file names to memory depths in words", location=loc)
    out: dict[str, int] = {}
    for name, words in value.items():
        if not isinstance(name, str) or not _IMAGE_NAME_RE.match(name):
            raise ConfigError(f"invalid file name {name!r} (a plain name like PROGROM.hex)", location=loc)
        if isinstance(words, bool) or not isinstance(words, int) or not 1 <= words <= MAX_IMAGE_WORDS:
            raise ConfigError(f"must be a word count from 1 to {MAX_IMAGE_WORDS}", location=f"{loc}.{name}")
        out[name] = words
    return out


def _signals(value: Any, loc: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError("must be a mapping with clock, valid and fields", location=loc)
    _keys(value, _SIGNAL_KEYS, loc)
    for key in ("clock", "valid"):
        if not _SIGNAL_NAME_RE.match(_str(value.get(key), f"{loc}.{key}")):
            raise ConfigError("must be a dotted hierarchical signal name", location=f"{loc}.{key}")
    fields = value.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise ConfigError("must map retirement fields to signal names", location=f"{loc}.fields")
    unknown = sorted(set(fields) - set(RETIRE_FIELDS))
    if unknown:
        raise ConfigError(f"unknown fields {unknown} (known: {list(RETIRE_FIELDS)})", location=f"{loc}.fields")
    for required in ("pc", "insn"):
        if required not in fields:
            raise ConfigError(f"must map {required!r}", location=f"{loc}.fields")
    for key, name in fields.items():
        if not isinstance(name, str) or not _SIGNAL_NAME_RE.match(name):
            raise ConfigError("must be a dotted hierarchical signal name", location=f"{loc}.fields.{key}")
    return {"clock": value["clock"], "valid": value["valid"], "fields": dict(fields)}


def _mutant(
    name: str, spec: Any, loc: str, sources: list[str],
    subsystems: Collection[str], interfaces: Collection[str], model_faults: Collection[str],
) -> Mutant:
    if not isinstance(spec, dict):
        raise ConfigError("must be a mapping", location=loc)
    _keys(spec, _MUTANT_KEYS, loc)
    subsystem = _str(spec.get("target_subsystem"), f"{loc}.target_subsystem")
    if subsystems and subsystem not in subsystems:
        raise ConfigError(f"unknown subsystem {subsystem!r} (adapter declares {sorted(subsystems)})",
                          location=f"{loc}.target_subsystem")
    interface = spec.get("target_interface")
    if interface is not None and (not isinstance(interface, str) or (interfaces and interface not in interfaces)):
        raise ConfigError(f"unknown interface {interface!r} (adapter declares {sorted(interfaces)})",
                          location=f"{loc}.target_interface")
    model_fault = spec.get("model_fault")
    if model_fault is not None and (not isinstance(model_fault, str) or (model_faults and model_fault not in model_faults)):
        raise ConfigError(f"unknown reference-model fault {model_fault!r} (known: {sorted(model_faults)})",
                          location=f"{loc}.model_fault")
    raw_edits = spec.get("edits", [])
    if not isinstance(raw_edits, list):
        raise ConfigError("must be a list", location=f"{loc}.edits")
    edits = []
    for i, raw in enumerate(raw_edits):
        eloc = f"{loc}.edits[{i}]"
        if not isinstance(raw, dict):
            raise ConfigError("must be a mapping with file, find and replace", location=eloc)
        _keys(raw, _EDIT_KEYS, eloc)
        file = _str(raw.get("file"), f"{eloc}.file")
        if file not in sources:
            raise ConfigError(f"must name one of the core's sources {sources}", location=f"{eloc}.file")
        find, replace = _str(raw.get("find"), f"{eloc}.find"), raw.get("replace")
        if not isinstance(replace, str) or replace == find:
            raise ConfigError("must be a string that differs from find", location=f"{eloc}.replace")
        edits.append(Edit(file, find, replace))
    defines = _defines(spec.get("defines", []), f"{loc}.defines")
    if not edits and not defines:
        raise ConfigError("needs at least one edit or define", location=loc)
    return Mutant(name, str(spec.get("description", "")), subsystem, interface, model_fault, tuple(edits),
                  tuple(defines))


def apply_mutants(profile: CoreProfile, names: Collection[str]) -> tuple[dict[str, str], list[str]]:
    """Return the mutated text of every source and the extra defines.

    Raises ``ConfigError`` if a mutant's ``find`` text does not match exactly
    once, so a mutant that no longer fits the RTL can't silently do nothing.
    """
    texts = {s: profile.file(s).read_text(encoding="utf-8") for s in profile.sources}
    defines: list[str] = []
    for name in names:
        mutant = profile.mutants[name]
        for i, edit in enumerate(mutant.edits):
            found = texts[edit.file].count(edit.find)
            if found != 1:
                raise ConfigError(f"no longer applies to {edit.file} (expected 1 match, found {found})",
                                  location=f"{profile.path}: mutants.{name}.edits[{i}].find")
            texts[edit.file] = texts[edit.file].replace(edit.find, edit.replace)
        defines.extend(mutant.defines)
    return texts, defines


def _keys(doc: Mapping[str, Any], allowed: set[str], loc: str) -> None:
    unknown = set(doc) - allowed
    if unknown:
        raise ConfigError(f"unknown keys {sorted(map(str, unknown))} (allowed: {sorted(allowed)})", location=loc)


def _str(value: Any, loc: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError("must be a non-empty string", location=loc)
    return value


def _choice(value: Any, allowed: frozenset[str], loc: str) -> str:
    text = _str(value, loc)
    if text not in allowed:
        raise ConfigError(f"unsupported value {text!r} (supported: {sorted(allowed)})", location=loc)
    return text


def _str_list(value: Any, loc: str, *, nonempty: bool = False) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value) or (nonempty and not value):
        raise ConfigError("must be a list of non-empty strings" + (" with at least one entry" if nonempty else ""),
                          location=loc)
    return list(value)


def _defines(value: Any, loc: str) -> list[str]:
    defines = _str_list(value, loc)
    for d in defines:
        if not _DEFINE_RE.match(d):
            raise ConfigError(f"invalid define {d!r} (expected NAME or NAME=VALUE)", location=loc)
    return defines


def _file(root: Path, value: Any, loc: str) -> str:
    """A relative path inside the profile's directory, in POSIX form."""
    name = _str(value, loc)
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name:
        raise ConfigError("must be a relative path inside the profile's directory, using '/'", location=loc)
    if not (root / path).is_file():
        raise ConfigError(f"file not found: {root / path}", location=loc)
    return path.as_posix()
