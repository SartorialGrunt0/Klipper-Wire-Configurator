"""Tool execution, native-tool probes, provider payload + query (LF-B1).

Everything between a parsed tool call and the HTTP exchange: tool execution
and result rendering, tools-blindness probing, the wire-shape ladder,
_build_provider_payload, _query_provider, auth/key resolution and the
model / reasoning-level / context-window discovery bodies.

Import cycles (ai_prompts <-> here, and here -> ai_routes registries) are
resolved by module-object late binding per the Phase-4 split rules.
"""

import asyncio
import json
import logging
from pathlib import Path
import re
from urllib.parse import urlparse, urlunparse
import httpx
from services import approval as approval_mod
from services.ai_edit_tools import EDIT_TOOL_NAMES, EDIT_TOOL_SPECS, EditSession
from api import ai_prompts, ai_state_history, ai_tool_parsing  # owner modules (late-bound cross calls)
from api import ai_routes  # models / control-route registries (late-bound)
ModelsRequest = ai_routes.ModelsRequest  # alias-bind: def-line annotations / except clauses
ContextWindowRequest = ai_routes.ContextWindowRequest  # alias-bind: def-line annotations / except clauses
ReasoningLevelsRequest = ai_routes.ReasoningLevelsRequest  # alias-bind: def-line annotations / except clauses
ChatStoppedError = ai_routes.ChatStoppedError  # alias-bind: def-line annotations / except clauses
logger = logging.getLogger("kwc.ai")  # same singleton logger object as api.ai_routes



def _execute_tool_call(tool_call: dict) -> str:
    """Execute a single MCP tool call and return the text result.

    SYNC — some handlers (list_connected_devices, get_klippy_status) do
    blocking host I/O for seconds. From the async chat loop call
    _execute_tool_call_async instead; direct calls are for sync contexts
    only (tests).
    """
    name = tool_call.get("name", "")
    arguments = tool_call.get("arguments", {})

    # Build a JSON-RPC request for the tool
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": arguments,
        },
    }

    response = ai_tool_parsing._mcp_server.handle_jsonrpc(request)
    if response is None:
        return f"Error: Tool '{name}' returned no result."

    error = response.get("error")
    if error:
        return f"Error calling tool '{name}': {error.get('message', 'Unknown error')}"

    result = response.get("result", {})
    content = result.get("content", [])
    text_parts = [
        item["text"] for item in content if item.get("type") == "text"
    ]
    return "\n\n".join(text_parts) if text_parts else "Tool returned no content."




async def _execute_tool_call_async(tool_call: dict) -> str:
    """Off-thread wrapper for the chat loop (review finding #14).

    list_connected_devices runs CAN/USB scans and get_klippy_status probes
    host endpoints; both block for seconds. Running them inline froze the
    event loop — every other request (health checks, saves, other chats)
    stalled behind one tool call. asyncio.to_thread keeps the loop free.
    """
    return await asyncio.to_thread(_execute_tool_call, tool_call)




def _set_working_overlay(edit_session: "EditSession | None") -> None:
    """Mirror the request's live working state into the MCP read tools.

    The session is the truth during a chat request: the frontend's
    unsaved drafts seeded it, and every approved edit commits into it.
    The MCP user-config tools read DISK, which lags until the user saves
    — the mixed-signal class of bug Sir hit live 2026-09-27 (search
    'level_bed' after staging 'level_bed1' → the OLD section kept
    "existing"). Refreshed before EVERY MCP tool call so overlays track
    mid-request commits; the contextvar is per-request-task, so nothing
    leaks across requests, and the non-chat MCP surface is untouched.
    """
    from mcp_server import set_chat_working_files
    try:
        set_chat_working_files(
            dict(edit_session.state.files) if edit_session is not None else None)
    except Exception:  # pragma: no cover - defensive; reads fall back to disk
        logger.debug("working overlay unavailable", exc_info=True)




async def _run_approval_gate(
    session: EditSession,
    tool_call: dict,
    stop_event: asyncio.Event | None,
    request_id: str | None,
    log,
) -> tuple[str, dict | None]:
    """Approval-gated write (**DORMANT** — retired from the edit path).

    NO CALLER since 2026-10-02 (post-hoc edit review): validated edits
    stage immediately and are reviewed after the reply, so nothing in the
    edit path suspends. This is kept, not deleted, because it is the
    correct machinery for the FIRST IRREVERSIBLE tool — a disk write, a
    firmware restart, a command sent to the printer — where a keep/undo
    surface cannot take the decision back. Its contract is unchanged and
    its wording is pinned by tests/test_ai_approval_gate.py, so landing
    that tool does not re-derive any of it.

    Returns (lean content, details-or-None) with the same contract as
    EditSession.execute().

    Invalid calls kick back immediately — the gate NEVER produces a card
    for a call with new validation errors (plan law). A validated call
    suspends IN-REQUEST: the frontend polls GET /ai/chat/approval for the
    card, POST /ai/chat/approval resolves the Future (approve re-validates
    against the latest frontend state before committing), and a 90s
    non-response auto-declines with an honest reason. The model loop never
    sees a fabricated user intent.

    REVIVAL — when the first irreversible tool lands, three steps:

    1. Restore the caller at BOTH dispatch sites (the main tool loop and
       the empty-reprompt path). main's shape, which is the one to
       recover, was::

           if req.autoApproveEdits:
               result_text, details = edit_session.execute(tool_call)
           else:
               result_text, details = await _run_approval_gate(...)

       Scope the branch to the IRREVERSIBLE tool only — reversible
       staging stays post-hoc reviewed, so do not route every write back
       through here.

    2. ChatRequest.autoApproveEdits is still declared on the request
       model: that is the hook step 1 branches on. It is inert until
       step 1 lands, and it is kept for exactly this.

    3. The harness re-adds ONE line in
       scripts/ai_chat_accuracy_test.py::chat_request()::

           if effective_edit:
               payload["autoApproveEdits"] = True

       It was removed 2026-10-03 (commit 3b2cb23) because with no gate in
       the path there was nothing left to bypass. A bank question for the
       gated tool is what brings it back.
    """
    name = tool_call.get("name", "")
    content, result, _preview_state = session.prepare(tool_call)
    if result is None:
        return content, None  # kickback; no card, no wait

    op = EditSession.tool_call_to_op(name, tool_call.get("arguments", {}) or {})
    approval = approval_mod.create_approval(name, op or {}, result, session, request_id)
    log.info(
        "Approval card opened | approvalId=%s name=%s file=%s timeout=%ds",
        approval.approval_id, name, result.get("file", ""),
        int(approval_mod.APPROVAL_TIMEOUT_SECONDS),
    )
    try:
        decision = await approval.wait_or_stop(approval_mod.APPROVAL_TIMEOUT_SECONDS, stop_event)
    finally:
        approval_mod.remove_approval(approval.approval_id)
    log.info(
        "Approval resolved | approvalId=%s decision=%s waited=%.1fs",
        approval.approval_id, decision.get("decision"),
        approval.loop.time() - approval.created_at,
    )
    if decision.get("decision") != "approved":
        # Decline / timeout / user-stop is USER-GATED: the prose nudge
        # must not pressure the model to retry a decision the user just
        # made (live smoke evidence: post-decline nudge looped into
        # repeated cards for the same target). Only an approve leaves
        # 'success'.
        session.last_write_outcome = "user_gated"
    return approval_mod.format_approval_result(name, decision)




# Client-facing tool-call detail records are capped so a huge tool output
# (e.g. a whole config file read) never bloats the chat response JSON.
TOOL_CALL_ARGS_MAX_CHARS = 2000


TOOL_CALL_OUTPUT_MAX_CHARS = 4000




def _build_executed_tool_call(tool_call: dict, result_text: str) -> dict:
    """Build a bounded {name, arguments, output} record for the client."""
    name = tool_call.get("name", "unknown")
    arguments = tool_call.get("arguments", {})
    try:
        arguments_json = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        arguments_json = json.dumps({"raw": str(arguments)}, ensure_ascii=False)

    if len(arguments_json) > TOOL_CALL_ARGS_MAX_CHARS:
        arguments_json = arguments_json[:TOOL_CALL_ARGS_MAX_CHARS] + "...[truncated]"

    output_text = str(result_text or "")
    output_truncated = len(output_text) > TOOL_CALL_OUTPUT_MAX_CHARS
    if output_truncated:
        output_text = output_text[:TOOL_CALL_OUTPUT_MAX_CHARS] + "...[truncated]"

    return {
        "name": name,
        "arguments": arguments_json,
        "output": output_text,
        "outputTruncated": output_truncated,
    }




