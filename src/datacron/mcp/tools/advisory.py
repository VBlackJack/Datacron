# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Read-only contradiction scan, elicitation, and confirmation surface."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from mcp.server.mcpserver import Context
from pydantic import BaseModel, ConfigDict

from datacron.contradictions import (
    Candidate,
    CandidateClass,
    MutationScope,
    build_proposal,
    build_scan_report,
    confirm_proposal,
)
from datacron.core.config import TOKEN_ESTIMATE_CHARS_PER_TOKEN
from datacron.mcp.tools.payloads import _audit, _error_response, _internal_error_response
from datacron.mcp.tools.search import _repair_index_on_read, collect_skipped_repairs
from datacron.mcp.tools.session import rendered_size

if TYPE_CHECKING:
    from datacron.mcp.server import DatacronApp

__all__ = ["_contradiction_scan_impl"]

ScanMode = Literal["scan", "confirm"]
ScanDetail = Literal["summary", "full"]


class ContradictionDecision(BaseModel):
    """Primitive-only MCP elicitation form for one candidate."""

    model_config = ConfigDict(extra="forbid")

    classification: Literal["CONTRADICTION", "RAFFINEMENT", "QUESTION_OUVERTE"] = "RAFFINEMENT"
    scope: Literal["section", "whole_note"] = "section"


async def _contradiction_scan_impl(
    app: DatacronApp,
    *,
    mode: ScanMode = "scan",
    detail: ScanDetail = "summary",
    proposal_token: str | None = None,
    ctx: Context[Any, Any] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Scan or confirm without ever invoking a mutating tool."""
    started = time.perf_counter()
    try:
        if mode == "confirm":
            if proposal_token is None or not proposal_token.strip():
                raise ValueError("confirm mode requires proposal_token")
            payload = _within_budget(app, await confirm_proposal(app, proposal_token.strip()))
            _audit(
                "contradiction_scan",
                started,
                mode=mode,
                confirmed=True,
                writes="none",
            )
            return payload
        if mode != "scan":
            raise ValueError("mode must be 'scan' or 'confirm'")
        if detail not in {"summary", "full"}:
            raise ValueError("detail must be 'summary' or 'full'")
        if proposal_token is not None:
            raise ValueError("proposal_token applies only to confirm mode")

        # Repair stats are intentionally not echoed in the payload: consecutive
        # scans on the same index must be byte-identical, and repair activity
        # is run-dependent state (the first call may repair, the second not).
        with collect_skipped_repairs() as stale_index:
            await _repair_index_on_read(app)
        payload, candidates = await build_scan_report(app, today=today, detail=detail)
        if stale_index:
            payload["index_repair_skipped"] = True
        if _client_supports_form_elicitation(ctx):
            elicited = await _elicit_first_candidate(
                app,
                ctx=ctx,
                candidates=candidates,
                today=today,
            )
            if elicited is not None:
                elicited = _settle_elicited(app, elicited, repair_skipped=bool(stale_index))
                _audit(
                    "contradiction_scan",
                    started,
                    mode=mode,
                    candidate_count=payload["candidate_count"],
                    elicitation=elicited.get("elicitation_action", "accept"),
                    writes="none",
                )
                if elicited.get("mode") == "confirm":
                    return elicited
                payload.update(elicited)

        _audit(
            "contradiction_scan",
            started,
            mode=mode,
            candidate_count=payload["candidate_count"],
            examined_pairs=payload["examined_pairs"],
            writes="none",
        )
        return payload
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        return _error_response(
            "contradiction_scan",
            exc,
            started,
            mode=mode,
            writes="none",
        )
    except Exception:
        return _internal_error_response("contradiction_scan", started, mode=mode, writes="none")


async def _elicit_first_candidate(
    app: DatacronApp,
    *,
    ctx: Context[Any, Any] | None,
    candidates: list[Candidate],
    today: date | None,
) -> dict[str, Any] | None:
    if ctx is None:
        return None
    candidate = next((item for item in candidates if item.addressable), None)
    if candidate is None:
        return None

    result = await ctx.elicit(
        message=(
            "Review one contradiction candidate. The safe default is RAFFINEMENT at "
            f"section scope; suggested class: {candidate.classification.value}."
        ),
        schema=ContradictionDecision,
    )
    if result.action != "accept":
        return {"elicitation_action": result.action}

    proposal_date = today or datetime.now(tz=UTC).date()
    classification = CandidateClass(result.data.classification)
    scope = MutationScope(result.data.scope)
    try:
        proposal = build_proposal(
            candidate,
            classification=classification,
            scope=scope,
            today=proposal_date,
        )
    except ValueError as exc:
        # The form presents classification and scope as six free choices and four
        # of them build. Its own default is the class that cannot be widened to a
        # whole note, so picking the safe class and then the wider scope lands on a
        # refusal the form itself offered. That refusal used to unwind past the
        # scan and replace the whole response with an error, throwing away every
        # candidate and every proposal token already computed, and the scan that
        # produced them re-walks every chunk and issues one search per section.
        # The scan survives; only the proposal is refused.
        return _rejected(exc)
    # A note that changed since the scan stays an error: the scan's tokens are dead.
    return await confirm_proposal(app, proposal.token)


def _settle_elicited(
    app: DatacronApp, elicited: dict[str, Any], *, repair_skipped: bool
) -> dict[str, Any]:
    """Fit an elicited confirmation into the budget, or turn it into a refusal."""
    if elicited.get("mode") != "confirm":
        return elicited
    if repair_skipped:
        elicited["index_repair_skipped"] = True
    try:
        return _within_budget(app, elicited)
    except ContradictionBudgetError as exc:
        return _rejected(exc)


def _rejected(exc: ValueError) -> dict[str, Any]:
    """Describe an accepted form that could not be turned into a confirmation."""
    return {"elicitation_action": "rejected", "elicitation_reason": str(exc)}


class ContradictionBudgetError(ValueError):
    """Raised when a confirmation would not fit the caller's result budget."""


def _within_budget(app: DatacronApp, payload: dict[str, Any]) -> dict[str, Any]:
    """Return the confirmation, or refuse it for being larger than the budget allows.

    A confirmation carries the write call the caller is meant to execute, and that
    call carries the section's new content: the whole live section plus the block to
    append, byte for byte, with no excerpt limit. A long running journal section is
    measured in hundreds of kilobytes, and the transport serialises a result twice,
    once as text and once as structured content, so one confirmation could take the
    caller's whole context.

    Every other tool that returns vault bytes measures itself against the same
    budget; this one did not. Refusing is the right answer rather than truncating,
    because the payload is an exact write call and a truncated one would corrupt the
    note it is applied to.
    """
    budget = app.settings.max_result_tokens * TOKEN_ESTIMATE_CHARS_PER_TOKEN
    size = rendered_size(payload)
    if size <= budget:
        return payload
    raise ContradictionBudgetError(
        f"the confirmation renders to {size} characters against a budget of {budget}; "
        "target a lower-level heading so the section it rewrites is smaller, or raise "
        "DATACRON_MAX_RESULT_TOKENS"
    )


def _client_supports_form_elicitation(ctx: Context[Any, Any] | None) -> bool:
    """Return whether the initialized client declared form elicitation."""
    if ctx is None:
        return False
    if not ctx.session.can_send_request:
        return False
    client_params = ctx.session.client_params
    if client_params is None or client_params.capabilities.elicitation is None:
        return False
    return client_params.capabilities.elicitation.form is not None
