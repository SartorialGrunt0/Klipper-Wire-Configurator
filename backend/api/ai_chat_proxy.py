"""/ai/chat orchestration (LF-B1 split from api.ai_routes).

The chat_proxy tool loop, its loop budgets, the disconnect probe and the
fire-and-forget native-tools probe spawn (the conftest seam lives here).
The /ai/chat route shell stays in api.ai_routes.
"""

import asyncio
import json
import logging
import time
import httpx
from fastapi import Request
from services.ai_context_overflow import CONTEXT_OVERFLOW_ERROR_CODE, CONTEXT_OVERFLOW_MESSAGE, is_context_overflow_error, preflight_overflow
from services.ai_draft_apply import extract_config_code_blocks
from services.ai_edit_tools import EDIT_NUDGE_TEXT, EDIT_NUDGE_TEXT_NATIVE, EDIT_TOOL_NAMES, EditSession, cap_grant_per_applied_write
from api import ai_prompts, ai_provider_payload, ai_tool_parsing  # owner modules (late-bound cross calls)
from api import ai_routes  # models / control-route registries (late-bound)
ChatRequest = ai_routes.ChatRequest  # alias-bind: def-line annotations / except clauses
AiProvider = ai_routes.AiProvider  # alias-bind: def-line annotations / except clauses
ChatStoppedError = ai_routes.ChatStoppedError  # alias-bind: def-line annotations / except clauses
logger = logging.getLogger("kwc.ai")  # same singleton logger object as api.ai_routes



MAX_MCP_TOOL_TURNS = 10


# With the write tools on, multi-edit requests chain read->edit->retry
# round-trips; 10 exhausted too early (plan Phase 1). Raised 20 -> 50
# (2026-10-16 large-edit rework): a 62-section request batched via ops[]
# needs ~15-25 CALLS; 20 turned the cap itself into the early-exit the
# user saw. The runaway guard is now the thrash budget + the absolute
# per-request op ceiling below, not the turn cap.
MAX_MCP_TOOL_TURNS_EDIT = 50


# Work-earned cap credit (2026-10-26): this flat cap stays FULLY
# chargeable to everything (reads, searches, failed writes), but each
# config_edit/config_write call that applied at least one op raises the
# cap for the rest of the request (cap_grant_per_applied_write(),
# default +5/call, KWC_CAP_GRANT_PER_APPLIED_WRITE; 0 = flat A/B arm).
# The 160-section dogfood proved the flat number charges correct work:
# two runs died at exactly 50 mid-batch (live log 2026-10-26). Guarding
# against a runaway stays the thrash budget + _identical_failures +
# MAX_TOOL_OPS_PER_REQUEST below, none of which the credit relaxes.
# Per-message tool-call slice bound (the `tool_calls[:N]` execution
# window). Non-edit requests stay at 10; an edit-capable request gets 20
# per message so one batched multi-edit turn is never silently truncated.
MAX_TOOL_CALLS_PER_MESSAGE = MAX_MCP_TOOL_TURNS


MAX_TOOL_CALLS_PER_MESSAGE_EDIT = 20


# Invisible runaway ceiling: absolute executed tool-call cap per request.
# Never announced to the model (budget pressure stays invisible until the
# thrash budget itself is spent); hitting it is a harness bug worth a
# log line, not a budget the model is expected to plan around.
MAX_TOOL_OPS_PER_REQUEST = 500


# When a model ends its turn with only a tool call and no visible text
# (tool-loop exhaustion, an unparseable call format, or a final tool-only
# response), re-prompt it without tools to force a direct text answer.
EMPTY_REPROMPT_LIMIT = 2


# Reasoning-enabled local builds (llama.cpp --reasoning-budget) spend part of
# the completion budget on hidden tokens that never become visible content.
# A low max_tokens can exhaust the whole budget invisibly and come back
# empty with finish_reason=length. When re-prompting, give local providers
# at least this much room so the hidden prefix + the real answer both fit.
EMPTY_REPROMPT_MAX_TOKENS = 4096




def _spawn_native_tools_probe(key: tuple, api_url: str, model: str,
                              api_key: str) -> None:
    """Fire-and-forget, deduped per (url, model) for the process lifetime.
    The model is already loaded (this is first real use), so the two
    max_tokens=1 calls are cheap prefill — the per-model probe-only law
    against boot-thrash is honoured by construction."""
    if key in ai_provider_payload._NATIVE_TOOLS_PROBE_PENDING:
        return
    ai_provider_payload._NATIVE_TOOLS_PROBE_PENDING.add(key)

    async def _run() -> None:
        try:
            await ai_provider_payload._probe_native_tools_support(key, api_url, model, api_key)
        finally:
            ai_provider_payload._NATIVE_TOOLS_PROBE_PENDING.discard(key)

    asyncio.get_running_loop().create_task(_run())






async def _client_disconnected(request: Request) -> bool:
    """True when the HTTP client has gone away mid-request.

    The tool loop is expensive (a slow provider can spend minutes per
    turn) and nothing else cancels it: without this check an abandoned
    request keeps looping up to ``turn_cap`` (50 on the edit arm),
    holding the single-slot local router for hours after the harness or
    the browser gave up (observed: SIMTOOL-02 r5/r5b, 2026-11-14).
    Detection must never be the thing that kills a request — any error
    from the transport layer means 'keep going'.
    """
    try:
        return bool(await request.is_disconnected())
    except Exception:  # noqa: BLE001 — detection is advisory only
        return False