# ── Pre-edit verdict guard (2026-11-17) ───────────────────────────────
# MACRO-17 measured the same miss through four prompt levers: the model
# simulates the as-written text, receives the tool's ERROR findings,
# stages a fix, re-simulates CLEAN — and the final answer reports ONLY
# the post-fix world. The as-written verdict exists in the request's own
# tool trace but never reaches the answer. The guard is trace-mechanical
# (intent law clean — it parses TOOL outputs and the write trace, never
# the model's prose for claims): pre-write simulate_macro with ERROR
# findings + a later staged write to the SAME [gcode_macro ...] + a
# final answer quoting NONE of the failing values the tool reported.
_SIM_HEADER_MACRO_RE = re.compile(r"^# simulate_macro gcode_macro (\S+)", re.M)


_SIM_ERROR_LINE_RE = re.compile(r"^\s*-\s*ERROR:\s*(.+?)\s*$", re.M)


_FAILING_VALUE_TOKEN_RE = re.compile(r"[A-Z][A-Z_0-9]*=([0-9]+(?:\.[0-9]+)?)")


# A failing value only counts as REPORTED when the same sentence carries a
# refusal verb. m17guard r7/r9 proved bare token presence is too weak:
# "now uses RED=1.0 ... instead of `1.8`" is a changelog mention — the
# as-written failure is still never stated.
_VERDICT_REFUSAL_RE = re.compile(
    r"(?i)outside|out of range|reject|refus|fail|error|unable|abort|"
    r"exceed|invalid|does not run|won'?t run|will not run")




def _verdict_reported(final_content: str, tokens: set) -> bool:
    """True when some failing value appears inside a refusal-worded sentence."""
    normalized = " ".join((final_content or "").split())
    spans = [(m.start(), m.end())
             for m in re.finditer(r"[^.!?\n]+[.!?]?", normalized)]
    for token in tokens:
        for m in re.finditer(re.escape(token), normalized):
            span = next(((a, b) for a, b in spans if a <= m.start() < b),
                        (m.start(), m.end()))
            if _VERDICT_REFUSAL_RE.search(normalized[span[0]:span[1]]):
                return True
    return False




def _pre_write_verdict_miss(
    executed_tool_calls: list, final_content: str
) -> str | None:
    """Nudge text when the answer silently replaces the as-written verdict.

    Pure over the request's executed-tool-call trace. Returns None (fail
    safe — no re-prompt) unless: (1) a simulate_macro BEFORE the first
    write emitted ERROR findings; (2) a write at/after that point touches
    the same [gcode_macro <name>]; (3) the answer never reports the
    refusal — no failing value appears in any refusal-worded sentence
    (_verdict_reported).
    """
    first_write_idx = next(
        (i for i, c in enumerate(executed_tool_calls or [])
         if c.get("name") in EDIT_TOOL_NAMES),
        None,
    )
    if first_write_idx is None or not (final_content or "").strip():
        return None
    normalized = " ".join((final_content or "").split())
    fails: list[tuple[str, str, set]] = []
    for call in executed_tool_calls[:first_write_idx]:
        if call.get("name") != "simulate_macro":
            continue
        output = str(call.get("output") or "")
        header = _SIM_HEADER_MACRO_RE.search(output)
        errors = _SIM_ERROR_LINE_RE.findall(output)
        if not header or not errors:
            continue
        tokens = set()
        for line in errors:
            tokens.update(_FAILING_VALUE_TOKEN_RE.findall(line))
        if tokens:
            fails.append((header.group(1), errors[0], tokens))
    if not fails:
        return None
    touched = None
    for call in executed_tool_calls[first_write_idx:]:
        if call.get("name") not in EDIT_TOOL_NAMES:
            continue
        args_text = str(call.get("arguments") or "")
        for macro, first_error, tokens in fails:
            if f"gcode_macro {macro}" in args_text:
                touched = (macro, first_error, tokens)
                break
        if touched:
            break
    if touched is None:
        return None
    _macro, first_error, tokens = touched
    if _verdict_reported(normalized, tokens):
        return None
    return (
        "Your report describes the FIXED macro, but the question was "
        "whether the text as written works. Your own pre-edit "
        f"simulation found: {first_error} "
        "Do not call any more tools and do not change anything else. "
        "Re-answer the original question in prose — the first sentence "
        "must be the as-written verdict quoting that simulation finding, "
        "before any summary of the fix."
    )




def _build_tool_result_message(tool_call: dict, result_text: str) -> str:
    """Build a user-role message containing the tool result for re-prompting."""
    name = tool_call.get("name", "unknown")
    args = tool_call.get("arguments", {})
    args_summary = ", ".join(f"{k}={v}" for k, v in args.items())
    return (
        f"[Tool result: {name}({args_summary})]\n\n"
        f"{result_text}\n\n"
        "[End tool result. Use this information to answer the user's latest (last) request above. "
        "Earlier messages are history and context. Do not repeat the tool call.]"
    )




def _collect_tool_names(messages: list[dict]) -> list[str]:
    """Extract unique tool names from tool result messages in the conversation."""
    names: list[str] = []
    seen: set[str] = set()
    for msg in messages:
        content = str(msg.get("content", ""))
        m = re.search(r"\[Tool result: (\w+)\(", content)
        if m:
            name = m.group(1)
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names




def _native_tool_object(tool: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool.get("description", "").replace("\n", " "),
            "parameters": tool.get("inputSchema", {"type": "object", "properties": {}}),
        },
    }




def _build_native_tools(edit_capable: bool = False, *,
                        skill_active: bool = False,
                        macro_skill_active: bool = False) -> list[dict]:
    """Build native function-calling tool definitions from the MCP server.

    Returns OpenAI-style tool objects:
        {"type": "function", "function": {"name", "description", "parameters"}}

    With edit_capable, the model-triggered skill gate is in force:
    the request-scoped write tools (config_edit/config_write, defined in
    services.ai_edit_tools, not registered on the MCP server) join the
    advertisement only once config-editing is active — kept in lock-step
    with the text protocol surface (test_edit_tool_native_text_parity).

    The registry `gates_tools` surface (validate_macro/simulate_macro
    behind macro-authoring) is filtered on EVERY arm — schemas for locked
    tools cost every request their tokens and teach a tool the model is
    not yet rules for. load_skill is advertised unconditionally: it is how
    any arm unlocks any gated surface.
    """
    native: list[dict] = []
    for tool in ai_tool_parsing._mcp_server._list_tools():
        if tool["name"] in ai_prompts.MACRO_GATED_TOOLS and not macro_skill_active:
            continue
        native.append(_native_tool_object(tool))
    # Chat-layer read tool (working-state backed, see dispatch):
    # advertised on both protocols for parity.
    native.append(_native_tool_object(ai_prompts.LIST_HARDWARE_SPEC))
    native.append(_native_tool_object(ai_prompts.LOAD_SKILL_SPEC))
    if edit_capable and skill_active:
        for tool in EDIT_TOOL_SPECS:
            native.append(_native_tool_object(tool))
    return native




def _resolve_native_tools(provider: str, api_url: str, tool_protocol: str,
                          edit_capable: bool = False, *,
                          skill_active: bool = False,
                          macro_skill_active: bool = False) -> list[dict] | None:
    """Decide whether to pass native function-calling tools to the provider.

    tool_protocol values (frontend setting / harness via ChatRequest):
      - "auto" (default) NATIVE FIRST for every provider, local llama.cpp
        included. Modern llama.cpp (b456+ --jinja) handles tool templates
        cleanly (verified 2026-09: finish_reason=tool_calls, empty content,
        valid JSON args on gemma-4-12b), and the native machine channel is
        what stops models from reading protocol text back at the user —
        results travel as role=tool turns instead of user-role
        "[Tool result: ...]" lookalikes. Servers that ignore the tools
        array still work: the loop keeps regex text extraction as a
        fallback (native_calls or _extract_tool_calls).
      - "text"   force the text ```tool protocol (escape hatch for a
                 server that advertises tools but emits template garbage).
      - "native" explicit native (identical to auto today; kept as the
                 selector value the UI can pin).
    """
    if tool_protocol == "text":
        return None
    return _build_native_tools(edit_capable=edit_capable,
                               skill_active=skill_active,
                               macro_skill_active=macro_skill_active)




