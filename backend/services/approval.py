"""Approval gate for the AI edit tools (Phase 2).

Split out of ``services/ai_edit_tools.py`` (LF-B6): the pending-approval
registry, ``ApprovalRequest`` and the decision-result formatter. The edit-
tool session layer stays in ``ai_edit_tools`` and is reached through that
module object (``ai_edit_tools.<name>``) so patches on their owner stay
live.
"""
from __future__ import annotations

# ── Approval gate (Phase 2) ────────────────────────────────────────────
#
# Plan law: the gate NEVER approves-routes on failure — a call with new
# validation errors kicks back immediately (Phase 1 behavior), no card
# exists. Only a validated write suspends. Implementation is in-request
# (plan §97): the chat request stays open, the decision POST resolves an
# asyncio.Future, timeout auto-declines with an honest reason. No parked
# state, no serialized replay.

import asyncio
from collections import OrderedDict
import os as _os
import uuid as _uuid

from services import ai_edit_tools

APPROVAL_TIMEOUT_SECONDS = float(_os.environ.get("KWC_EDIT_APPROVAL_TIMEOUT", "90"))

# approvalId -> ApprovalRequest. One pending approval per chat request at
# a time is enforced by the CALLER (chat_proxy serializes cards), not here
# — the registry is a dumb mailbox so the decision endpoint can stay
# stateless w.r.t. sessions.
_pending_approvals: dict[str, "ApprovalRequest"] = {}

# Decided approval ids that have been removed from _pending_approvals
# (bounded): lets the decision endpoint answer 'already_decided' instead
# of 'not_found' when a second POST races the loop's cleanup. See
# remove_approval().
_decided_approvals: "OrderedDict[str, None]" = OrderedDict()
_DECIDED_TOMBSTONES_MAX = 256