async def chat_proxy(req: ChatRequest, request: Request):
    """Proxy chat messages to the user's configured API provider."""
    # ── Tool-mediated config editing session ──
    # Request-scoped: seeded from the user-config mirror as a FLOOR with
    # this request's contextFiles layered on top per-file (drafts win),
    # stacked edits returned as pendingEdits. No per-conversation draft
    # store by design. Without any files there is nothing to edit — tools
    # stay unadvertised. Product behavior since the Phase-6 flag removal
    # (2026-09-24): only an explicit editTools=False (harness read-only
    # arm) disables the session.
    #
    # Floor, not fallback (live report 2026-10-10): since the frontend
    # retired the context-file picker (2026-10-03), contextFiles carries
    # ONLY the unsaved drafts. Seeding from it exclusively meant that the
    # moment ANY file went dirty — a manual edit, or an AI-created file the
    # user approved (approved ≠ saved) — the session shrank to just the
    # draft files, and every config_edit on printer.cfg kicked back
    # "File 'printer.cfg' is not in the project. Known files:
    # mainsail.cfg." while read_user_config read the same file off disk two
    # turns earlier (ai_chat.log 22:06 trace, chat-1791695178806). Same
    # floor shape as list_hardware below; the mirror never overrides a
    # draft, so unsaved edits still win and approval re-validation still
    # checks against the client's latest text.
    edit_enabled = req.editTools is not False
    edit_session: EditSession | None = None
    if edit_enabled:
        seed: dict[str, dict] = {}
        try:
            seed.update(ai_provider_payload._mirror_user_config_files())
        except Exception:
            # TRIDENT-16: a raising/empty mirror must not 500 the chat nor
            # silently drop the drafts — arm from contextFiles alone.
            logger.warning("Mirror seed failed | arming from contextFiles only",
                           exc_info=True)
        for name, meta in (req.contextFiles or {}).items():
            seed[name] = meta
        if seed:
            try:
                edit_session = EditSession(seed)
                if not edit_session.has_files():
                    edit_session = None
            except Exception:
                logger.exception("Edit session seed failed | edit tools disabled for request")
                edit_session = None
    edit_capable = edit_session is not None

    # ── Model-triggered edit skill gate ──
    # Write tools start HIDDEN whenever a session exists; they unlock when
    # the model calls load_skill itself (mechanical evidence in message
    # history — never a verb heuristic). Same-turn unlock: every provider
    # payload below re-resolves tools from _skill_state, which flips as
    # soon as the load_skill result lands. Product behavior since the
    # Phase-6 flag removal (2026-09-24); the harness can force the
    # unlocked arm per request via editSkill=True.
    _skill_state = {'active': (
        ai_prompts.EDIT_SKILL_NAME in req.loadedSkills or ai_prompts._load_skill_active(req.messages)
    )}
    # W0 sticky activation: loadedSkills is derived by the client from
    # this conversation's stored tool trace — the lean replay strips native
    # tool_calls, so the scan above alone re-closes the gate on every
    # follow-up turn. The flag only changes the STARTING state of a request;
    # the mid-loop load_skill handler and _skill_gate_closed stay untouched.
    # Harness A/B: --force-skill-active forces activation evidence WITHOUT
    # requiring a live load_skill call (grades tool-call traces directly).
    if edit_capable and getattr(req, 'editSkill', None) is True:
        _skill_state['active'] = True
    # W4-R2: which knowledge skills are loaded for this conversation?
    # Client flag OR mechanical trail evidence (text protocol writes its
    # tool-result marker into content). The seam re-injects the STICKY
    # ones only (registry law). Knowledge loads NEVER touch _skill_state —
    # the write gate belongs to config-editing alone.
    _loaded_knowledge_skills = [
        name for name in ai_prompts._SKILL_REGISTRY
        if not ai_prompts._SKILL_REGISTRY[name]["gates_write"]
        and (name in req.loadedSkills
             or ai_prompts._skill_load_in_trail(req.messages, name))
    ]
    # Lazy macro gate (registry `gates_tools`): validate_macro/simulate_macro
    # advertise ONLY while macro-authoring is loaded — same evidence as the
    # sticky-body seam (client flag OR mechanical trail), so Invariant A
    # holds by construction: the rulebook re-rides exactly when the tools do.
    _macro_skill_state = {'active': (
        ai_prompts.MACRO_SKILL_NAME in req.loadedSkills
        or ai_prompts._skill_load_in_trail(req.messages, ai_prompts.MACRO_SKILL_NAME)
    )}
    # skill name -> the state dict its `gates_tools` ride on. The mid-loop
    # load_skill arm flips through THIS map, so adding a skill with
    # `gates_tools` needs one registry entry plus one line here — never a
    # dispatch branch.
    _gated_skill_state: dict[str, dict] = {ai_prompts.MACRO_SKILL_NAME: _macro_skill_state}

    def _skill_gate_closed() -> bool:
        """True while the session's write tools stay locked behind
        load_skill (only meaningful when a session exists)."""
        return not _skill_state['active']

    _native_tools = ai_provider_payload._resolve_native_tools(
        req.apiProvider, req.apiUrl, req.toolProtocol,
        edit_capable=edit_capable,
        skill_active=_skill_state['active'],
        macro_skill_active=_macro_skill_state['active'])
    # Native-turn head trim (2026-11-22): the catalog rides the head only
    # where it is the model's ONLY channel — a text turn, an endpoint
    # detected tools-blind, or a forced A/B arm. AUTO (nativeCatalog None)
    # reads the verdict cache; a still-unknown local endpoint gets its
    # delta probe fired in the background (never blind without proof).
    _native_mode = _native_tools is not None
    _blind = (ai_provider_payload._native_tools_blind(req.apiUrl, req.model)
              if _native_mode else None)
    if req.nativeCatalog is not None:
        _tools_catalog = req.nativeCatalog
    else:
        _tools_catalog = not _native_mode or _blind is True
    if (_native_mode and req.nativeCatalog is None
            and req.toolProtocol == "auto" and _blind is None
            and req.apiProvider == AiProvider.openai_compatible):
        _spawn_native_tools_probe(ai_provider_payload._url_model_key(req.apiUrl, req.model),
                                  req.apiUrl, req.model,
                                  ai_provider_payload._resolve_api_key(req.apiKey, req.apiUrl))

    messages = ai_prompts._prepare_messages(req.messages,
                                 edit_capable=edit_capable,
                                 skill_active=_skill_state['active'],
                                 macro_skill_active=_macro_skill_state['active'],
                                 context_files=req.contextFiles,
                                 context_references=req.context_references,
                                 # Invariant A (atomic armament): the body
                                 # re-injects exactly when this request
                                 # starts armed with the write surface —
                                 # active skill state AND a session.
                                 inject_edit_skill_body=(
                                     edit_capable and _skill_state['active']),
                                 # W4-R2: sticky knowledge bodies re-ride the
                                 # trailing seam while their skill is loaded.
                                 loaded_skills=_loaded_knowledge_skills,
                                 # W6: re-deliver the client's action record
                                 # verbatim (never interpreted here).
                                 work_ledger=req.workLedger,
                                 work_ledger_current_turn=req.workLedgerCurrentTurn,
                                 native_mode=_native_mode,
                                 tools_catalog=_tools_catalog)

    # ── Log request summary ──
    msg_count = len(messages)
    system_msgs = [m for m in messages if m.get("role") == "system"]
    non_system_msgs = [m for m in messages if m.get("role") != "system"]
    total_chars = sum(len(str(m.get("content", ""))) for m in messages)
    system_chars = sum(len(str(m.get("content", ""))) for m in system_msgs)
    query_chars = sum(len(str(m.get("content", ""))) for m in non_system_msgs)
    logger.info(
        "Chat request | provider=%s model=%s msgs=%d (sys=%d user=%d) chars=%d (system=%d query=%d) requestId=%s",
        req.apiProvider.value if hasattr(req.apiProvider, 'value') else req.apiProvider,
        req.model, msg_count, len(system_msgs), len(non_system_msgs),
        total_chars, system_chars, query_chars,
        req.requestId or "none",
    )

    # Local providers don't require an API key. The check runs against the
    # RESOLVED key: a masked browser session legitimately sends '' while a
    # key sits on disk.
    if not ai_routes._is_local_provider(req.apiProvider, req.apiUrl) and \
            not ai_provider_payload._resolve_api_key(req.apiKey, req.apiUrl):
        return {"error": "AI settings not configured. Please configure your API key in settings."}

    # ── W8 pre-flight overflow refusal ──
    # `messages` here is the FULLY-assembled prompt (system prompt, printer
    # memory, transcript, references, skill body) — the only place the true
    # size is known. Refuse an obviously-over request before the provider
    # round-trip: llama.cpp may hang rather than error (no response timeout
    # anywhere in this path by design), and even a clean 400 is a wasted
    # slot on a single-parallelism local router. The window comes from the
    # client's W7 probe; unknown = silent pass-through, provider decides.
    # PR #43 review F9: the native tools payload occupies the SAME window
    # (resolved first, handed to the pre-flight) — counting only the
    # messages understated an edit-armed request by ~8k tokens.
    # Tool protocol: native function calling is the DEFAULT for every
    # provider (see _resolve_native_tools). toolProtocol="text" forces the
    # ```tool fallback; the loop still regex-extracts text calls when a
    # native server ignores the tools array, so degradation is graceful.
    native_tools = ai_provider_payload._resolve_native_tools(req.apiProvider, req.apiUrl, req.toolProtocol,
                                         edit_capable=edit_capable,
                                         skill_active=_skill_state['active'],
                                         macro_skill_active=_macro_skill_state['active'])
    overflow = preflight_overflow(messages, req.knownContextWindow,
                                  tools=native_tools)
    if overflow is not None:
        logger.warning(
            "Pre-flight overflow refusal | est=%d window=%d requestId=%s",
            overflow["estimatedPromptTokens"], overflow["contextWindow"],
            req.requestId or "none",
        )
        return overflow

    # Build headers based on provider (shared with the /ai/models proxy).
    headers = ai_provider_payload._provider_auth_headers(
        req.apiProvider.value if hasattr(req.apiProvider, "value") else req.apiProvider,
        req.apiUrl,
        ai_provider_payload._resolve_api_key(req.apiKey, req.apiUrl),
    )

    # native_tools was resolved before the pre-flight above (F9) and is
    # reused by the request build and the tool loop.

    # ── Stop-event registration ──
    stop_event = None
    if req.requestId:
        stop_event = asyncio.Event()
        ai_routes._chat_stop_events[req.requestId] = stop_event
        # The change set is reachable by request id from the first moment:
        # keep/undo happens DURING the loop as often as after it.
        ai_routes.register_edit_session(req.requestId, edit_session)
        # Progress registry (Phase 6.5.1/6.5.3): same lifecycle as the stop
        # event. startedAt drives elapsedMs; turns accumulate the per-turn
        # narration for harness grading (narrationTurns in the final
        # response); lastText dedupes identical consecutive emits.
        ai_routes._chat_progress[req.requestId] = {
            "turn": 0,
            "narration": "",
            "toolNames": [],
            "startedAt": time.monotonic(),
            "lastText": None,
            "turns": [],
        }
        logger.info(
            "Stop event registered | requestId=%s registry_size=%d",
            req.requestId, len(ai_routes._chat_stop_events),
        )

    timeout = httpx.Timeout(connect=15.0, read=None, write=120.0, pool=120.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            payload = ai_provider_payload._build_provider_payload(
                req.apiProvider, messages, req.model,
                max_tokens=req.maxTokens,
                temperature=req.temperature,
                tools=native_tools,
                merge_system=req.mergeSystemMessages,
                reasoning_effort=req.reasoningEffort,
            )

            current_content, current_data = await ai_provider_payload._query_provider(
                client, req.apiUrl, headers, payload, req.apiProvider,
                logger_context="initial",
                stop_event=stop_event,
            )
            usage_events: list[dict] = []
            initial_usage = ai_provider_payload._extract_usage_info(current_data)
            if initial_usage:
                initial_usage["context"] = "initial"
                usage_events.append(initial_usage)

            tool_turns = 0
            # Credit tracker for the work-earned cap extension (below):
            # write calls already paid into turn_cap.
            credited_write_calls = 0
            current_messages = list(messages)
            executed_tool_names: list[str] = []
            executed_tool_calls: list[dict] = []
            # Literal (name, args) keys of every guarded READ executed this
            # request — see REPEAT_GUARD_TOOLS. Reset per request by
            # construction (local to chat_proxy).
            read_ledger: set[str] = set()
            # Re-prompts issued to correct a malformed ```tool fence (see the
            # malformed tool-call guard in the loop below).
            malformed_reprompts = 0
            # Pre-edit verdict guard re-prompts (cap 1 — ack-guard style):
            # simulate-then-silently-fix amnesia, see _pre_write_verdict_miss.
            verdict_reprompts = 0
            # Mid-loop steers actually injected (2026-10-02) — the count
            # keys the provider log context and the response payload.
            steers_applied = 0

            # Edit-prose nudge budget (the nudge itself lives in the tool
            # loop's no-tool-calls branch — it must cover prose answers at
            # ANY turn: r6b found qwen3.5-9b calling read_user_config
            # legitimately, THEN answering with a ```cfg draft, which the
            # old pre-loop-only nudge missed).
            edit_nudges = 0

            # Ack-guard budget (Phase 6.5.2): a continue-intent promise
            # ("I'll now apply that…") with no tool call on an edit request
            # gets ONE injected execution directive. Cap 1 (Hermes caps at
            # 2): local-model ack loops make every extra re-prompt real
            # llama.cpp latency. Bookkeeping shaped like empty_reprompts;
            # surfaced as usage.ackReprompts.
            ack_reprompts = 0

            def _emit_progress(tool_names: list[str], narration: str) -> None:
                """Publish mid-loop progress for the poller (Phase 6.5.1).

                Call site law: AFTER tool-call extraction succeeds, BEFORE
                execution — only canonical loop state is published, and the
                narration is the turn's visible assistant text with the
                tool-call markup stripped (native: `content` beside
                tool_calls; text protocol: prose beside the call syntax).
                Hermes invariants: per-turn dedupe (identical consecutive
                text never re-emits), and progress NEVER touches
                final_content — a display bubble must not consume or
                replace the answer (#65919 class)."""
                if not req.requestId:
                    return
                entry = ai_routes._chat_progress.get(req.requestId)
                if entry is None:
                    return
                entry["turn"] = tool_turns + 1
                entry["toolNames"] = list(tool_names)
                entry["updatedAt"] = time.monotonic()
                if narration and narration != entry.get("lastText"):
                    entry["lastText"] = narration
                    entry["narration"] = narration
                    entry["turns"].append({
                        "turn": tool_turns + 1,
                        "narration": narration,
                        "toolNames": list(tool_names),
                    })

            turn_cap = (MAX_MCP_TOOL_TURNS_EDIT if edit_capable
                        else MAX_MCP_TOOL_TURNS)
            while True:
                # Work-earned cap credit (2026-10-26): every write CALL
                # that applied at least one op raises the edit arm's cap
                # by cap_grant_per_applied_write(). The flat cap stays
                # fully chargeable to reads/searches/failed writes, so a
                # model that never lands an edit still dies at 50; one
                # that is getting work done extends its own budget. The
                # 500-op runaway ceiling and the thrash budget below are
                # unchanged and cap the extension. CREDIT IS EARNED
                # BEFORE the cap is re-checked: the dogfood run committed
                # a batch on its 50th call — an exhausted write must
                # still buy its extension (a while-condition credit
                # would exit first and drop it).
                if (edit_capable and edit_session is not None
                        and edit_session.applied_write_calls
                        > credited_write_calls):
                    new_credit = (edit_session.applied_write_calls
                                  - credited_write_calls)
                    credited_write_calls = edit_session.applied_write_calls
                    turn_cap += cap_grant_per_applied_write() * new_credit
                    logger.info(
                        "Cap credit granted | applied write calls=%d "
                        "turn_cap=%d requestId=%s",
                        credited_write_calls, turn_cap,
                        req.requestId or 'none')
                if tool_turns >= turn_cap:
                    break
                if stop_event is not None and stop_event.is_set():
                    raise ChatStoppedError()
                # Orphan guard: if the client is gone, further turns are
                # pure waste — stop before another (possibly multi-minute)
                # provider call. See _client_disconnected.
                if await _client_disconnected(request):
                    logger.warning(
                        "Client disconnected mid tool-loop | stopping | "
                        "turns=%d executed_calls=%d requestId=%s",
                        tool_turns, len(executed_tool_calls),
                        req.requestId or 'none')
                    break
                # Invisible runaway ceiling (2026-10-16): an absolute
                # executed-call cap per request. NOT announced to the
                # model and NOT part of the thrash directive — reaching
                # 500 executed calls means the harness itself has a bug,
                # so log loudly and stop with what we have.
                if len(executed_tool_calls) >= MAX_TOOL_OPS_PER_REQUEST:
                    logger.error(
                        "Runaway ceiling hit | %d tool calls executed in "
                        "one request (requestId=%s) — stopping the loop; "
                        "this is a harness bug, not a budget",
                        len(executed_tool_calls), req.requestId or 'none',
                    )
                    break

                # ── Mid-loop steer injection (turn boundary) ──
                # A steer is user speech: it lands as the NEXT USER TURN,
                # never as a tool result and never as a system nudge. The
                # loop is already turn-by-turn, so the boundary is free —
                # nothing is cancelled mid-provider-call. The response the
                # model had already produced belongs to the previous
                # instruction, so it is dropped and the model answers the
                # steer instead.
                _steers = ai_routes._drain_steers(req.requestId)
                if _steers:
                    for _steer in _steers:
                        current_messages.append(
                            {"role": "user", "content": _steer})
                    if edit_session is not None:
                        # Deterministic ledger resets (see apply_steer):
                        # a steer is a NEW instruction about a target the
                        # model may already have written.
                        edit_session.apply_steer()
                    # The human bought another round: both budgets restart,
                    # or steering would be useless exactly when it is
                    # needed — after the model burned its writes driving
                    # the wrong way.
                    tool_turns = 0
                    # apply_steer() zeroed the session's credit counter;
                    # rebase the cap with it so the tracker and the cap
                    # never drift (the model re-earnes credit with the
                    # steer's new work — "the human bought another
                    # round", not "the human banked the old extension").
                    turn_cap = (MAX_MCP_TOOL_TURNS_EDIT if edit_capable
                                else MAX_MCP_TOOL_TURNS)
                    credited_write_calls = 0
                    steers_applied += len(_steers)
                    _progress_entry = ai_routes._chat_progress.get(req.requestId)
                    if _progress_entry is not None:
                        _progress_entry.setdefault("steers", []).append(
                            {"turn": steers_applied, "text": _steers[-1]})
                    logger.info(
                        "Steer injected | requestId=%s count=%d turn=%d "
                        "preview=%s",
                        req.requestId, len(_steers), steers_applied,
                        _steers[-1][:120].replace("\n", " "),
                    )
                    _steer_payload = ai_provider_payload._build_provider_payload(
                        req.apiProvider, current_messages, req.model,
                        max_tokens=req.maxTokens,
                        temperature=req.temperature,
                        tools=native_tools,
                        merge_system=req.mergeSystemMessages,
                        reasoning_effort=req.reasoningEffort,
                    )
                    current_content, current_data = await ai_provider_payload._query_provider(
                        client, req.apiUrl, headers, _steer_payload,
                        req.apiProvider,
                        logger_context=f"steer-{steers_applied}",
                        stop_event=stop_event,
                    )
                    _steer_usage = ai_provider_payload._extract_usage_info(current_data)
                    if _steer_usage:
                        _steer_usage["context"] = f"steer-{steers_applied}"
                        usage_events.append(_steer_usage)
                    continue

                # Native function calls come from the structured response body
                # (OpenAI tool_calls / Anthropic tool_use blocks); otherwise
                # fall back to regex extraction from the response text.
                native_calls = ai_provider_payload._extract_native_tool_calls(req.apiProvider, current_data)
                tool_calls = native_calls or ai_tool_parsing._extract_tool_calls(current_content)
                if not tool_calls:
                    # ── Malformed tool-call guard ──
                    # A ```tool fence that failed to parse (or an unterminated
                    # fence) is unambiguous tool intent — without this, the
                    # loop sees "no tool calls, non-empty text", stops, and
                    # the raw broken markup leaks into the chat bubble. Issue
                    # ONE format-correction re-prompt (never quoting the
                    # broken call — REPAIR-01) instead of terminating.
                    if (
                        malformed_reprompts < ai_tool_parsing.MALFORMED_TOOL_REPROMPT_LIMIT
                        and ai_tool_parsing._malformed_tool_call_detected(current_content, tool_calls)
                    ):
                        malformed_reprompts += 1
                        tool_turns += 1
                        # THRASH charge: a format-correction round-trip is
                        # spent work, whatever it produces (2026-10-16).
                        if edit_session is not None:
                            edit_session.charge_waste()
                        logger.warning(
                            "Malformed tool call | re-prompting with format "
                            "correction (%d/%d) preview=%s",
                            malformed_reprompts, ai_tool_parsing.MALFORMED_TOOL_REPROMPT_LIMIT,
                            current_content[:120].replace("\n", " "),
                        )
                        current_messages.append({
                            "role": "user",
                            "content": ai_tool_parsing.MALFORMED_TOOL_FORMAT_FEEDBACK,
                        })
                        malformed_payload = ai_provider_payload._build_provider_payload(
                            req.apiProvider, current_messages, req.model,
                            max_tokens=req.maxTokens,
                            temperature=req.temperature,
                            tools=native_tools,
                            merge_system=req.mergeSystemMessages,
                            reasoning_effort=req.reasoningEffort,
                        )
                        current_content, current_data = await ai_provider_payload._query_provider(
                            client, req.apiUrl, headers, malformed_payload, req.apiProvider,
                            logger_context=f"malformed-reprompt-{malformed_reprompts}",
                            stop_event=stop_event,
                        )
                        malformed_usage = ai_provider_payload._extract_usage_info(current_data)
                        if malformed_usage:
                            malformed_usage["context"] = f"malformed-reprompt-{malformed_reprompts}"
                            usage_events.append(malformed_usage)
                        continue
                    # ── Edit-prose nudge ──
                    # Edit request + write tools armed + prose answer (no
                    # tool call): prose edits are INERT — old draft-text
                    # semantics must not silently resume. Correction
                    # re-prompt (max 3 — the `edit_nudges < 3` gate below;
                    # log lines count up to edit-nudge-3), same escalation
                    # style as the malformed guard. Pure Q&A never matches
                    # this gate.
                    if (edit_session is not None
                            and ai_prompts._is_edit_request(req.messages)
                            # Nudge ONLY on mechanical evidence of an inert
                            # draft: (a) the write trace ENDED on a
                            # CORRECTABLE kickback (r4 give-up; r5
                            # multi-part give-up hiding behind a staged
                            # first half), or (b) the final answer CONTAINS
                            # a fenced cfg block — the inert-draft shape
                            # (r6: create succeeded, include re-drafted as
                            # prose cfg after the tool-side include
                            # failed). A staged change never proves the
                            # whole intent is covered; a cfg block in prose
                            # always proves inert drafting.
                            # NOT nudged on bare outcome=None: Q20 r3/B
                            # (2026-09-16) proved the verb+target heuristic
                            # misfires on pure Q&A ("which command SAVES
                            # ... into the config file") — the model
                            # ANSWERED correctly and the nudge gaslit it
                            # into "tell me what change you want". Prose
                            # with no draft and no write attempt is treated
                            # as an answer/refusal (r8 refusal-wins
                            # philosophy); user_gated refusals likewise
                            # protected.
                            and (
                                edit_session.last_write_outcome
                                == 'correctable'
                                or (bool(extract_config_code_blocks(
                                        current_content))
                                    # An honest user-gated outcome (decline,
                                    # timeout, stop, duplicate target) often
                                    # still illustrates with a ```cfg block;
                                    # nudging THAT pressure-cooks the model
                                    # into re-attempting an explicit user
                                    # decision. Refusal wins. (The commented-
                                    # param refusals this clause originally
                                    # guarded were removed 2026-09-20.)
                                    # 'budget' (thrash budget spent) is the
                                    # same shield: the loop just told the
                                    # model to rework/report, so a cfg block
                                    # in that final answer is the report,
                                    # not an inert draft to nudge back.
                                    and edit_session.last_write_outcome
                                    not in ('user_gated', 'budget')
                                    # Echo guard (native-mode traces
                                    # 2026-09-17): after an APPROVED write
                                    # models re-quote the staged section in
                                    # a ```cfg block to show it. Structural
                                    # test — a block whose config lines all
                                    # exist in the working state is a
                                    # display echo; only content absent
                                    # from the project is an inert draft.
                                    # (outcome=='correctable' above still
                                    # nudges unconditionally.)
                                    and edit_session.has_inert_draft(
                                        extract_config_code_blocks(
                                            current_content)))
                            )
                            and edit_nudges < 3):
                        edit_nudges += 1
                        logger.info(
                            "Edit prose response nudged | attempt=%d turn=%d content_chars=%d",
                            edit_nudges, tool_turns, len(current_content),
                        )
                        if current_content.strip():
                            clean_prior = ai_tool_parsing._strip_tool_markup(current_content)
                            if clean_prior:
                                current_messages.append(
                                    {"role": "assistant", "content": clean_prior})
                        current_messages.append({
                            "role": "user",
                            # Protocol-aware nudge: the fence format law in
                            # EDIT_NUDGE_TEXT is text-protocol only. Under
                            # native function calling it actively breaks
                            # template-trained models (live native traces
                            # 2026-09-17: gemma-4-12b replied "I cannot use
                            # that specific fence format... my instructions
                            # require me to use the internal tool calling
                            # system"). Native arm keeps the argument
                            # shapes, drops the fence law.
                            "content": (ai_prompts._LOAD_SKILL_NUDGE_TEXT
                                        if _skill_gate_closed()
                                        else EDIT_NUDGE_TEXT_NATIVE
                                        if native_tools is not None
                                        else EDIT_NUDGE_TEXT),
                        })
                        nudge_payload = ai_provider_payload._build_provider_payload(
                            req.apiProvider, current_messages, req.model,
                            max_tokens=req.maxTokens,
                            temperature=req.temperature,
                            tools=native_tools,
                            merge_system=req.mergeSystemMessages,
                            reasoning_effort=req.reasoningEffort,
                        )
                        current_content, current_data = await ai_provider_payload._query_provider(
                            client, req.apiUrl, headers, nudge_payload,
                            req.apiProvider,
                            logger_context=f"edit-nudge-{edit_nudges}",
                            stop_event=stop_event,
                        )
                        nudge_usage = ai_provider_payload._extract_usage_info(current_data)
                        if nudge_usage:
                            nudge_usage["context"] = f"edit-nudge-{edit_nudges}"
                            usage_events.append(nudge_usage)
                        continue
                    # ── Pre-edit verdict guard (2026-11-17) ──
                    # simulate -> silently fix -> answer the POST-FIX world:
                    # the trace shows the pre-write simulation REFUSED the
                    # as-written text, a later write staged a fix to the
                    # same macro, and the answer quotes none of the failing
                    # values the tool reported. Re-prompt once (ack-guard
                    # cap style) to answer the question that was asked.
                    # Trace-mechanical: tool outputs + write trace only,
                    # never prose-claim parsing (intent law). Placed AFTER
                    # the edit-prose nudge — that guard owns inert drafts;
                    # this one owns verdict amnesia in an otherwise clean
                    # staged-success answer.
                    if (verdict_reprompts < 1
                            and executed_tool_calls
                            and current_content.strip()):
                        verdict_miss = ai_provider_payload._pre_write_verdict_miss(
                            executed_tool_calls, current_content)
                        if verdict_miss is not None:
                            verdict_reprompts += 1
                            logger.info(
                                "Verdict guard | pre-write sim refusal + "
                                "silently-fixed answer | nudging once | "
                                "turn=%d preview=%s",
                                tool_turns,
                                current_content[:120].replace("\n", " "),
                            )
                            clean_prior = ai_tool_parsing._strip_tool_markup(current_content)
                            if clean_prior:
                                current_messages.append(
                                    {"role": "assistant", "content": clean_prior})
                            current_messages.append(
                                {"role": "user", "content": verdict_miss})
                            verdict_payload = ai_provider_payload._build_provider_payload(
                                req.apiProvider, current_messages, req.model,
                                max_tokens=req.maxTokens,
                                temperature=req.temperature,
                                tools=native_tools,
                                merge_system=req.mergeSystemMessages,
                                reasoning_effort=req.reasoningEffort,
                            )
                            current_content, current_data = await ai_provider_payload._query_provider(
                                client, req.apiUrl, headers, verdict_payload,
                                req.apiProvider,
                                logger_context=f"verdict-reprompt-{verdict_reprompts}",
                                stop_event=stop_event,
                            )
                            verdict_usage = ai_provider_payload._extract_usage_info(current_data)
                            if verdict_usage:
                                verdict_usage["context"] = (
                                    f"verdict-reprompt-{verdict_reprompts}")
                                usage_events.append(verdict_usage)
                            continue
                    # ── Ack guard (Phase 6.5.2) ──
                    # The reply ENDS on a promise to act ("I'll now apply
                    # that to your config") with NO tool call, on an edit
                    # request where NO write tool has fired yet: the promise
                    # is a lie by omission — the turn produced nothing.
                    # Inject ONE execution directive and re-query. Placed
                    # AFTER the edit-prose nudge so the stronger mechanical
                    # evidence (inert draft / correctable kickback, up to 3
                    # corrections) owns those cases; the ack guard catches
                    # the pure promise. Zero write attempts is the gate:
                    # once ANY write fired, remaining prose is a partial-
                    # success report, and the confab guard already handles
                    # the staged-nothing case with trace truth. Cap 1 — if
                    # the model acks twice, let the user see it (Hermes
                    # caps at 2; local latency says 1). Protocol-agnostic:
                    # the tail check runs on visible text, so it fires
                    # identically under native and text protocols.
                    if (ack_reprompts < 1
                            and edit_capable
                            and ai_prompts._is_edit_request(req.messages)
                            and not any(n in EDIT_TOOL_NAMES
                                         for n in executed_tool_names)
                            and current_content.strip()
                            and ai_routes._ends_with_continue_intent(current_content)):
                        ack_reprompts += 1
                        logger.info(
                            "Ack guard | continue-intent promise with no "
                            "write tool | nudging once | turn=%d preview=%s",
                            tool_turns,
                            current_content[:120].replace("\n", " "),
                        )
                        if current_content.strip():
                            clean_prior = ai_tool_parsing._strip_tool_markup(current_content)
                            if clean_prior:
                                current_messages.append(
                                    {"role": "assistant", "content": clean_prior})
                        current_messages.append({
                            "role": "user",
                            # Arm by CURRENT tool surface: with the skill
                            # gate still closed the write tools are not
                            # advertised, so the directive is the load step
                            # (same shape as _LOAD_SKILL_NUDGE_TEXT); with
                            # them unlocked it is the execute-directly order.
                            "content": (
                                (ai_prompts._LOAD_SKILL_NUDGE_TEXT
                                 if _skill_gate_closed()
                                 else "Execute the edit now with the edit "
                                      "tool — do not describe it.")
                                + ai_routes._ACK_GUARD_TAIL),
                        })
                        ack_payload = ai_provider_payload._build_provider_payload(
                            req.apiProvider, current_messages, req.model,
                            max_tokens=req.maxTokens,
                            temperature=req.temperature,
                            tools=native_tools,
                            merge_system=req.mergeSystemMessages,
                            reasoning_effort=req.reasoningEffort,
                        )
                        current_content, current_data = await ai_provider_payload._query_provider(
                            client, req.apiUrl, headers, ack_payload,
                            req.apiProvider,
                            logger_context=f"ack-reprompt-{ack_reprompts}",
                            stop_event=stop_event,
                        )
                        ack_usage = ai_provider_payload._extract_usage_info(current_data)
                        if ack_usage:
                            ack_usage["context"] = f"ack-reprompt-{ack_reprompts}"
                            usage_events.append(ack_usage)
                        continue
                    if tool_turns > 0:
                        logger.info("Tool call loop done | turns=%d final_chars=%d", tool_turns, len(current_content))
                    break

                # ── Hallucinated-tool guard ──
                # If the model wrapped names that are not real tools (e.g.
                # G-code commands like BED_MESH_CALIBRATE) in tool blocks and
                # produced answer text alongside, keep the text and stop
                # instead of feeding "Unknown tool" errors back — that derails
                # models into explaining the error instead of answering.
                known_tool_names = {t["name"] for t in ai_tool_parsing._mcp_server._list_tools()}
                if edit_capable:
                    known_tool_names |= EDIT_TOOL_NAMES
                known_tool_names.add(ai_prompts.LOAD_SKILL_SPEC["name"])
                known_tool_names.add(ai_prompts.LIST_HARDWARE_SPEC["name"])
                if tool_calls and current_content.strip() and all(
                    c.get("name") not in known_tool_names for c in tool_calls
                ):
                    logger.warning(
                        "Hallucinated tool call(s) skipped | names=%s content_chars=%d",
                        [c.get("name") for c in tool_calls], len(current_content),
                    )
                    break

                logger.info(
                    "Tool calls detected | turn=%d count=%d first=%s format=%s content_preview=%s",
                    tool_turns + 1, len(tool_calls),
                    tool_calls[0]["name"],
                    "native" if native_calls else "text",
                    repr(current_content[:80]),
                )

                # ── Progress emit point (Phase 6.5.1) ──
                # Canonical loop state (calls extracted, not yet executed)
                # published to the poller BEFORE the batch runs, so a long
                # edit→validate→re-edit chain is never silent. Narration =
                # the turn's visible text with the call markup stripped
                # (same cleanup chain the follow-up messages use).
                _narration = ai_tool_parsing._strip_tool_markup(current_content)
                _emit_progress(
                    [str(c.get("name", "")) for c in tool_calls],
                    _narration[:500],
                )

                # Execute every tool call in this round first, then build the
                # follow-up messages in the format the provider expects.
                results = []
                # Per-message execution window: an edit-capable request
                # gets a wider slice so ONE batched multi-edit message is
                # never silently truncated mid-batch (2026-10-16; the
                # non-edit path keeps 10).
                _msg_cap = (MAX_TOOL_CALLS_PER_MESSAGE_EDIT if edit_capable
                            else MAX_TOOL_CALLS_PER_MESSAGE)
                for tool_call in tool_calls[:_msg_cap]:
                    repeat_key = ai_tool_parsing._repeat_read_key(tool_call)
                    if repeat_key and repeat_key in read_ledger:
                        # Literal repeat of a read already answered this
                        # request: no execution, no payload — the model
                        # gets the directive and nothing else (see
                        # REPEAT_GUARD_TOOLS).
                        result_text = ai_tool_parsing.REPEAT_READ_FEEDBACK
                        logger.info(
                            "Repeat read blocked | name=%s args=%.120s",
                            tool_call.get("name"),
                            json.dumps(tool_call.get("arguments") or {},
                                       sort_keys=True, default=str),
                        )
                        results.append(result_text)
                        continue
                    if tool_call.get('name') == 'load_skill':
                        # Chat-layer tool on EVERY arm (the read-only arm
                        # needs it too — it is how any gated surface
                        # unlocks). Dispatch by REQUESTED skill name through
                        # the registry — loading a knowledge skill must
                        # never unlock the edit tools (only the
                        # config-editing load flips that gate).
                        edit_details = None
                        requested = str(
                            (tool_call.get('arguments') or {}).get('name', ''))
                        if requested in ('', ai_prompts.EDIT_SKILL_NAME):
                            # Idempotent re-load after activation: body is
                            # already in history; serve it again. First
                            # load: flip the gate and re-resolve tools.
                            if not _skill_state['active']:
                                _skill_state['active'] = True
                                native_tools = ai_provider_payload._resolve_native_tools(
                                    req.apiProvider, req.apiUrl,
                                    req.toolProtocol,
                                    edit_capable=edit_capable,
                                    skill_active=True,
                                    macro_skill_active=_macro_skill_state['active'])
                                logger.info(
                                    "Edit skill activated | write tools "
                                    "unlocked mid-request requestId=%s",
                                    req.requestId or 'none')
                            result_text = ai_prompts._edit_skill_body()
                        elif requested in ai_prompts._SKILL_REGISTRY:
                            result_text = ai_prompts._SKILL_REGISTRY[requested]["body"]()
                            # Registry-driven unlock: a skill with
                            # `gates_tools` opens those tools THIS request
                            # (same-turn unlock, edit precedent — body and
                            # tools always move together, Invariant A).
                            _entry_state = _gated_skill_state.get(requested)
                            if (_entry_state is not None
                                    and not _entry_state['active']):
                                _entry_state['active'] = True
                                native_tools = ai_provider_payload._resolve_native_tools(
                                    req.apiProvider, req.apiUrl,
                                    req.toolProtocol,
                                    edit_capable=edit_capable,
                                    skill_active=_skill_state['active'],
                                    macro_skill_active=_macro_skill_state['active'])
                                logger.info(
                                    "Skill activated | gated tools unlocked "
                                    "mid-request name=%s requestId=%s",
                                    requested, req.requestId or 'none')
                            else:
                                logger.info(
                                    "Skill loaded (knowledge) | name=%s "
                                    "requestId=%s", requested,
                                    req.requestId or 'none')
                        else:
                            result_text = ai_prompts._unknown_skill_text(requested)
                    elif tool_call.get("name") in ai_prompts.MACRO_GATED_TOOLS \
                            and not _macro_skill_state['active']:
                        # Closed-gate call (text protocol, or a native
                        # server hallucinating an unadvertised tool): kick
                        # back with the load step, NEVER execute.
                        result_text = (
                            f"'{tool_call.get('name')}' is not available yet. "
                            f"Call load_skill(name='{ai_prompts.MACRO_SKILL_NAME}') "
                            "first — it returns the macro rules and unlocks "
                            "the macro validator and simulator.")
                        edit_details = None
                        logger.warning(
                            "Gated macro tool blocked | skill not loaded "
                            "name=%s", tool_call.get('name'))
                    elif edit_session is not None and tool_call.get("name") in EDIT_TOOL_NAMES:
                        if _skill_gate_closed():
                            # Write tool used WITHOUT loading the skill:
                            # kick back with the load step, not the edit.
                            result_text = (
                                f"'{tool_call.get('name')}' is not available yet. "
                                f"Call load_skill(name='{ai_prompts.EDIT_SKILL_NAME}') "
                                "first — it returns the edit rules and "
                                "unlocks the edit tools.")
                            edit_details = None
                            logger.warning(
                                "Edit tool blocked | skill not loaded name=%s",
                                tool_call.get('name'))
                        else:
                            # Request-scoped write path (never the MCP server).
                            #
                            # POST-HOC REVIEW (2026-10-02): the write path no
                            # longer suspends. A validated op stages straight
                            # into the request's working state and change set;
                            # the model finishes its reply; approve/decline
                            # happens after it, on the change set (chat rows +
                            # footer, text-view pane). The approval machinery
                            # (ApprovalRequest, the /ai/chat/approval rail,
                            # ChatApprovalCard, the 90s clock) is DORMANT —
                            # kept intact for the first IRREVERSIBLE tool
                            # (disk write, firmware restart, printer command),
                            # which is what a blocking card is actually for.
                            result_text, edit_details = edit_session.execute(tool_call)
                            logger.info(
                                "Edit tool executed | name=%s attempts=%d ok=%s",
                                tool_call["name"], edit_session.edit_attempts,
                                edit_details is not None,
                            )
                            # Live change set: the row appears in the
                            # transcript and the edit lands in the editor
                            # as it happens, not after the reply.
                            ai_routes._publish_staged_edits(req.requestId, edit_session)
                    elif (tool_call.get("name") == "list_hardware"):
                        # Chat-layer read tool (NOT the MCP server): the
                        # MCP server sees only disk, while the approval
                        # flow keeps the live project in the session's
                        # working state — a disk read could hand back
                        # stale section text and manufacture old_text
                        # mismatch kickbacks one edit later.
                        from services.hardware_lookup import (
                            list_hardware as _list_hardware)
                        # Working state first (approved unsaved edits win),
                        # with the user-config mirror as a FLOOR: class
                        # members live in files the frontend may not have
                        # loaded (TRIDENT-15 design: SB_LEDs in EBB.cfg),
                        # and the mirror is the same source
                        # search_user_configs reads.
                        hw_files = dict(edit_session.state.files) \
                            if edit_session is not None else {}
                        if not hw_files:
                            hw_files = {
                                name: str((meta or {}).get("content", ""))
                                for name, meta in
                                (req.contextFiles or {}).items()
                            }
                        try:
                            for mname, mmeta in (
                                    ai_provider_payload._mirror_user_config_files()).items():
                                hw_files.setdefault(
                                    mname,
                                    str((mmeta or {}).get("content", "")))
                        except Exception:
                            logger.debug(
                                "list_hardware mirror floor "
                                "unavailable", exc_info=True)
                        try:
                            result_text = _list_hardware(
                                hw_files,
                                str(tool_call.get("arguments", {})
                                    .get("type", "")))
                        except Exception:
                            logger.exception(
                                "list_hardware failed | type=%s",
                                tool_call.get("arguments", {}))
                            result_text = ("list_hardware failed "
                                           "unexpectedly — fall back "
                                           "to search_user_configs.")
                    else:
                        # MCP read/other tool: expose the session's live
                        # working state first (drafts + this request's
                        # approved edits win over disk; see
                        # _set_working_overlay).
                        ai_provider_payload._set_working_overlay(edit_session)
                        result_text = await ai_provider_payload._execute_tool_call_async(tool_call)
                    if repeat_key:
                        # Executed for the first time this request: any
                        # literal repeat now gets the lean directive.
                        read_ledger.add(repeat_key)
                        # THRASH charge (2026-10-16): one executed read
                        # call. Only reaches here for REPEAT_GUARD_TOOLS
                        # that actually ran — repeat-dead reads die above
                        # and never charge, matching "reads past grace"
                        # as the waste definition (reading different
                        # things is discovery; the grace covers it).
                        if edit_session is not None:
                            edit_session.charge_read()
                    logger.info(
                        "Tool executed | name=%s result_chars=%d",
                        tool_call["name"], len(result_text),
                    )
                    executed_tool_names.append(tool_call["name"])
                    executed_tool_calls.append(
                        ai_provider_payload._build_executed_tool_call(tool_call, result_text)
                    )
                    results.append(result_text)

                if native_calls is not None:
                    # Native format: echo the assistant message (with tool_calls)
                    # and append one 'tool' / tool_result message per call.
                    current_messages.extend(
                        ai_provider_payload._build_native_tool_followup(
                            req.apiProvider, current_content, tool_calls, results,
                        )
                    )
                    tool_turns += len(tool_calls)
                else:
                    # Text format: strip the tool call syntax from the assistant
                    # message so the re-query doesn't confuse models that use
                    # native special tokens (Gemma, Llama 3.1+, Qwen, etc.),
                    # then append one user tool-result message per call. Only
                    # append the assistant message if it has actual text — if
                    # the model ONLY emitted a tool call, skip it.
                    for tool_call, result_text in zip(tool_calls, results):
                        tool_message = ai_provider_payload._build_tool_result_message(tool_call, result_text)

                        clean_content = ai_tool_parsing._strip_tool_markup(current_content)
                        if clean_content:
                            current_messages.append({"role": "assistant", "content": clean_content})
                        current_messages.append({"role": "user", "content": tool_message})
                    tool_turns += len(tool_calls)

                tool_payload = ai_provider_payload._build_provider_payload(
                    req.apiProvider, current_messages, req.model,
                    max_tokens=req.maxTokens,
                    temperature=req.temperature,
                    tools=native_tools,
                    merge_system=req.mergeSystemMessages,
                    reasoning_effort=req.reasoningEffort,
                )
                current_content, current_data = await ai_provider_payload._query_provider(
                    client, req.apiUrl, headers, tool_payload, req.apiProvider,
                    logger_context=f"tool-turn-{tool_turns}",
                    stop_event=stop_event,
                )
                turn_usage = ai_provider_payload._extract_usage_info(current_data)
                if turn_usage:
                    turn_usage["context"] = f"tool-turn-{tool_turns}"
                    usage_events.append(turn_usage)

            # Clean up any remaining tool call blocks in the final content.
            # Check whether the content contained tool call blocks BEFORE cleanup
            # so we don't restore raw tool call text back into the visible output.
            had_tool_blocks = bool(
                ai_tool_parsing.TEMPLATE_CALL_HEAD_RE.search(current_content)
                or ai_tool_parsing.MCP_TOOL_BLOCK_RE.search(current_content)
                or ai_tool_parsing.ALT_TOOL_CALL_CONTENT_RE.search(current_content)
                or ai_tool_parsing.CALL_SYNTAX_CLEANUP_RE.search(current_content)
                or ai_tool_parsing.FUNC_CALL_CLEANUP_RE.search(current_content)
                or ai_tool_parsing.DSML_CLEANUP_RE.search(current_content)
                or ai_tool_parsing.XML_TOOL_CALLS_CLEANUP_RE.search(current_content)
                or ai_tool_parsing.UNTERMINATED_TOOL_FENCE_RE.search(current_content)
                or ai_tool_parsing.TOOL_RESIDUE_RE.search(current_content)
            )
            final_content = ai_tool_parsing._strip_tool_markup(current_content)
            # If the cleanup left nothing but the original was a tool call,
            # don't restore the raw tool call text — return empty instead.
            if not final_content and not had_tool_blocks:
                final_content = current_content

            # ── Empty-response backstop ──
            # Models sometimes end their turn with only a tool call and no
            # visible text. Re-prompt without tools so the model answers the
            # user's question directly instead of the UI showing
            # "No response.".
            empty_reprompts = 0
            reprompt_tool_turns = 0
            while not final_content and empty_reprompts < EMPTY_REPROMPT_LIMIT:
                if stop_event is not None and stop_event.is_set():
                    raise ChatStoppedError()
                # Same orphan guard as the tool loop: a disconnected
                # client must not fund re-prompts either (probe: 12 more
                # provider calls after the tool loop stopped).
                if await _client_disconnected(request):
                    logger.warning(
                        "Client disconnected during empty-reprompt | "
                        "stopping | reprompts=%d requestId=%s",
                        empty_reprompts, req.requestId or 'none')
                    break
                empty_reprompts += 1
                # THRASH charge: the empty round-trip was really spent.
                # Deliberately NOT refunded when the re-prompt turns out
                # productive (`empty_reprompts -= 1` below is display/
                # accounting for the provider-reprompt counter only).
                if edit_session is not None:
                    edit_session.charge_waste()
                logger.warning(
                    "Empty final content | re-prompting without tools (attempt %d/%d)",
                    empty_reprompts, EMPTY_REPROMPT_LIMIT,
                )
                current_messages.append({
                    "role": "system",
                    "content": (
                        "Your previous response contained no visible text. "
                        "Answer the user's latest question directly with text "
                        "now. Do not call any tools."
                    ),
                })
                # Local reasoning builds burn hidden tokens before visible
                # text, so give the re-prompt at least EMPTY_REPROMPT_MAX_TOKENS
                # of budget — the original limit may have been exhausted
                # invisibly (empty content + finish_reason=length).
                retry_max_tokens = req.maxTokens
                if ai_routes._is_local_provider(req.apiProvider, req.apiUrl):
                    retry_max_tokens = max(req.maxTokens, EMPTY_REPROMPT_MAX_TOKENS)
                logger.info(
                    "Empty re-prompt budget | req=%d retry=%d provider=%s",
                    req.maxTokens, retry_max_tokens, req.apiProvider,
                )
                retry_payload = ai_provider_payload._build_provider_payload(
                    req.apiProvider, current_messages, req.model,
                    max_tokens=retry_max_tokens,
                    temperature=req.temperature,
                    tools=None,
                    merge_system=req.mergeSystemMessages,
                    reasoning_effort=req.reasoningEffort,
                )
                current_content, current_data = await ai_provider_payload._query_provider(
                    client, req.apiUrl, headers, retry_payload, req.apiProvider,
                    logger_context=f"empty-reprompt-{empty_reprompts}",
                    stop_event=stop_event,
                )
                retry_usage = ai_provider_payload._extract_usage_info(current_data)
                if retry_usage:
                    retry_usage["context"] = f"empty-reprompt-{empty_reprompts}"
                    usage_events.append(retry_usage)

                # Some models (DeepSeek "flash", Qwen, ...) ignore the
                # no-tools instruction and emit tool calls as plain text —
                # bare <tool_calls> XML, DSML, or ```tool blocks. Execute them
                # so the turn isn't wasted on raw markup or the fallback
                # message; the tool results usually let the model answer.
                reprompt_calls = (
                    ai_provider_payload._extract_native_tool_calls(req.apiProvider, current_data)
                    or ai_tool_parsing._extract_tool_calls(current_content)
                )
                if reprompt_calls and reprompt_tool_turns < MAX_MCP_TOOL_TURNS:
                    reprompt_tool_turns += len(reprompt_calls)
                    tool_turns += len(reprompt_calls)
                    empty_reprompts -= 1  # productive turn, not a failed attempt
                    logger.info(
                        "Empty re-prompt returned tool calls | executing %d (reprompt_turns=%d)",
                        len(reprompt_calls), reprompt_tool_turns,
                    )
                    clean_assistant = ai_tool_parsing._strip_tool_markup(current_content)
                    if clean_assistant:
                        current_messages.append({"role": "assistant", "content": clean_assistant})
                    # Review fix 2026-09-26 (CRITICAL): this path used to
                    # run write calls through edit_session.execute()
                    # directly, bypassing the load_skill gate — a
                    # text-protocol config_edit on the empty re-prompt
                    # staged straight into the editor without the skill.
                    # Route through the SAME dispatch as the main tool
                    # loop: skill-gate check first, then the (now
                    # un-gated) staging write.
                    reprompt_results = []
                    for c in reprompt_calls[:MAX_MCP_TOOL_TURNS]:
                        if c.get("name") == "load_skill":
                            # Round-2 review: mirror the main loop's
                            # load_skill arm — without it a load_skill on
                            # this path hit the MCP dispatcher and got
                            # "Unknown tool", contradicting the kickback
                            # the gate itself injects. Fails closed
                            # either way; now it just works. Chat-layer
                            # tool on EVERY arm (macro gate included).
                            requested = str(
                                (c.get("arguments") or {}).get("name", ""))
                            if requested in ("", ai_prompts.EDIT_SKILL_NAME):
                                _skill_state["active"] = True
                                logger.info(
                                    "Edit skill activated on re-prompt path"
                                    " | write tools unlocked requestId=%s",
                                    req.requestId or 'none')
                                reprompt_results.append(ai_prompts._edit_skill_body())
                            elif requested in ai_prompts._SKILL_REGISTRY:
                                reprompt_results.append(
                                    ai_prompts._SKILL_REGISTRY[requested]["body"]())
                                _entry_state = _gated_skill_state.get(requested)
                                if (_entry_state is not None
                                        and not _entry_state['active']):
                                    _entry_state['active'] = True
                                    native_tools = ai_provider_payload._resolve_native_tools(
                                        req.apiProvider, req.apiUrl,
                                        req.toolProtocol,
                                        edit_capable=edit_capable,
                                        skill_active=_skill_state['active'],
                                        macro_skill_active=_macro_skill_state['active'])
                                    logger.info(
                                        "Skill activated on re-prompt path"
                                        " | gated tools unlocked name=%s",
                                        requested)
                            else:
                                reprompt_results.append(
                                    ai_prompts._unknown_skill_text(requested))
                        elif c.get("name") in ai_prompts.MACRO_GATED_TOOLS \
                                and not _macro_skill_state['active']:
                            # Mirror of the main loop's closed-gate kickback.
                            reprompt_results.append(
                                f"'{c.get('name')}' is not available yet. "
                                f"Call load_skill(name='{ai_prompts.MACRO_SKILL_NAME}') "
                                "first — it returns the macro rules and "
                                "unlocks the macro validator and simulator.")
                        elif edit_session is not None and c.get("name") in EDIT_TOOL_NAMES:
                            if _skill_gate_closed():
                                reprompt_results.append(
                                    f"'{c.get('name')}' is not available yet. "
                                    f"Call load_skill(name='{ai_prompts.EDIT_SKILL_NAME}') "
                                    "first — it returns the edit rules and "
                                    "unlocks the edit tools.")
                                logger.warning(
                                    "Edit tool blocked on re-prompt path | "
                                    "skill not loaded name=%s", c.get('name'))
                            else:
                                # Same un-gated write path as the main loop
                                # (see the post-hoc review note there): one
                                # staging surface, no suspension, no card.
                                reprompt_results.append(edit_session.execute(c)[0])
                                ai_routes._publish_staged_edits(req.requestId, edit_session)
                        else:
                            ai_provider_payload._set_working_overlay(edit_session)
                            reprompt_results.append(await ai_provider_payload._execute_tool_call_async(c))
                    for reprompt_call, result_text in zip(
                        reprompt_calls[:MAX_MCP_TOOL_TURNS],
                        reprompt_results,
                    ):
                        executed_tool_names.append(reprompt_call["name"])
                        executed_tool_calls.append(
                            ai_provider_payload._build_executed_tool_call(reprompt_call, result_text)
                        )
                        current_messages.append({
                            "role": "user",
                            "content": ai_provider_payload._build_tool_result_message(reprompt_call, result_text),
                        })
                    continue

                final_content = ai_tool_parsing._strip_tool_markup(current_content)

            # Collect tool names used during the MCP tool loop. Native tool
            # calls don't leave `[Tool result: ...]` messages, so fall back
            # to the names captured while executing them.
            mcp_tool_names = ai_provider_payload._collect_tool_names(current_messages)
            if not mcp_tool_names and executed_tool_names:
                mcp_tool_names = list(dict.fromkeys(executed_tool_names))


            # ── Confabulated-completion guard (TRIDENT-15) ──
            # The write path was ATTEMPTED (>=1 config_edit/config_write
            # call) and the request ENDED with NOTHING staged: every op
            # was a correctable kickback, a user decline, or a 90s
            # approval timeout. Replies in this state habitually claim
            # the change "has been staged/applied" (r2: "the tool call
            # has already been executed and the changes are staged").
            # We do NOT parse the prose to judge the claim (intent law):
            # the trace is ground truth, so a note stating it is appended
            # whenever trace and expectation disagree. Fail-safe — a
            # wrong note is a useless observation; silence is the status
            # quo. Never fires when anything IS staged (coarse on
            # partial success, which the cards show honestly).
            if (edit_session is not None
                    and edit_session.edit_attempts
                    and (not edit_session.pending_edits
                         or edit_session.unresolved_write_failures())):
                logger.warning(
                    "Confab guard | write attempts=%d outcome=%s staged=%d"
                    " failures=%d unresolved=%d | appending trace-truth note",
                    edit_session.edit_attempts,
                    edit_session.last_write_outcome,
                    len(edit_session.pending_edits),
                    edit_session.write_failures,
                    edit_session.unresolved_write_failures(),
                )
                # The trace distinguishes a USER decision from technical
                # failures — the note must not conflate them (a blanket
                # "failed validation, was declined, or timed out" made
                # models report a plain decline as "the system declined
                # it").
                if edit_session.last_write_outcome == "user_gated":
                    note = (
                        "\n\n---\n*Note: the user chose not to apply the "
                        "proposed change(s); nothing is staged for "
                        "saving.*"
                    )
                elif edit_session.pending_edits:
                    # Step 4 (2026-10-17): partial success over FAILED
                    # calls. If the model still closes "all done", the
                    # trace stamps the reply — the cards show what
                    # staged, the note states what did not. Counts
                    # UNRESOLVED failures only (B4, round-1 review
                    # 2026-10-25): a failed op the model re-landed by
                    # retrying is staged and must not appear in the note.
                    _fails = edit_session.unresolved_write_failures()
                    note = (
                        "\n\n---\n*Note: "
                        + f"{_fails} edit call"
                        + ("" if _fails == 1 else "s")
                        + " failed during this request and "
                        + ("it is" if _fails == 1 else "they are")
                        + " NOT staged — the reply may claim more than "
                          "the change set contains.*"
                    )
                else:
                    note = (
                        "\n\n---\n*Note: no changes from this reply are"
                        " staged for saving — every edit attempt failed"
                        " validation, was declined, or timed out.*"
                    )
                final_content = final_content.rstrip() + note

            logger.info(
                "Returning response | final_chars=%d tool_turns=%d tools=%s empty=%s",
                len(final_content), tool_turns,
                mcp_tool_names or [],
                "yes" if not final_content else "no",
            )
            if not final_content:
                logger.warning(
                    "Empty final content after %d tool turns (%d re-prompts) "
                    "| staged=%d — using fallback",
                    tool_turns, empty_reprompts,
                    len(getattr(edit_session, "pending_edits", None) or []),
                )
                # Never surface a blank bubble: the UI would show "No response."
                # The re-prompt loop already burned EMPTY_REPROMPT_LIMIT queries,
                # so return an explicit fallback the user can act on instead.
                # When the tool turns DID stage work, name it — a "try
                # rephrasing" line next to a live review card reads as a
                # failure that never happened (bank106-r1, 11 qids).
                final_content = ai_tool_parsing._empty_content_fallback(edit_session)

            return {
                "content": final_content,
                "mcpToolTurns": tool_turns,
                "mcpToolNames": mcp_tool_names,
                "toolCalls": executed_tool_calls,
                "repromptCount": empty_reprompts,
                # Per-turn narration captured at the progress emit point
                # ({turn, narration, toolNames}); harness grading for the
                # narration-vs-tool consistency check (Phase 6.5.5). Empty
                # list when no requestId (no registry).
                "narrationTurns": (
                    list((ai_routes._chat_progress.get(req.requestId) or {}).get("turns", []))
                    if req.requestId else []
                ),
                # Tool-mediated editing (Phase 1): staged changes from
                # config_edit/config_write calls (file/op/summary/newText/
                # advisories), null when the feature is off or nothing was
                # staged. The frontend feeds these to the current draft
                # flow (approval cards arrive in Phase 2).
                "pendingEdits": (
                    edit_session.pending_edits_payload()
                    if edit_session is not None and edit_session.pending_edits
                    else None
                ),
                # Post-hoc edit review (2026-10-02): the request's change
                # set — one record per edit, chronological, plus the
                # summary grouped by file and section. The chat renders the
                # records as rows (the review engine owns keep/undo).
                # null when nothing staged.
                "changeSet": (
                    edit_session.change_set_payload()
                    if edit_session is not None and edit_session.edit_records
                    else None
                ),
                # Per-call write-attempt accounting (Gate 1 oscillation
                # analysis); null when the session never ran.
                "editAttempts": (
                    edit_session.edit_attempts if edit_session is not None else None
                ),
                # Mid-loop steers the user sent while this request ran
                # ({turn, text}), so the transcript can mark the message it
                # already shows as landed rather than re-deriving it.
                "steers": (
                    list((ai_routes._chat_progress.get(req.requestId) or {}).get("steers", []))
                    if req.requestId else []
                ),
                "usage": {
                    "completionTokens": sum(
                        (e.get("completionTokens") or 0) for e in usage_events
                    ),
                    "reasoningTokens": sum(
                        (e.get("reasoningTokens") or 0) for e in usage_events
                    ),
                    # Ack-guard bookkeeping (Phase 6.5.2): 1 when a
                    # continue-intent promise was rescued by the injected
                    # directive. The harness grades rescued cases FAIL
                    # (expect_no_ack_stall) — a cleaned-up lie is still
                    # the weakness.
                    "ackReprompts": ack_reprompts,
                    # W7 context-pressure: the LAST provider request of the
                    # loop is the fullest prompt, so its size is the pressure
                    # signal the client compares against the router window.
                    # C3: BOTH numbers come from that same last event (see
                    # _paired_last_usage) — the chip's cached % is a pair,
                    # not two independent "last seen" scans.
                    "lastPromptTokens": ai_prompts._paired_last_usage(usage_events)[0],
                    # C3: cached share of that same last request — the
                    # prefix the NEXT turn continues from. 0 with a warm
                    # conversation means something upstream of the tail
                    # started moving (see cache probe harness).
                    "lastCachedTokens": ai_prompts._paired_last_usage(usage_events)[1],
                    "events": usage_events,
                    "truncated": any(
                        (e.get("finishReason") or "") == "length" for e in usage_events
                    ),
                },
            }
        except ChatStoppedError:
            logger.info("Chat stopped by user | requestId=%s", req.requestId)
            return {"stopped": True}
        except ValueError as e:
            logger.error("API error | %s", str(e))
            # W8: a provider that answers 200-with-error for a context-length
            # failure (the _extract_api_error_message ValueError path, incl.
            # MID-LOOP after tool results grew the prompt) gets the same
            # structured, actionable error as the pre-flight.
            if is_context_overflow_error(str(e)):
                return {"error": CONTEXT_OVERFLOW_MESSAGE, "errorCode": CONTEXT_OVERFLOW_ERROR_CODE}
            return {"error": f"API error: {str(e)}"}
        except httpx.TimeoutException:
            logger.error("Request timed out")
            return {"error": "API request timed out before the model finished responding."}
        except httpx.HTTPStatusError as e:
            # W8: context-length 400s must read as an actionable banner,
            # not "API request failed: request failed" — the informative
            # text is in the response BODY, which HTTPStatusError's str()
            # does not carry. Read it before classifying.
            body = ""
            try:
                body = e.response.text if e.response is not None else ""
            except Exception:  # noqa: BLE001 — classification is advisory only
                body = ""
            logger.error("HTTP status error | %s body=%.200s", str(e), body)
            if is_context_overflow_error(body) or is_context_overflow_error(str(e)):
                return {"error": CONTEXT_OVERFLOW_MESSAGE, "errorCode": CONTEXT_OVERFLOW_ERROR_CODE}
            return {"error": f"API request failed: {str(e)}"}
        except httpx.HTTPError as e:
            logger.error("HTTP error | %s", str(e))
            if is_context_overflow_error(str(e)):
                return {"error": CONTEXT_OVERFLOW_MESSAGE, "errorCode": CONTEXT_OVERFLOW_ERROR_CODE}
            return {"error": f"API request failed: {str(e)}"}
        finally:
            if req.requestId:
                # Keep the change set reachable for the post-hoc review
                # (keep/undo is a replay of the kept ops, which needs this
                # session's ops and pre-request baseline).
                ai_routes.register_edit_session(req.requestId, edit_session)
                ai_routes._chat_stop_events.pop(req.requestId, None)
                ai_routes._chat_progress.pop(req.requestId, None)
                ai_routes._chat_steers.pop(req.requestId, None)