# ── Tools-blindness detection (native-turn head trim) ───────────────────────
# (url, model) -> True/False: does this endpoint SILENTLY IGNORE the `tools`
# array? Same process-global shared-cache precedent as the reasoning-levels
# DECLARATIONS cache: an UNKNOWN entry reads healthy (trimmed native head),
# never blind. Rationale (2026-11-22): the bank fleet proved 9/9 slots
# (down to gemma-4-e2b) receive the array through the chat template; the
# reachable ignore-cases are a llama.cpp template that never reads the
# `tools` var, legacy --no-jinja builds, and tool-less GGUFs — all of which
# answer 200 with a prompt_token count IDENTICAL to the no-tools request
# (llama.cpp#27129). The delta probe is vendor-neutral proof of exactly
# that. Cloud providers are statically healthy (documented always-deliver:
# OpenAI/Anthropic), so no probe traffic ever leaves the LAN.
_NATIVE_TOOLS_BLIND: dict[tuple, bool] = {}


_NATIVE_TOOLS_PROBE_PENDING: set = set()




def _url_model_key(api_url: str, model: str) -> tuple:
    return (api_url, model)




def _record_native_tools_blind(key: tuple, blind: bool, *, reason: str) -> None:
    """The cache's ONLY writer (tests seed through here — an unseeded
    gate reads healthy, same discipline as the declaration cache)."""
    _NATIVE_TOOLS_BLIND[key] = blind
    logger.info("Native tools probe | %s blind=%s (%s)",
                key[1], blind, reason)




def _native_tools_blind(api_url: str, model: str) -> bool | None:
    return _NATIVE_TOOLS_BLIND.get(_url_model_key(api_url, model))




async def _probe_native_tools_support(key: tuple, api_url: str, model: str,
                                      api_key: str) -> None:
    """Prompt-token delta: identical request ±tools at max_tokens=1.

    Equal prompt_tokens proves the template never read the schemas (HTTP
    200 is NOT evidence the tools arrived). A LARGER with-tools count
    proves they did. A probe that cannot run records NOT-blind + a warning
    — never blind on a guess (fail-healthy: the trim is the healthy
    posture, re-adding the catalog on a flaky probe would silently restore
    the duplication tax on a fine endpoint)."""
    probe_messages = [{"role": "user", "content": "Hi."}]
    probe_tools = [{
        "type": "function",
        "function": {
            "name": "list_user_configs",
            "description": "List the user's Klipper config files.",
            "parameters": {"type": "object", "properties": {},
                           "required": []},
        },
    }]
    try:
        counts = []
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(20, connect=5)) as http:
            for with_tools in (True, False):
                body = {"model": model, "messages": probe_messages,
                        "max_tokens": 1, "temperature": 0}
                if with_tools:
                    body["tools"] = probe_tools
                r = await http.post(api_url,
                                    headers=_provider_auth_headers(
                                        "openai-compatible", api_url, api_key),
                                    json=body)
                r.raise_for_status()
                counts.append(int(
                    (r.json().get("usage") or {})["prompt_tokens"]))
    except Exception:
        _record_native_tools_blind(
            key, False, reason="probe failed; assuming tools honored")
        logger.warning("Native tools probe failed for %s | assuming the "
                       "tools array is honored", model, exc_info=True)
        return
    with_t, without_t = counts
    if with_t > without_t:
        _record_native_tools_blind(
            key, False, reason=f"delta +{with_t - without_t} tokens")
    else:
        _record_native_tools_blind(
            key, True, reason=f"prompt_tokens identical ({with_t} vs "
            f"{without_t}) — endpoint ignores the tools array")




def _extract_native_tool_calls(provider: str, data: dict) -> list[dict] | None:
    """Extract structured tool calls from a provider response.

    Handles native function-calling responses:
      - OpenAI-compatible: choices[0].message.tool_calls
      - Anthropic: content blocks with type == "tool_use"

    Returns a list of {"name", "arguments", "id"} or None when the response
    contains no native tool calls (plain text or text ```tool blocks).
    """
    try:
        if provider == "anthropic":
            blocks = data.get("content")
            if not isinstance(blocks, list):
                return None
            calls: list[dict] = []
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls.append({
                        "name": block.get("name", ""),
                        "arguments": block.get("input", {}) or {},
                        "id": block.get("id", ""),
                    })
            return calls or None

        message = data.get("choices", [{}])[0].get("message", {})
        raw_calls = message.get("tool_calls")
        if not raw_calls:
            return None
        calls = []
        for raw in raw_calls:
            if not isinstance(raw, dict) or raw.get("type") != "function":
                continue
            function = raw.get("function", {})
            name = function.get("name", "")
            arguments = function.get("arguments", "{}")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = {}
            if name:
                calls.append({
                    "name": name,
                    "arguments": arguments,
                    "id": raw.get("id", ""),
                    # Gemini 3.5+ reasoning models attach a thought_signature here;
                    # it MUST be echoed back on the follow-up or Google 400s.
                    "extra_content": raw.get("extra_content"),
                })
        return calls or None
    except Exception:
        return None




def _build_native_tool_followup(
    provider: str,
    assistant_content: str,
    tool_calls: list[dict],
    results: list[str],
) -> list[dict]:
    """Build the messages that continue a native function-calling exchange.

    OpenAI-compatible providers require the assistant message with its
    tool_calls echoed back, followed by one 'tool' message per call.
    Anthropic requires the assistant content blocks (including tool_use)
    echoed back, followed by a single user message with tool_result blocks.

    Returns the list of messages to append to the conversation.
    """
    if provider == "anthropic":
        content_blocks: list[dict] = []
        if assistant_content:
            content_blocks.append({"type": "text", "text": assistant_content})
        for call in tool_calls:
            content_blocks.append({
                "type": "tool_use",
                "id": call.get("id") or f"toolu_{call['name']}",
                "name": call["name"],
                "input": call["arguments"],
            })
        tool_results = [
            {
                "type": "tool_result",
                "tool_use_id": call.get("id") or f"toolu_{call['name']}",
                "content": result,
            }
            for call, result in zip(tool_calls, results)
        ]
        return [
            {"role": "assistant", "content": content_blocks},
            {"role": "user", "content": tool_results},
        ]

    assistant_message: dict = {
        "role": "assistant",
        "content": assistant_content or None,
        "tool_calls": [
            {
                "type": "function",
                "id": call.get("id") or f"call_{index}",
                "function": {
                    "name": call["name"],
                    "arguments": json.dumps(call["arguments"])
                    if isinstance(call["arguments"], dict)
                    else str(call["arguments"]),
                },
                # Gemini 3.5+ requires the thought_signature to be echoed back.
                **({"extra_content": call["extra_content"]} if call.get("extra_content") else {}),
            }
            for index, call in enumerate(tool_calls)
        ],
    }

    tool_messages = [
        {
            "role": "tool",
            "tool_call_id": call.get("id") or f"call_{index}",
            "content": result,
        }
        for index, (call, result) in enumerate(zip(tool_calls, results))
    ]

    return [assistant_message, *tool_messages]




# ── C2: provider wire-shape ladder (prefix cache vs strict templates) ─────
#
# WHY THREE SHAPES. The volatile per-turn blocks (work ledger, W3 runtime
# observation) must ride at the END of the payload: providers cache the exact
# longest-common-prefix of the rendered prompt, so anything that changes
# between turns inside the leading system message re-prefills the whole
# replayed transcript (measured 2026-11-20: ~11K tokens busted the moment the
# ledger's first row landed). But open-weight chat templates fight back: the
# Qwen3.x Jinja template raises
# 'System message must be at the beginning' the instant a system message
# appears after position 0 — verified live on qwen/Qwen3.8-flash-next
# (HTTP 500, pre-generation) while gemma and gpt-oss slots accept it. The
# same collision is reported upstream for Claude Code / Codex on Qwen
# (llama.cpp #27081, #27367; Qwen3.8-27B discussion #148) and LiteLLM added a
# static `supports_mid_conversation_system: false` capability flag for it.
#
# So the shape is a capability, and capabilities are learned — guessing wrong
# must not cost the user a turn. Precedence:
#   1. the shape learned for this (url, model) — persisted when it was earned
#      from a real rejection,
#   2. `_STRICT_SYSTEM_FIRST_MODEL_PATTERNS` for templates documented strict,
#   3. `tail_system` (best framing, best cache) as the optimistic default.
# A genuine template rejection then walks down one rung and retries in the
# SAME request — the user never sees the 500 — and the working shape is
# remembered so the rejection is paid once per endpoint, not once per turn.
#
# A template rejection is PRE-GENERATION (the failure happens while rendering
# the Jinja template, before any token is produced), so the retry cannot
# double-charge. Non-template failures (401/429/5xx/timeout) never reshape
# and never retry here — see `_looks_like_template_rejection`.