class ApprovalRequest:
    """One suspended validated write awaiting the user's decision.

    Lives for the lifetime of the chat request that created it (in-request
    suspension, plan §97): the loop awaits :meth:`wait_or_stop`; the
    decision endpoint calls :meth:`decide`, which re-validates an approve
    against the frontend's latest files BEFORE committing and resolving
    the future. A declined/invalidated op is never committed.
    """

    def __init__(self, name: str, op: dict, result: dict,
                 session: "EditSession", request_id: str | None) -> None:
        self.approval_id = _uuid.uuid4().hex
        self.name = name
        self.op = op
        self.result = result        # prepared result (validated at prepare)
        self.session = session
        self.request_id = request_id
        self.resolved = False       # guards double-decision (double-click)
        # The loop running the chat request that owns this suspension.
        # Decisions may arrive on a DIFFERENT loop (TestClient per-request
        # portals; anything multi-loop), so set_result must be scheduled
        # threadsafe onto the owning loop — a cross-loop set_result never
        # wakes the waiter.
        self.loop = asyncio.get_running_loop()
        self.future: asyncio.Future = self.loop.create_future()
        self.created_at = asyncio.get_running_loop().time()

    def _settle(self, payload: dict) -> None:
        if not self.future.done():
            self.future.set_result(payload)

    def card_payload(self) -> dict:
        """What the frontend polls and renders as the approval card.
        ``timeoutSeconds`` is SECONDS REMAINING (backend clock is the
        single source of truth; the frontend countdown just displays it)."""
        elapsed = self.loop.time() - self.created_at
        return {
            "approvalId": self.approval_id,
            "file": self.result.get("file", ""),
            "op": self.result.get("op", self.name),
            "summary": self.result.get("summary", ""),
            "diff": self.result.get("diff"),
            "advisories": self.result.get("advisories", []),
            "timeoutSeconds": max(0.0, round(APPROVAL_TIMEOUT_SECONDS - elapsed, 1)),
        }

    def decide(self, decision: str, reason: str = "",
               context_files: dict | None = None) -> dict:
        """Resolve from the decision endpoint.

        Returns an endpoint-facing dict: ``{'status': 'ok'}`` when the
        decision was recorded (and, for approve, committed), or
        ``{'status': 'already_decided'|'not_found'}``, or
        ``{'status': 'invalidated', ...}`` when an approve could not be
        re-applied cleanly to the latest state — the card re-renders and
        the user can still decline.
        """
        if self.resolved:
            return {"status": "already_decided"}
        if decision == "approve":
            outcome = self.session.revalidate_and_commit(self.op, context_files)
            # Only a hard ERROR invalidates. 'applied_with_advisory' is a
            # COMMIT (live bug 2026-09-26: every gcode_macro rename
            # invalidated on approve — the rename earns a
            # rename_existing/unknown-gcode advisory, decide() compared
            # status != 'applied', and the user saw the generic "config
            # changed since this proposal" with the config unchanged).
            # Law: advisories ride the card for the user; approval IS the
            # confirmation. prepare/execute/auto-approve all gate on
            # == "error" — decide() must not drift.
            if outcome["status"] == "error":
                # Decision NOT accepted (plan): config moved under the
                # card. Loop keeps waiting; the card shows the reason.
                return {
                    "status": "invalidated",
                    "reason": outcome.get("error", "config changed since this proposal"),
                    "newErrors": outcome.get("newErrors", []),
                }
            self.resolved = True
            payload = {"decision": "approved",
                       "summary": outcome.get("summary", self.result.get("summary", "")),
                       # The gated advisories of THIS op (2026-09-30).
                       # outcome comes from a delta-gated apply, but its
                       # ``details`` record is rebuilt through
                       # apply_no_gate (a newText helper that runs NO
                       # validation), so details['advisories'] is always
                       # empty. The model-facing result must not read the
                       # escalation's input from there. The rename fields
                       # ride along for the same reason: the post-rename
                       # stale-caller directive needs them and they are on
                       # the gated result, not on ``details``.
                       "advisories": outcome.get("advisories", []),
                       "renamed_from": outcome.get("renamed_from", ""),
                       "renamed_to": outcome.get("renamed_to", ""),
                       # Same reasoning: the post-create include directive
                       # needs it and it is on the gated result (2026-10-12).
                       "needs_include": outcome.get("needs_include", ""),
                       "details": outcome["details"], "reason": ""}
        else:
            self.resolved = True
            payload = {"decision": "declined", "reason": reason}
        try:
            self.loop.call_soon_threadsafe(self._settle, payload)
        except RuntimeError:
            # Owning loop already gone (chat request aborted/closed):
            # nothing left to wake; the suspension dies with the request.
            pass
        return {"status": "ok"}

    async def wait_or_stop(self, timeout: float,
                           stop_event: "asyncio.Event | None") -> dict:
        """Await the decision; auto-decline honestly on timeout, and wake
        promptly when the user aborts the chat request.

        Poll-based by deliberate choice: ``asyncio.wait`` over a shielded
        future + stop task was proven NOT to resume in the real request
        context (TestClient anyio-portal repro, 2026-09-14) while plain
        polling on the owning loop resumed correctly. A 50ms tick over a
        <=90s window is negligible load and immune to shield/wait quirks.
        """
        import time as _time

        end = _time.monotonic() + timeout
        while True:
            if self.future.done():
                return self.future.result()
            if stop_event is not None and stop_event.is_set():
                return {"decision": "declined",
                        "reason": "user cancelled the request"}
            remaining = end - _time.monotonic()
            if remaining <= 0:
                # Final re-check: a decision landing between the last
                # poll and timeout expiry already COMMITTED — it must
                # win, or the commit orphans (loop says 'timeout',
                # state says 'approved').
                if self.future.done():
                    return self.future.result()
                # Review fix 2026-09-26: decide() commits BEFORE
                # _settle is scheduled via call_soon_threadsafe, so on
                # the multi-loop case `resolved` can be True (change
                # already committed) while the future is not yet done.
                # Return 'timeout' only when no decision was taken at
                # all; otherwise wait briefly for the settle to land.
                if self.resolved:
                    settle_deadline = _time.monotonic() + 2.0
                    while not self.future.done() and _time.monotonic() < settle_deadline:
                        await asyncio.sleep(0.05)
                    if self.future.done():
                        return self.future.result()
                return {"decision": "timeout", "reason": ""}
            await asyncio.sleep(min(0.05, remaining))


def create_approval(name: str, op: dict, result: dict,
                    session: "EditSession",
                    request_id: str | None = None) -> ApprovalRequest:
    req = ApprovalRequest(name, op, result, session, request_id)
    _pending_approvals[req.approval_id] = req
    return req


def get_approval(approval_id: str) -> ApprovalRequest | None:
    return _pending_approvals.get(approval_id)


def find_approval_for_request(request_id: str) -> ApprovalRequest | None:
    for ar in _pending_approvals.values():
        if ar.request_id == request_id and not ar.resolved:
            return ar
    return None


