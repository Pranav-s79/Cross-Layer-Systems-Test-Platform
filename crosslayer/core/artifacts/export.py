"""Pack a run bundle into one ``.zip`` and verify such an archive.

Layout of the archive::

    README.md              verdict, likely origin, how to verify and replay
    <run_id>/              the bundle exactly as on disk (scratch ``work/`` left out)

The archive is deterministic: entries are sorted and carry a fixed timestamp,
so exporting the same bundle twice gives byte-identical files.
"""

from __future__ import annotations

import json
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from crosslayer.core.artifacts.bundle import MANIFEST, SIGNATURE, load_manifest, verify_bundle
from crosslayer.core.errors import ConfigError, CrossLayerError

README = "README.md"
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)


class ArchiveVerificationError(CrossLayerError):
    """A freshly written archive failed verification and was removed."""

    def __init__(self, archive: Path, problems: list[str]) -> None:
        self.archive = archive
        self.problems = problems
        super().__init__(f"exported archive failed verification and was removed: {archive}")


def export_bundle(bundle_dir: Path, out: Path | None = None, *, verify: bool = True) -> Path:
    """Write ``<run_id>.zip`` (or ``out``) for an intact bundle; return its path.

    With ``verify`` (the default) the archive is re-read through
    :func:`verify_archive` before returning; on any problem it is deleted and
    :class:`ArchiveVerificationError` lists them.
    """
    manifest = load_manifest(bundle_dir)
    problems = verify_bundle(bundle_dir)
    if problems:
        raise ConfigError(
            "bundle does not match its manifest, refusing to export: " + "; ".join(problems[:5]),
            location=str(bundle_dir),
        )
    run_id = manifest["run_id"]
    target = out if out is not None else bundle_dir.resolve().parent / f"{run_id}.zip"
    if target.is_dir():
        target = target / f"{run_id}.zip"
    paths = [MANIFEST] + [entry["path"] for entry in manifest.get("files", [])]
    paths += [SIGNATURE] if (bundle_dir / SIGNATURE).is_file() else []
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            _add(zf, README, render_readme(bundle_dir, manifest).encode("utf-8"))
            for rel in sorted(paths):
                _add(zf, f"{run_id}/{rel}", (bundle_dir / rel).read_bytes())
    except OSError as exc:
        raise ConfigError(f"cannot write the archive: {exc}", location=str(target)) from exc
    if verify:
        try:
            problems = verify_archive(target)
        except ConfigError as exc:
            problems = [str(exc)]
        if problems:
            target.unlink(missing_ok=True)
            raise ArchiveVerificationError(target, problems)
    return target


def _add(zf: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def render_readme(bundle_dir: Path, manifest: dict[str, Any]) -> str:
    run_id = manifest["run_id"]
    lines = [f"# Run bundle `{run_id}`", ""]
    lines.append(f"* **Verdict:** {str(manifest.get('verdict', '?')).upper()}")
    experiment = manifest.get("experiment")
    if isinstance(experiment, dict) and experiment.get("name"):
        lines.append(f"* **Experiment:** {experiment['name']}")
    lines.append(f"* **Config hash:** `{manifest.get('config_hash', '?')}`")
    events = manifest.get("events") or {}
    if events:
        lines.append(f"* **Events:** {events.get('count')} (fingerprint `{str(events.get('fingerprint', ''))[:16]}`)")
    faults = [f["name"] for f in manifest.get("faults") or []]
    if faults:
        lines.append("* **Injected faults:** " + ", ".join(faults))
    hyps = _hypotheses(bundle_dir)
    if hyps:
        lines += ["", "## Likely origin", ""]
        for rank, h in enumerate(hyps, start=1):
            lines.append(f"{rank}. {h['subsystem']} / {h.get('interface') or '-'} (p={h['probability']:.2f})")
    lines += [
        "",
        "## Check and reproduce",
        "",
        "```sh",
        f"unzip {run_id}.zip -d .            # or: crosslayer verify {run_id}.zip",
        f"crosslayer verify {run_id}         # every file matches manifest.json",
        f"crosslayer show {run_id}           # verdict, contracts, first failing event",
        f"crosslayer replay {run_id}         # re-run and compare config hash and fingerprint",
        "```",
        "",
        f"Open `{run_id}/report.html` in a browser for the full report. "
        "The bundle format is described in `docs/run-bundle.md` of the CrossLayer repository.",
        "",
    ]
    return "\n".join(lines)


def _hypotheses(bundle_dir: Path) -> list[dict[str, Any]]:
    try:
        loc = json.loads((bundle_dir / "localization.json").read_text(encoding="utf-8"))
        return list(loc["hypotheses"][:3])
    except (OSError, ValueError, KeyError, TypeError):
        return []


def safe_names(zf: zipfile.ZipFile, location: str) -> list[str]:
    """The names of the files in an archive, if none of them could land outside the directory it is unpacked to."""
    names = [i.filename for i in zf.infolist() if not i.is_dir()]
    for name in names:
        parts = PurePosixPath(name).parts
        if name.startswith(("/", "\\")) or ".." in parts or "\\" in name or (parts and ":" in parts[0]):
            raise ConfigError(f"unsafe path in archive: {name!r}", location=location)
    return names


def verify_archive(archive: Path, check: Callable[[Path], list[str]] = verify_bundle) -> list[str]:
    """Verify an exported archive: its entries are safe, it holds one bundle, and the bundle passes ``check``.

    Problems use the same ``missing:`` / ``modified:`` / ``unexpected:`` form as
    :func:`verify_bundle`, with paths relative to the bundle.
    """
    try:
        zf = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ConfigError(f"not a readable zip archive: {exc}", location=str(archive)) from exc
    with zf:
        names = safe_names(zf, str(archive))
        roots = sorted({PurePosixPath(n).parts[0] for n in names if len(PurePosixPath(n).parts) > 1
                        and PurePosixPath(n).parts[1] == MANIFEST})
        if len(roots) != 1:
            found = "none" if not roots else ", ".join(roots)
            raise ConfigError(f"archive must hold exactly one bundle (a directory with {MANIFEST}); found {found}",
                              location=str(archive))
        root = roots[0]
        stray = sorted(n for n in names if PurePosixPath(n).parts[0] != root and n != README)
        with tempfile.TemporaryDirectory(prefix="crosslayer-verify-") as tmp:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.startswith(root + "/"):
                    continue
                dest = Path(tmp) / info.filename
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(info))
            problems = check(Path(tmp) / root)
    return problems + [f"unexpected: {n}" for n in stray]