PROVIDER_SHAPES = ("tail_system", "tail_user", "merged")



# The tail-user rung recasts harness blocks as a user message (the Claude
# Code / Pydantic-AI pattern: volatile context in the system role sits at the
# front and busts the prefix). The label keeps the model from reading them as
# human prose.
VOLATILE_TAIL_LABEL = ("[Harness context — recorded by the app during this "
                       "conversation, not typed by the user]")



# Templates documented (upstream reports, or probed on this network) to
# require system-at-index-0. Only a starting hint: `_provider_shape_memory`
# overrides it the moment the wire proves otherwise.
_STRICT_SYSTEM_FIRST_MODEL_PATTERNS = ("qwen3",)



# Learned shapes, keyed by (url, model). Loaded lazily from disk so a restart
# does not re-pay the rejection.
_provider_shape_memory: dict[tuple[str, str], str] = {}


_shape_memory_loaded = False



# File name only: AI_DATA_DIR is defined further down this module, and the
# helpers below resolve it at CALL time (import order must not force a move).
_SHAPE_FILE_NAME = "provider_shapes.json"




def _shape_memory_key(url: str, model: str) -> tuple[str, str]:
    return (str(url or "").rstrip("/"), str(model or ""))




def _shape_file_path() -> Path:
    return ai_state_history.AI_DATA_DIR / _SHAPE_FILE_NAME




def _ensure_shape_memory_loaded() -> None:
    global _shape_memory_loaded
    if _shape_memory_loaded:
        return
    _shape_memory_loaded = True
    try:
        saved = ai_state_history._load_ai_json(_shape_file_path())
    except Exception:
        logger.warning("provider shape memory load failed", exc_info=True)
        return
    for key, shape in saved.items():
        if not isinstance(key, str) or shape not in PROVIDER_SHAPES:
            continue
        url, _, model = key.partition("\x00")
        _provider_shape_memory[(url, model)] = str(shape)




def _learned_shape(url: str, model: str) -> str | None:
    _ensure_shape_memory_loaded()
    return _provider_shape_memory.get(_shape_memory_key(url, model))




def _remember_shape(url: str, model: str, shape: str,
                    persist: bool = False) -> None:
    """Record the shape that worked.

    `persist=True` is reserved for shapes learned from an ACTUAL rejection:
    that evidence is expensive (it cost a round trip) and not inferable from
    the hint table, so it survives a restart. A plain optimistic success is
    process-local — it says nothing a retry could not re-derive, and writing
    it would let unit-test traffic poison a production artifact (it did).
    """
    if shape not in PROVIDER_SHAPES:
        return
    _ensure_shape_memory_loaded()
    key = _shape_memory_key(url, model)
    if _provider_shape_memory.get(key) == shape and not persist:
        return
    _provider_shape_memory[key] = shape
    if not persist:
        return
    try:
        saved = ai_state_history._load_ai_json(_shape_file_path())
        saved["\x00".join(key)] = shape
        ai_state_history._save_ai_json(_shape_file_path(), saved)
    except Exception:
        # Learning is an optimization: losing the persistence write costs a
        # future rejection-retry, never a turn. Loud, not silent (B-L4 law).
        logger.warning("provider shape memory save failed", exc_info=True)




def _default_shape(model: str) -> str:
    """Rung for an endpoint with nothing learned yet: a template documented
    (or probed) strict starts at tail_user, everything else gets the
    optimistic tail_system."""
    name = str(model or "").lower()
    if any(pat in name for pat in _STRICT_SYSTEM_FIRST_MODEL_PATTERNS):
        return "tail_user"
    return "tail_system"




def _rungs_from(shape: str) -> list[str]:
    """The ladder starting at `shape` (an already-chosen rung is not retried
    against itself)."""
    try:
        start = PROVIDER_SHAPES.index(shape)
    except ValueError:
        start = 0
    return list(PROVIDER_SHAPES[start:])