def remove_approval(approval_id: str) -> None:
    # Tombstone (review 2026-09-29): the loop removes the entry the moment
    # its decision resolves, so a SECOND decision POST racing the request's
    # completion got 'not_found' while the same double-click a millisecond
    # earlier got 'already_decided' (flaky test_double_decision_rejected:
    # ~1/6). A decided id never becomes undecided — answer honestly from
    # the tombstone. Bounded LRU, no unbounded growth.
    _decided_approvals[approval_id] = None
    while len(_decided_approvals) > _DECIDED_TOMBSTONES_MAX:
        _decided_approvals.popitem(last=False)
    _pending_approvals.pop(approval_id, None)


def was_decided(approval_id: str) -> bool:
    """True when this id was decided and already removed from pending."""
    return approval_id in _decided_approvals


def format_approval_result(name: str, decision: dict) -> tuple[str, dict | None]:
    """Lean model-facing tool result for a resolved approval.

    Returns (content, edit_details-or-None). edit_details is set ONLY on
    approval (the staged-edit stack must not carry an unapproved change).
    """
    kind = decision.get("decision")
    if kind == "approved":
        details = decision.get("details")
        # Advisories come from the DECISION payload (the gated result of
        # the re-validated op); the details record cannot supply them —
        # see ApprovalRequest.decide(). Fall back to it only defensively.
        advisories = (decision.get("advisories")
                      or (details or {}).get("advisories") or [])
        # 2026-09-30 live bug: this result used to be the bare approval
        # sentence. prepare() builds the full advisory block AND the
        # RUNTIME FAILURE escalation, but _run_approval_gate discards that
        # content (it is only used for the kickback branch), so on the
        # PRODUCT path the model was never told anything about what it had
        # just staged — a G2/G3 CIRCLE_HOME macro came back advisory-free
        # after approval, the model closed with "macro added", and
        # [gcode_arcs] was never added. Same shape as the 09-27
        # stale-caller miss. The approved result now carries the SAME
        # advisory block and directives as _lean_success_content; only the
        # STAGED/APPROVED sentence differs, so the two write paths cannot
        # drift again.
        content = f"{name} applied — {decision.get('summary', '')}"
        # R1: same realized-change block as _lean_success_content — the
        # gate path is the PRODUCT path, so a swallowed line must be as
        # visible after approval as it is on auto-approve (drift law).
        content += ai_edit_tools._realized_change_block(
            (details or {}).get("op", ""), (details or {}).get("diff"))
        runtime = ai_edit_tools._runtime_section_directive({"advisories": advisories},
                                             approved=True)
        if advisories:
            content += ai_edit_tools._advisory_lines(advisories)
            if not runtime:
                content += "\nAdvisories do not block the staged change."
        content += (
            "\nThe user APPROVED this change. It is staged for their review "
            "(not saved until they use the save menu)."
        )
        if runtime:
            content += "\n\n" + runtime
        stale = ai_edit_tools._stale_callers_directive(
            {"renamed_from": decision.get("renamed_from", ""),
             "renamed_to": decision.get("renamed_to", "")}, advisories)
        if stale:
            content += "\n\n" + stale
        incl = ai_edit_tools._include_needed_directive(
            {"needs_include": decision.get("needs_include", "")})
        if incl:
            content += "\n\n" + incl
        return content, details
    if kind == "timeout":
        return (
            f"{name} NOT APPROVED — the user did not respond within "
            f"{int(APPROVAL_TIMEOUT_SECONDS)} seconds. The change is NOT "
            "staged. Do not retry the same change on your own; in your "
            "reply, briefly tell the user the change was not applied and "
            "ask them directly what they would like to do.",
            None,
        )
    reason = decision.get("reason")
    # The reason is user-supplied OR mechanical (request-cancel); a
    # neutral label never misquotes the human.
    reason_part = f" Reason given: {reason}." if reason else ""
    return (
        f"{name} NOT APPROVED — the user reviewed the change and chose "
        "not to apply it. The change is NOT staged and nothing was "
        "written. This is a decision by the human, not an error on your "
        f"call and not a validation failure.{reason_part} In your reply, "
        "tell the user plainly in one sentence that the change was not "
        "applied, then END WITH A DIRECT QUESTION asking how they want to "
        "proceed (different value, skip it, or something else). Do not "
        "retry the same change on your own and do not restate your "
        "earlier plan.",
        None,
    )