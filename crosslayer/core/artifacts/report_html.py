"""``report.html``: a run's page as one file that needs no server and no network.

Without a script it is complete; the small script only adds a filter to the
list of contracts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import quote

from crosslayer.core.adapters.base import AdapterDescription
from crosslayer.core.artifacts import run_page
from crosslayer.core.artifacts.drawing import timeline
from crosslayer.core.artifacts.first_failure import first_failure
from crosslayer.core.artifacts.view import run_view
from crosslayer.core.artifacts.web import document, h
from crosslayer.core.contracts.model import ContractResult


def _contract(contract_id: str) -> str:
    return f'<a href="#{h(run_page.row_id(contract_id))}"><code>{h(contract_id)}</code></a>'


def _raw(ref: str) -> str:
    """A link to the raw file beside the report; the reference comes from an adapter, so only plain ones become links."""
    path = ref.partition("#L")[0]
    if not path.startswith("raw_artifacts/") or ".." in path.split("/") or "\\" in path:
        return f"<code>{h(ref)}</code>"
    return f'<a href="{h(quote(path))}"><code>{h(ref)}</code></a>'


def render_html(manifest: Mapping[str, Any], results: Sequence[ContractResult], timings: Mapping[str, float] | None = None,
                localization: Mapping[str, Any] | None = None, *, bundle: Path, system: AdapterDescription,
                events: Iterable[tuple[int, str]] = ()) -> str:
    """The page for a run that just ended.

    ``bundle`` is where ``contracts.json``, ``normalized_events.jsonl`` and the
    raw artifacts already are; ``events`` are (time, subsystem) pairs.
    """
    view = run_view(manifest, results, timings or {}, localization or {}, system)
    first = first_failure(bundle) if any(c.violations for c in view.contracts) else None
    body = run_page.render(view, bundle, timeline(list(events), view.contracts), first,
                           run_page.Links(contract=_contract, raw=_raw), filterable=True)
    return document(f"{view.experiment}: {view.verdict}", body, header="Run report", script=run_page.FILTER)


__all__ = ["render_html"]