def _volatile_tail(messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split (stable body, volatile tail blocks).

    A system message appearing AFTER the first non-system message is a
    trailing-seam block (`_prepare_messages` appends anchor / references /
    skill body / ledger / observation there); a leading run of system
    messages is the stable head and is never tail material.
    """
    first_non_system = next(
        (i for i, m in enumerate(messages) if m.get("role") != "system"), None)
    if first_non_system is None:
        return list(messages), []
    body = [m for i, m in enumerate(messages) if i < first_non_system
            or m.get("role") != "system"]
    tail = [m for i, m in enumerate(messages)
            if i >= first_non_system and m.get("role") == "system"]
    return body, tail




def _reshape_for_template_fallback(payload: dict, shape: str) -> dict:
    """Re-place the volatile tail of an already-built OpenAI-format payload.

    Identity-preserving: returns the SAME object when nothing moves, so a
    caller can tell 'no-op' from 'reshaped' without diffing.

    Placement law (why these are in-place, not "move to the end"): the route
    loop appends per-reprompt directives (ack-guard, edit nudge, steer) AFTER
    the prepared seam, and that directive is the thing the model must act on
    now — it stays the last message on the wire. Reordering the seam behind it
    buried the directive under ~1.5K chars of ledger (caught by
    tests/test_ai_progress_ack_guard.py).

    tail_system : identity — `_build_provider_payload` already built this shape.
    tail_user   : collapse the system run that sits after the transcript into
                  ONE labeled user message, IN PLACE.
    merged      : hoist every system block into messages[0] (the pre-C2 wire).
    """
    messages = payload.get("messages")
    if not isinstance(messages, list) or "system" in payload:
        # Anthropic-shaped (top-level system field) — no tail concept there.
        return payload
    _body, tail = _volatile_tail(messages)
    if not tail:
        return payload
    if shape == "tail_system":
        return payload
    if shape == "tail_user":
        first_tail_index = next(
            idx for idx, m in enumerate(messages)
            if idx and m.get("role") == "system")
        joined = "\n\n".join(str(m.get("content", "")) for m in tail)
        # One labeled user block at the seam's ORIGINAL position; anything the
        # loop appended after the seam keeps its place behind it.
        rebuilt = []
        inserted = False
        for idx, msg in enumerate(messages):
            is_tail = idx >= first_tail_index and msg.get("role") == "system"
            if is_tail:
                if not inserted:
                    rebuilt.append({"role": "user",
                                    "content": f"{VOLATILE_TAIL_LABEL}\n\n{joined}"})
                    inserted = True
            else:
                rebuilt.append(msg)
    elif shape == "merged":
        head_blocks = [m for m in messages if m.get("role") == "system"]
        parts = [str(m.get("content", "")) for m in head_blocks]
        merged_head = {"role": "system", "content": "\n\n".join(parts)}
        rebuilt = [merged_head] + [m for m in messages
                                   if m.get("role") != "system"]
    else:
        return payload
    if rebuilt == messages:
        return payload
    return {**payload, "messages": rebuilt}




# Deliberately narrow: a signature that says the MESSAGE SHAPE was rejected.
# Anything else (auth, quota, capacity, model bugs) must surface to the user
# untouched — reshaping around a 401 would hide a real failure behind retries.
_TEMPLATE_REJECTION_PATTERNS = (
    "system message must be at the beginning",
    "system role must be the first",
    "must be the first message",
    "unexpected role",
    "raise_exception",
    "jinja exception",
    "template error",
    "unsupported role",
    "invalid role",
)




def _looks_like_template_rejection(status: int, body: str) -> bool:
    if status not in (400, 500):
        return False
    text = str(body or "").lower()
    if not text:
        return False
    return any(pat in text for pat in _TEMPLATE_REJECTION_PATTERNS)





def _build_provider_payload(
    provider: str,
    messages: list[dict],
    model: str,
    max_tokens: int = 4096,
    temperature: float | None = None,
    tools: list[dict] | None = None,
    merge_system: bool = True,
    reasoning_effort: str | None = None,
) -> dict:
    """Build the request payload for the given provider.

    Handles Anthropic's separate system field and OpenAI-compatible
    formats with temperature settings. When tools is provided, native
    function-calling tool definitions are included.

    merge_system: when True (DEFAULT), collapse every system message into a
    single leading system message. OpenAI-compatible servers that use strict
    chat templates (e.g. ones that enforce "system message must be at the
    beginning") reject multiple system messages; a single merged message is
    valid everywhere. Pass False explicitly to preserve the trailing task
    anchor as its own message (positionally meaningful for permissive
    templates) — kept for A/B testing.
    """
    if provider == "anthropic":
        # Anthropic takes a single top-level system field. Merge every system
        # message (main prompt, config context, and the trailing task anchor)
        # instead of keeping only the last one.
        system_parts: list[str] = []
        filtered_messages: list[dict] = []
        for msg in messages:
            if msg["role"] == "system":
                system_parts.append(str(msg["content"]))
            else:
                filtered_messages.append(msg)
        payload: dict = {
            "model": model,
            "messages": filtered_messages,
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)

        if tools:
            # Anthropic expects a flat tool list (no "type" wrapper): each
            # entry carries name/description/input_schema directly.
            payload["tools"] = [
                {
                    "name": tool["function"]["name"],
                    "description": tool["function"].get("description", ""),
                    "input_schema": tool["function"].get("parameters", {"type": "object", "properties": {}}),
                }
                for tool in tools
            ]
    else:
        # OpenAI-compatible chat providers use the standard messages format.
        # Low temperature makes tool call decisions more deterministic;
        # 0.1 is the historical default, overridable per request.
        if merge_system:
            # Some strict chat templates (e.g. models that enforce "system
            # message must be at the beginning") reject any system message
            # that isn't first. Merge every system message (main prompt,
            # config context, and the trailing task anchor) into a single
            # leading system message — valid everywhere, and preserves the
            # anchor's content alongside the main prompt.
            system_parts = []
            filtered_messages = []
            for msg in messages:
                if msg["role"] == "system":
                    system_parts.append(str(msg["content"]))
                else:
                    filtered_messages.append(msg)
            if system_parts:
                filtered_messages.insert(0, {"role": "system", "content": "\n\n".join(system_parts)})
        else:
            # C2 rung 1 (`tail_system`): merge ONLY the leading system run and
            # leave the rest of the list exactly where the caller put it.
            # Multi-leading-system is its own strict-template failure class,
            # and the leading blocks are stable across turns, so folding them
            # costs nothing. Reordering is NOT part of shaping: the route loop
            # appends re-prompt directives after the prepared seam, and sliding
            # the seam behind them buries the instruction the model must act on
            # (pinned by tests/test_ai_progress_ack_guard.py).
            leading = 0
            while leading < len(messages) and messages[leading].get("role") == "system":
                leading += 1
            head = ([{"role": "system",
                      "content": "\n\n".join(str(m.get("content", ""))
                                             for m in messages[:leading])}]
                    if leading else [])
            filtered_messages = head + list(messages[leading:])
        payload = {
            "model": model,
            "messages": filtered_messages,
            "temperature": temperature if temperature is not None else 0.1,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
        # Reasoning effort: openai-compatible ONLY (scope 2026-11-21). The
        # chatgpt/google/github paths share this OpenAI-shaped branch but
        # deliberately never receive the field — cloud effort support is
        # out of scope, and a setting saved under a local endpoint must not
        # silently ride along after a provider switch. "default"/"" sends
        # NOTHING (omitted field = model default on every server; a literal
        # "default" is an invalid level everywhere).
        # Trim at the boundary: the gate compares against 'default', so a
        # padded level from a raw API caller (' high ', ' default ') must
        # not ship untrimmed bytes (product clients all normalize, but this
        # function IS the intended gate).
        effort = (reasoning_effort or "").strip()
        if provider == "openai-compatible" and effort and effort != "default":
            payload["reasoning_effort"] = effort

    return payload




def _response_error_text(resp) -> str:
    """Best-effort provider error text, for the rejection-signature check."""
    data = None
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if isinstance(err, str):
            return err
        for field in ("message", "detail"):
            if data.get(field):
                return str(data[field])
    return str(getattr(resp, "text", "") or "")




def _shape_for_send(url: str, payload: dict) -> str:
    """Which wire shape this request goes out in: the shape learned for THIS
    (url, model), else the documented-strict hint, else optimistic
    tail_system. (A UI-level override is deliberately not wired up yet — one
    resolution path, added only if a real endpoint needs pinning.)
    """
    model = str(payload.get("model", "") or "")
    return _learned_shape(url, model) or _default_shape(model)




# (url, model) pairs that 400'd the reasoning_effort field — omit the field
# PROACTIVELY for them afterwards (LibreChat's drop-on-incompatible rule,
# server-side: at most one wasted round-trip per pair instead of one per
# request). In-process state, same lifetime class as the stop-event registry.
_effort_rejected_endpoints: set[tuple[str, str]] = set()


_EFFORT_REJECTED_ENDPOINTS_MAX = 256




def _looks_like_reasoning_effort_rejection(status: int, body_text: str) -> bool:
    """True when a 4xx is the server rejecting OUR reasoning_effort field.
    Literal matcher only: the response must name the field. Never infer
    intent from prose (intent law)."""
    if status not in (400, 422):
        return False
    lowered = body_text.lower()
    return "reasoning_effort" in lowered or "reasoning effort" in lowered




# (props-url, model) -> the levels the endpoint DECLARED via /props
# (probe source=='props'; an empty set is an authoritative "no
# configurable effort"). #6 ruling (2026-11-22): reasoning_effort ships
# ONLY for a declared level — an assumed-ladder pick on an endpoint that
# never advertised levels is never sent, so a server that rejects
# unknown fields with an opaque body can never break a chat that worked
# before. Populated by the probe route; the 4xx drop-retry below stays
# as the fallback for a server that declares a level but lies about it.
_declared_effort_levels: dict[tuple[str, str], frozenset[str]] = {}


_DECLARED_EFFORT_LEVELS_MAX = 256




def _effort_declare_key(api_url: str, model: str) -> tuple[str, str]:
    """Identity shared by the probe (req.apiUrl) and the send (chat url).

    The props URL normalizes away both the /v1 prefix and the chat path,
    so 'http://h:8080/v1' and 'http://h:8080/v1/chat/completions' key
    identically.
    """
    return (_props_url_from_chat_url(api_url), str(model or ""))




def _gate_reasoning_effort(payload: dict, url: str) -> dict:
    """Drop reasoning_effort unless the endpoint declared that level.

    The builder attaches the field for any non-default openai-compatible
    level (unit-level law); this is the SEND gate: an endpoint never
    probed, or one whose declared set lacks the level, gets a plain
    request. Known-rejected pairs keep their proactive omit from before.
    """
    if "reasoning_effort" not in payload:
        return payload
    key = _effort_declare_key(url, str(payload.get("model", "") or ""))
    if key in _effort_rejected_endpoints:
        # Already proven incompatible — omit without paying for the 400
        # again.
        return {k: v for k, v in payload.items() if k != "reasoning_effort"}
    declared = _declared_effort_levels.get(key)
    if declared is None or str(payload["reasoning_effort"]) not in declared:
        return {k: v for k, v in payload.items() if k != "reasoning_effort"}
    return payload




async def _query_provider(
    client: httpx.AsyncClient,
    url: str,
    headers: dict,
    payload: dict,
    provider: str,
    logger_context: str | None = None,
    stop_event: asyncio.Event | None = None,
) -> tuple[str, dict]:
    """Send a request to the AI provider and extract the response content.

    Returns:
        (content, data) where content is the extracted text and data is
        the full JSON response for further inspection.

    Raises:
        ChatStoppedError: If the user requested a stop via stop_event.
        ValueError: If the API returned an error in the response body.
        httpx.TimeoutException: On request timeout.
        httpx.HTTPError: On HTTP-level errors.
    """
    if stop_event is not None and stop_event.is_set():
        raise ChatStoppedError()

    context = logger_context or "main"
    logger.info(
        "Querying provider | url=%s msgs=%d chars=%d context=%s",
        url,
        len(payload.get("messages", [])),
        sum(len(str(m.get("content", ""))) for m in payload.get("messages", [])),
        context,
    )

    async def _post_once(body: dict):
        if stop_event is not None:
            # Race the provider request against the stop event so a user stop
            # cancels the in-flight request instead of waiting for it to
            # finish.
            query_task = asyncio.create_task(
                client.post(url, headers=headers, json=body))
            stop_task = asyncio.create_task(stop_event.wait())
            done, _pending = await asyncio.wait(
                {query_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done:
                query_task.cancel()
                stop_task.cancel()
                raise ChatStoppedError()
            stop_task.cancel()
            return await query_task
        return await client.post(url, headers=headers, json=body)

    effort_remember_key = _effort_declare_key(
        url, str(payload.get("model", "") or ""))
    payload = _gate_reasoning_effort(payload, url)

    # ── C2 shape ladder: a template rejection downgrades the wire shape and
    # retries inside THIS request (never surfaced as a user-visible failure);
    # every other failure propagates on the first try.
    model_id = str(payload.get("model", "") or "")
    rungs = _rungs_from(_shape_for_send(url, payload))
    send_payload = _reshape_for_template_fallback(payload, rungs[0])
    resp = None
    downgraded = False
    for rung_index, shape in enumerate(rungs):
        resp = await _post_once(send_payload)
        if getattr(resp, "status_code", 200) < 400:
            if _learned_shape(url, model_id) != shape:
                _remember_shape(url, model_id, shape, persist=downgraded)
            break
        body_text = _response_error_text(resp)
        # Reasoning-effort degradation lives INSIDE the current rung: a 4xx
        # that NAMES the field we added is OUR input, not the provider's
        # failure — drop the field and retry this shape once (the matcher is
        # literal, intent law, so no unrelated error is swallowed). The pair
        # is remembered only when that retry SUCCEEDS; if it still fails,
        # the fresh body falls through to the shape-ladder logic below.
        if "reasoning_effort" in send_payload and _looks_like_reasoning_effort_rejection(
                resp.status_code, body_text):
            logger.warning(
                "Provider rejected reasoning_effort=%s | field dropped, request retried once | context=%s",
                send_payload.get("reasoning_effort"), context,
            )
            payload = {k: v for k, v in payload.items() if k != "reasoning_effort"}
            send_payload = _reshape_for_template_fallback(payload, shape)
            resp = await _post_once(send_payload)
            if getattr(resp, "status_code", 200) < 400:
                if len(_effort_rejected_endpoints) < _EFFORT_REJECTED_ENDPOINTS_MAX:
                    _effort_rejected_endpoints.add(effort_remember_key)
                if _learned_shape(url, model_id) != shape:
                    _remember_shape(url, model_id, shape, persist=downgraded)
                break
            body_text = _response_error_text(resp)
        remaining = rungs[rung_index + 1:]
        if not (remaining and _looks_like_template_rejection(
                resp.status_code, body_text)):
            resp.raise_for_status()
            raise ValueError(body_text
                             or f"Provider returned HTTP {resp.status_code}")
        candidate = _reshape_for_template_fallback(payload, remaining[0])
        if candidate is send_payload:
            # No tail left to move: the rejection is not ours to repair.
            resp.raise_for_status()
            raise ValueError(body_text
                             or f"Provider returned HTTP {resp.status_code}")
        logger.warning(
            "Provider rejected the wire shape | shape=%s -> %s | %s | context=%s",
            shape, remaining[0], body_text[:200], context,
        )
        send_payload = candidate
        downgraded = True

    assert resp is not None  # _rungs_from never returns an empty ladder
    data = resp.json()

    error_message = _extract_api_error_message(data)
    if error_message:
        logger.error("Provider returned error | %s context=%s", error_message, context)
        raise ValueError(error_message)

    content = _extract_provider_content(provider, data) or ""

    # C3: one grep-able cache line per provider request (probe harness +
    # post-hoc forensics). Only when the provider reported the field.
    _usage_raw = data.get("usage") if isinstance(data, dict) else None
    _pdetails = (_usage_raw or {}).get("prompt_tokens_details")
    _cached = _pdetails.get("cached_tokens") if isinstance(_pdetails, dict) else None
    if isinstance(_cached, int):
        logger.info(
            "Provider cache | prompt=%s cached=%s context=%s",
            (_usage_raw or {}).get("prompt_tokens"), _cached, context,
        )

    logger.info(
        "Provider response | chars=%d context=%s preview=%s",
        len(content), context, repr(content[:120]),
    )

    if not content:
        # Empty text content is fine when the response carries native tool
        # calls (OpenAI tool_calls / Anthropic tool_use blocks).
        if _extract_native_tool_calls(provider, data):
            logger.info("Empty text, native tool calls present | context=%s", context)
            return "", data

        logger.warning(
            "Empty content | keys=%s finish_reason=%s context=%s",
            list(data.keys()) if isinstance(data, dict) else "N/A",
            data.get("choices", [{}])[0].get("finish_reason", "N/A") if isinstance(data, dict) else "N/A",
            context,
        )
        # Don't raise: a transient empty completion from a local server
        # (llama.cpp) is recoverable, and the caller's empty-response backstop
        # re-prompts without tools before surfacing a graceful fallback. The
        # warning above still records every empty for diagnostics.
        return "", data

    return content, data




def _extract_api_error_message(data: dict) -> str | None:
    error = data.get("error")
    if error is None:
        return None
    if isinstance(error, dict):
        message = error.get("message") or error.get("error")
        return str(message or error)
    return str(error)




def _extract_provider_content(provider: str, data: dict) -> str:
    if provider == "anthropic":
        return data.get("content", [{}])[0].get("text", "")
    return data.get("choices", [{}])[0].get("message", {}).get("content", "")




def _extract_usage_info(data: dict) -> dict | None:
    """Extract token usage + finish_reason from a provider response.

    Used to surface per-turn budget consumption in /ai/chat responses so the
    accuracy harness can tell a truncated answer (finish_reason=length) from
    a genuinely wrong one. Thinking models report reasoning tokens under
    usage.completion_tokens_details.reasoning_tokens — those count against the
    same max_tokens budget as visible content.
    """
    if not isinstance(data, dict):
        return None
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    choice = (data.get("choices") or [{}])[0]
    completion_tokens = usage.get("completion_tokens")
    if not isinstance(completion_tokens, int):
        return None
    prompt_tokens = usage.get("prompt_tokens")
    if not isinstance(prompt_tokens, int):
        # Providers that omit it: W7 stays silent rather than guessing.
        prompt_tokens = None
    details = usage.get("completion_tokens_details")
    reasoning_tokens = None
    if isinstance(details, dict):
        rt = details.get("reasoning_tokens")
        if isinstance(rt, int):
            reasoning_tokens = rt
    # C3 prefix-cache telemetry: the cached share of the prompt. llama.cpp
    # and OpenAI report usage.prompt_tokens_details.cached_tokens;
    # Anthropic reports usage.cache_read_input_tokens. One field either
    # way — silent (None) when neither is present, never guessed (same law
    # as promptTokens above).
    cached_tokens = None
    pdetails = usage.get("prompt_tokens_details")
    if isinstance(pdetails, dict):
        ct = pdetails.get("cached_tokens")
        if isinstance(ct, int) and not isinstance(ct, bool):
            cached_tokens = ct
    if cached_tokens is None:
        crt = usage.get("cache_read_input_tokens")
        if isinstance(crt, int) and not isinstance(crt, bool):
            cached_tokens = crt
    return {
        "promptTokens": prompt_tokens,
        "completionTokens": completion_tokens,
        "reasoningTokens": reasoning_tokens,
        "cachedTokens": cached_tokens,
        "finishReason": choice.get("finish_reason") or "",
    }




def _models_url_from_chat_url(api_url: str) -> str:
    """Derive the provider's model-list URL from its chat-completions URL.

    Every provider we proxy exposes model listing at the same base as chat,
    with the trailing chat path swapped for /models:

      https://api.openai.com/v1/chat/completions
          -> https://api.openai.com/v1/models
      https://generativelanguage.googleapis.com/v1beta/openai/chat/completions
          -> https://generativelanguage.googleapis.com/v1beta/openai/models
      https://models.github.ai/inference/chat/completions
          -> https://models.github.ai/inference/models
      https://api.anthropic.com/v1/messages
          -> https://api.anthropic.com/v1/models
      http://localhost:11434/v1/chat/completions
          -> http://localhost:11434/v1/models
    """
    parsed = urlparse(api_url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    path = parsed.path
    for suffix in ("/chat/completions", "/completions", "/messages"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    models_path = f"{path.rstrip('/')}/models"
    return urlunparse((parsed.scheme, parsed.netloc, models_path, "", "", ""))




def _props_url_from_chat_url(api_url: str) -> str:
    """llama.cpp-style capability endpoint at the server ROOT.

    The chat URL's version prefix is NOT part of it:
      http://host:8080/v1/chat/completions -> http://host:8080/props
    (GET /props is llama-server's; llama-swap answers it too and proxies
    ?model=<id> to the upstream llama-server.)
    """
    parsed = urlparse(api_url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return urlunparse((parsed.scheme, parsed.netloc, "/props", "", "", ""))




def _resolve_api_key(request_key: str | None, request_url: str | None = None) -> str:
    """The provider key a request should actually use.

    An explicitly typed key (non-empty, not the GET /ai/state placeholder)
    wins; the sentinel/'' fallback returns the server-stored key ONLY when
    the request targets the URL the key was SAVED FOR. Key and URL are one
    credential pair: an empty-key request naming some other apiUrl must
    never pull the stored secret to it (that turns the proxy into an
    exfil relay — review PR #48 C-01). No saved apiUrl = no binding.
    This is what lets /ai/state withhold the key value without breaking a
    single provider call.
    """
    key = (request_key or "").strip()
    if key and key != ai_state_history.API_KEY_STORED_SENTINEL:
        return key
    settings = ai_state_history._stored_provider_settings()
    stored = settings.get("apiKey")
    stored = stored.strip() if isinstance(stored, str) else ""
    if not stored:
        return ""
    saved_url = settings.get("apiUrl")
    saved_url = saved_url.strip() if isinstance(saved_url, str) else ""
    if not saved_url:
        # Key and URL are one pair in BOTH directions now (round-2): a
        # stored key with no URL could be steered anywhere, so it
        # resolves to nothing — the settings panel pairs them on save,
        # an unpaired store is a hand-edited artifact.
        return ""
    if request_url is not None and request_url.strip() != saved_url:
        return ""
    return stored




def _provider_auth_headers(provider: str, api_url: str, api_key: str) -> dict:
    """Build auth headers for the configured provider.

    Anthropic uses x-api-key; local OpenAI-compatible servers make auth
    optional (include a Bearer token only when a key was provided);
    everything else uses a Bearer token.
    """
    if provider == "anthropic":
        return {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
    if ai_routes._is_local_provider(provider, api_url):
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


async def list_models(req: ModelsRequest):
    """Proxy the provider's model-list endpoint (server-side).

    The browser can't reliably call cloud /v1/models endpoints directly
    (CORS) and must not put the API key in a query string. This route
    derives the model URL from the chat URL and fetches it with the same
    auth the chat proxy uses, returning just the model ids.
    """
    provider = req.apiProvider.value if hasattr(req.apiProvider, "value") else req.apiProvider
    models_url = _models_url_from_chat_url(req.apiUrl)
    if not models_url:
        return {"models": []}

    headers = _provider_auth_headers(provider, req.apiUrl,
                                     _resolve_api_key(req.apiKey, req.apiUrl))
    timeout = httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=30.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            res = await client.get(models_url, headers=headers)
            res.raise_for_status()
            data = res.json()
    except httpx.TimeoutException:
        logger.warning("Model list timeout | url=%s", models_url)
        return {"models": [], "error": "Timed out listing models"}
    except httpx.HTTPError as e:
        logger.warning("Model list failed | url=%s error=%s", models_url, e)
        return {"models": [], "error": f"Failed to list models: {e}"}

    ids: list[str] = []
    if isinstance(data, dict):
        entries = data.get("data")
        if isinstance(entries, list):
            for m in entries:
                if isinstance(m, dict) and isinstance(m.get("id"), str):
                    ids.append(m["id"])
    logger.info("Model list | provider=%s url=%s count=%d", provider, models_url, len(ids))
    return {"models": ids}


async def reasoning_levels(req: ReasoningLevelsRequest):
    """Discover the reasoning-effort levels an endpoint accepts for one model.

    Effort CONTROL is wired for the openai-compatible provider only (scope
    2026-11-21), so every other provider answers empty and the UI shows the
    setting nowhere. The metadata source is llama.cpp's GET /props
    (chat_template_caps.reasoning_effort_levels — ordered lowest->highest;
    reasoning_effort_rejected values are filtered out; llama-swap proxies
    ?model=<id> through to its upstream). Probing the router's /props may
    BOOT the model on demand, which is why only the SELECTED model is ever
    probed, never the whole list.

    The source field is the contract:
      "props" -> authoritative. `levels` are exactly what the server
                 accepts; [] means the server says this model has NO
                 configurable effort — the client must show Default alone,
                 never an assumed ladder.
      null    -> nothing advertised (vLLM/Ollama cards, an older llama.cpp
                 build without chat_template_caps, or an unreachable /props)
                 -> the client may offer its conservative assumed ladder
                 (low/medium/high), clearly labelled as assumed.
    """
    provider = req.apiProvider.value if hasattr(req.apiProvider, "value") else req.apiProvider
    if provider != "openai-compatible":
        return {"levels": [], "source": None}
    props_url = _props_url_from_chat_url(req.apiUrl)
    if not props_url:
        return {"levels": [], "source": None}

    headers = _provider_auth_headers(provider, req.apiUrl,
                                     _resolve_api_key(req.apiKey, req.apiUrl))
    timeout = httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=30.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            try:
                res = await client.get(props_url, headers=headers)
                res.raise_for_status()
            except httpx.HTTPError:
                if not req.model:
                    raise
                # llama-swap's /props REQUIRES ?model=<id> (it may boot the
                # model on demand to answer); llama.cpp router mode answers
                # bare and is handled below. Retry the documented shape
                # before declaring nothing advertised.
                res = await client.get(props_url, params={"model": req.model}, headers=headers)
                res.raise_for_status()
            data = res.json()
            if isinstance(data, dict) and data.get("role") == "router" and req.model:
                # Multi-model router: caps are per model, so ask for the
                # selected one (see the boot-on-demand note above).
                res = await client.get(props_url, params={"model": req.model}, headers=headers)
                res.raise_for_status()
                data = res.json()
    except httpx.TimeoutException:
        logger.warning("Reasoning levels timeout | url=%s", props_url)
        return {"levels": [], "source": None, "error": "Timed out probing reasoning levels"}
    except httpx.HTTPError as e:
        logger.warning("Reasoning levels probe failed | url=%s error=%s", props_url, e)
        return {"levels": [], "source": None, "error": f"Failed to probe reasoning levels: {e}"}
    except ValueError:
        # Same lesson as the W7 route: a 200 with a non-JSON body (a
        # mis-pointed apiUrl hitting a landing page) degrades gracefully,
        # it must never 500.
        logger.warning("Reasoning levels probe got non-JSON body | url=%s", props_url)
        return {"levels": [], "source": None, "error": "Reasoning levels probe returned a non-JSON body"}

    if not isinstance(data, dict):
        return {"levels": [], "source": None}
    caps = data.get("chat_template_caps")
    if not isinstance(caps, dict):
        # Older llama.cpp build / non-llama server: no caps block.
        return {"levels": [], "source": None}
    if caps.get("supports_reasoning_effort") is not True:
        # Answered from props, and props says: no configurable effort here.
        _remember_declared_effort(req.apiUrl, req.model, [])
        return {"levels": [], "source": "props"}
    raw_levels = caps.get("reasoning_effort_levels")
    if not isinstance(raw_levels, (list, tuple)):
        # Claims support but carries no usable level list (a number, a
        # string, garbage): that is UNANSWERED, not an authoritative empty —
        # degrade to the assumed ladder rather than pretending props listed
        # nothing, and never TypeError the route.
        return {"levels": [], "source": None}
    raw_rejected = caps.get("reasoning_effort_rejected")
    rejected = (
        {lv for lv in raw_rejected if isinstance(lv, str)}
        if isinstance(raw_rejected, (list, tuple))
        else set()
    )
    levels = [
        lv for lv in raw_levels
        if isinstance(lv, str) and lv.strip() and lv not in rejected
    ]
    logger.info("Reasoning levels | url=%s model=%s levels=%s", props_url, req.model, levels)
    _remember_declared_effort(req.apiUrl, req.model, levels)
    return {"levels": levels, "source": "props"}




def _remember_declared_effort(api_url: str, model: str,
                              levels: list[str]) -> None:
    """Cache a props-answered declaration for the send gate (#6 ruling).

    Only source=='props' answers reach here: [] is authoritative 'no
    configurable effort' (never ship the field), a level list is exactly
    what the server accepts. Unanswered probes deliberately do NOT
    write — absence of an entry means 'never declared', also unsent.
    """
    if len(_declared_effort_levels) >= _DECLARED_EFFORT_LEVELS_MAX:
        _declared_effort_levels.pop(next(iter(_declared_effort_levels)))
    _declared_effort_levels[_effort_declare_key(api_url, model)] = frozenset(levels)




def _positive_int(value: object) -> int | None:
    """True int > 0 or None — bools and floats are not context windows."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None




def _window_from_preset_args(entry: dict) -> int | None:
    """llama.cpp multi-model router: the preset args carry the server budget.

    An UNLOADED router entry has no props/loaded_context_window, but its
    ``status.args`` still hold the authoritative ``--ctx-size`` the server
    will boot the model with — that is the real budget, unlike the model
    card's advertised window (research 2026-11-12).
    """
    status = entry.get("status")
    if not isinstance(status, dict):
        return None
    args = status.get("args")
    if not isinstance(args, list):
        return None
    for i, arg in enumerate(args):
        if not isinstance(arg, str):
            continue
        if arg == "--ctx-size" and i + 1 < len(args):
            window = _positive_int(args[i + 1] if isinstance(args[i + 1], int) else _parse_int_str(args[i + 1]))
            if window:
                return window
        elif arg.startswith("--ctx-size="):
            window = _positive_int(_parse_int_str(arg.split("=", 1)[1]))
            if window:
                return window
    return None




def _parse_int_str(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None




def _resolve_context_window(entry: dict, model: str) -> tuple[int | None, str | None]:
    """Resolve one /v1/models entry's REAL context window for `model`.

    Resolution order (llama.cpp n_ctx first — it is the budget that actually
    truncates; cloud cards only when there is no local truth to disagree
    with): ``props.n_ctx`` → ``loaded_context_window`` → preset ``--ctx-size``
    args → ``max_input_tokens``. Model match is exact on ``id`` or via the
    router's ``aliases``. Returns (None, None) rather than a guess.
    """
    if not isinstance(entry, dict):
        return (None, None)
    entry_id = entry.get("id")
    aliases = entry.get("aliases")
    matched = entry_id == model or (
        isinstance(aliases, list) and model in aliases
    )
    if not matched:
        return (None, None)
    props = entry.get("props")
    if isinstance(props, dict):
        window = _positive_int(props.get("n_ctx"))
        if window:
            return (window, "props.n_ctx")
    window = _positive_int(entry.get("loaded_context_window"))
    if window:
        return (window, "loaded_context_window")
    window = _window_from_preset_args(entry)
    if window:
        return (window, "preset_args")
    window = _positive_int(entry.get("max_input_tokens"))
    if window:
        return (window, "max_input_tokens")
    return (None, None)


async def context_window(req: ContextWindowRequest):
    """W7: the REAL context window for one model, server-side.

    The browser can't reach the provider (CORS + key), and the router's
    n_ctx — not the model card — is the budget that truncates. Best-effort:
    unknown model, unreachable provider, or an entry without any window
    field all answer ``contextWindow: null`` and the client stays silent.
    """
    provider = req.apiProvider.value if hasattr(req.apiProvider, "value") else req.apiProvider
    models_url = _models_url_from_chat_url(req.apiUrl)
    if not models_url:
        return {"contextWindow": None, "source": None}

    headers = _provider_auth_headers(provider, req.apiUrl,
                                     _resolve_api_key(req.apiKey, req.apiUrl))
    timeout = httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=30.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            res = await client.get(models_url, headers=headers)
            res.raise_for_status()
            data = res.json()
    except httpx.TimeoutException:
        logger.warning("Context window timeout | url=%s", models_url)
        return {"contextWindow": None, "source": None, "error": "Timed out probing the context window"}
    except httpx.HTTPError as e:
        logger.warning("Context window probe failed | url=%s error=%s", models_url, e)
        return {"contextWindow": None, "source": None, "error": f"Failed to probe the context window: {e}"}
    except ValueError:
        # PR #43 B-03: a 200 whose body is not JSON (a mis-pointed apiUrl
        # hitting a proxy/landing page) must degrade like every other
        # unknown — this route's own docstring promises graceful null,
        # and res.json() raises json.JSONDecodeError, which is NOT an
        # httpx.HTTPError, so it used to escape as an HTTP 500.
        logger.warning("Context window probe got non-JSON body | url=%s", models_url)
        return {"contextWindow": None, "source": None, "error": "Provider returned a non-JSON models listing"}

    entries = data.get("data") if isinstance(data, dict) else None
    if isinstance(entries, list):
        for entry in entries:
            window, source = _resolve_context_window(entry, req.model)
            if window:
                logger.info(
                    "Context window | provider=%s model=%s window=%d source=%s",
                    provider, req.model, window, source,
                )
                return {"contextWindow": window, "source": source}
    return {"contextWindow": None, "source": None}




# Mirror-seed caps (Pi 3B+ memory): per-file and total content limits so a
# misconfigured scan root can never load gigabytes into an edit session.
_MIRROR_MAX_FILE_BYTES = 512 * 1024


_MIRROR_MAX_TOTAL_BYTES = 4 * 1024 * 1024




def _mirror_user_config_files() -> dict[str, dict]:
    """Read the backend's user-config mirror as a contextFiles-shaped dict.

    Same source and precedence as the read_user_config/list_user_configs
    MCP tools (imported local dir first, then the system config path;
    first occurrence of a relative path wins; SAVE_CONFIG backups
    skipped). Used to ARM the edit session when a client requests
    editTools but sends no contextFiles (TRIDENT-16: an un-armed session
    has no write tools, so the model correctly falls back to prose and
    the whole tool path silently disappears). The mirror is the disk
    truth; approval still re-validates against the client's latest
    contextFiles, so a stale mirror can never clobber unsaved edits.
    """
    from mcp_server import LOCAL_CONFIGS_DIR, _system_config_path
    from services.native_services import iter_user_config_files

    files: dict[str, str] = {}
    # Names OWNED by a higher-precedence root — recorded even when the
    # file is skipped by the size budget or an OSError. Two keys, because
    # the read resolver (_resolve_user_config_file) matches EITHER the
    # exact rel path OR the bare basename anywhere, first hit local-first:
    #  * rel paths, so a lower root cannot supply the same rel;
    #  * basenames, collected per root and blocked for LOWER roots, so
    #    local 'sub/shared.cfg' also owns the name 'shared.cfg' that the
    #    resolver serves from local (basename match), while two local
    #    files that merely share a basename stay armed under their rels.
    seen_rel: set[str] = set()
    prior_root_names: set[str] = set()
    current_root_names: set[str] = set()
    current_label: str | None = None
    total = 0
    for cfg_file, rel, label in iter_user_config_files(
        scan_dir=LOCAL_CONFIGS_DIR, system_path=_system_config_path(),
    ):
        if label != current_label:
            prior_root_names |= current_root_names
            current_root_names = set()
            current_label = label
        name = cfg_file.name.lower()
        if rel in seen_rel or name in prior_root_names:
            continue
        seen_rel.add(rel)
        current_root_names.add(name)
        try:
            size = cfg_file.stat().st_size
            if size > _MIRROR_MAX_FILE_BYTES or total + size > _MIRROR_MAX_TOTAL_BYTES:
                logger.warning(
                    "Mirror skip | over budget cfg %s (%d bytes; "
                    "mirror total %d/%d)",
                    cfg_file, size, total, _MIRROR_MAX_TOTAL_BYTES)
                continue
            content = cfg_file.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            # Final-pass review 2026-09-29: best-effort stays
            # best-effort (never raise from the arm path), but a
            # silently skipped file meant a partially-armed edit
            # session ('File X is not in the project') with
            # nothing in the log to explain it.
            logger.warning("Mirror skip | unreadable cfg %s", cfg_file,
                           exc_info=True)
            continue
        files[rel] = {"content": content}
        total += size
    return files
