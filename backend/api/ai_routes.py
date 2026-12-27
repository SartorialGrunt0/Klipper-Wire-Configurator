"""Klipper Wire Configurator - AI Chat Backend Proxy

LF-B1 split: prompt assembly -> api.ai_prompts, tool-call parsing ->
api.ai_tool_parsing, tool execution + provider payload/query ->
api.ai_provider_payload, the /ai/chat loop -> api.ai_chat_proxy,
state/history storage -> api.ai_state_history. Kept here: models, control
routes and every route shell / FastAPI wiring.
"""
import asyncio
import logging
import time
from collections import OrderedDict
from enum import Enum
from pathlib import Path
import re
import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel
from services import approval as approval_mod

router = APIRouter()

# ── Logging ────────────────────────────────────────────────────────────
logger = logging.getLogger("kwc.ai")
logger.setLevel(logging.DEBUG)

BACKEND_DIR = Path(__file__).parent.parent
AI_CHAT_LOG = BACKEND_DIR / "ai_chat.log"

# Add handlers if none exist (avoids duplicate handlers on reload)
if not logger.handlers:
    # Console handler (stdout) for live visibility
    _console_handler = logging.StreamHandler()
    _console_handler.setLevel(logging.DEBUG)
    # File handler for persistent record
    _file_handler = logging.FileHandler(AI_CHAT_LOG, mode="a", encoding="utf-8")
    _file_handler.setLevel(logging.DEBUG)
    _formatter = logging.Formatter(
        "%(asctime)s [AI %(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    _console_handler.setFormatter(_formatter)
    _file_handler.setFormatter(_formatter)
    logger.addHandler(_console_handler)
    logger.addHandler(_file_handler)
    # Prevent propagating to root logger's handlers (avoid double output)
    logger.propagate = False


class AiProvider(str, Enum):
    chatgpt = "chatgpt"
    google = "google"
    anthropic = "anthropic"
    github = "github"
    openai_compatible = "openai-compatible"

class ModelsRequest(BaseModel):
    """Model-list proxy request — mirrors the fields the chat proxy needs."""
    apiKey: str = ""
    apiUrl: str = "https://api.openai.com/v1/chat/completions"
    apiProvider: AiProvider = AiProvider.chatgpt


class ContextWindowRequest(ModelsRequest):
    """W7 context-window probe: the same credentials plus the active model."""
    model: str = ""


class ReasoningLevelsRequest(ContextWindowRequest):
    """Reasoning-effort discovery: the same credentials + active model."""


class ChatRequest(BaseModel):
    messages: list[dict]
    apiKey: str
    model: str = "gpt-4o"
    apiUrl: str = "https://api.openai.com/v1/chat/completions"
    apiProvider: AiProvider = AiProvider.chatgpt
    requestId: str | None = None
    maxTokens: int = 4096
    # Sampling temperature. None = use the provider's default for the
    # request type (0.1 for OpenAI-compatible, Anthropic's default otherwise).
    temperature: float | None = None
    # Loaded user-config content sent by the frontend (filename ->
    # {"content", "label"}) for the config-grounding fallback. Held
    # server-side only — it is NOT injected into the first prompt; the
    # fallback uses it when the model answers without calling any tool.
    contextFiles: dict[str, dict[str, str]] = {}
    # Tool-calling protocol override (frontend setting / harness runs).
    # "auto" (default) uses NATIVE function calling for every provider,
    # local llama.cpp included — the machine channel keeps protocol text out
    # of prompts and results out of user-role messages (verified b456
    # --jinja 2026-09); the loop still regex-extracts text calls as a
    # fallback. "text" forces the ```tool protocol (escape hatch for
    # servers that advertise tools but emit template garbage); "native"
    #    pins native explicitly. scripts/ai_chat_accuracy_test.py A/Bs these.
    toolProtocol: str = "auto"
    # Reasoning-effort override (frontend setting / harness runs). The level
    # string is forwarded verbatim as top-level `reasoning_effort`, and ONLY
    # for the openai-compatible provider (scope call 2026-11-21) — the field
    # is the OpenAI-standard one and every OpenAI-compatible server that
    # honors reasoning accepts it (llama.cpp, vLLM, Ollama /v1; llama-swap
    # forwards unknown body keys untouched to its upstream). "default" or
    # "" = send NOTHING: an omitted field means the model default on every
    # server, while a literal "default" string is not a valid level anywhere
    # (llama.cpp would pass it into the chat template). Levels come from
    # POST /ai/reasoning-levels; a server that rejects the chosen value gets
    # the field stripped and the request retried ONCE inside _query_provider.
    reasoningEffort: str = "default"
    # Tool-mediated editing override (harness A/B runs ONLY; the frontend
    # never sends it). The write tools are unconditional product behavior
    # since the Phase-6 flag removal (2026-09-24); True/False forces
    # them on/off for this request only (False = read-only arm). Mirrors
    # the toolProtocol precedent so A/B runs don't need backend restarts.
    editTools: bool | None = None
    # Native-turn head catalog override (harness A/B runs ONLY; the
    # frontend never sends it). None (default) = AUTO: the per-tool
    # snippet catalog rides the head ONLY on text turns or endpoints
    # detected tools-blind (native turns ship tools once, via the array).
    # False/True force the catalog off/on for this request regardless of
    # the recorded verdict (scripts/ai_chat_accuracy_test.py
    # --native-catalog).
    nativeCatalog: bool | None = None
    # Skill-gate override (harness A/B runs ONLY; the frontend never
    # sends it). The model-triggered skill gate is product behavior:
    # write tools stay hidden until the model calls load_skill itself.
    # True forces the skill ACTIVE for the request (write tools advertised
    # immediately) so SKILL-* evals can grade traces on both arms;
    # None/False = the model must call load_skill to unlock the write
    # tools.
    editSkill: bool | None = None
    # Names of skills whose load_skill ACTUALLY ran in THIS conversation
    # (W4-R2 generalization of the W0 editSkillLoaded boolean — single
    # path, the boolean is deleted). Derived by the CLIENT from its stored
    # tool trace (frontend/src/utils/chatSkillTrace.ts): the frontend's
    # lean replay strips native tool_calls, so without this the gate
    # re-closes on every follow-up turn and sticky knowledge bodies are
    # lost. Conversation-scoped (derived per send from the conversation's
    # own trace, never a global setting). config-editing here STARTS the
    # request armed (atomic armament: tools + body move together); STICKY
    # non-gating skills here (macro-authoring) re-inject their body at the
    # trailing seam. Knowledge names NEVER arm write tools by themselves —
    # gates_write in _SKILL_REGISTRY is the only unlock. The harness
    # editSkill override above still wins for the edit gate.
    loadedSkills: list[str] = []
    # Conversation work-ledger (W6): per-section outcomes of the model's
    # own write tools across earlier turns — staged rows plus the human's
    # kept/undone review decisions plus failures with the harness's error
    # line. Derived client-side (utils/chatWorkLedger + workLedgerStore):
    # the review ledger splices silently and the lean replay strips tool
    # results, so kept/undone is the ONE record that exists only on the
    # client. Same trust class as editSkillLoaded/contextFiles (the client
    # is ground truth for its own state). The backend renders it verbatim
    # as one trailing system message and NEVER decides anything from it
    # (review law: the backend re-delivers the record, decisions stay
    # client-side); names + verdicts only, no payloads.
    workLedger: list[dict] = []
    # C1 ledger byte-stability: the client's user-message count at send
    # time (the absolute turn the ledger is rendered against). With rows
    # carrying absolute turnOrdinal values the rendered '- turn N:'
    # headers stop recomputing every send — the merged system prefix
    # stays byte-identical turn to turn and the provider's prefix cache
    # keeps hitting. Absent = legacy client: rows render via turnOffset
    # with the old relative labels.
    workLedgerCurrentTurn: int | None = None
    # Approval-gate override (harness A/B runs ONLY; the frontend never
    # sends it). INERT since the post-hoc review change (2026-10-02):
    # nothing in the edit path suspends, so there is no wait to skip and
    # nothing reads this field today — this declaration is its only
    # occurrence in the backend.
    #
    # KEPT ON PURPOSE as the bypass hook for the DORMANT gate. When the
    # first IRREVERSIBLE tool lands (a disk write, a firmware restart, a
    # command sent to the printer) the gate gets a caller back, and a
    # bank question covering that tool needs this flag to run past the
    # card. See the REVIVAL note on _run_approval_gate for the wiring.
    #
    # It never guarded against a 422 — pydantic ignores unknown request
    # fields (ChatRequest sets no extra="forbid"), so a stale sender
    # cannot fail here either way. The hook is the only reason to keep it.
    #
    # Do NOT point this at an IRREVERSIBLE tool without deciding that
    # deliberately: a blanket harness auto-approve on the irreversible
    # class is exactly what the gate exists to prevent.
    autoApproveEdits: bool = False
    # Merge every system message into a single leading system message.
    # Default off: most OpenAI-compatible servers accept multiple system
    # messages and the trailing task anchor is positionally meaningful
    # (it points the model at the last user message after tool rounds).
    # Some strict chat templates (e.g. models enforcing "system message
    # must be at the beginning") reject any non-leading system message.
    # Merge is now the DEFAULT for every OpenAI-compatible request — a
    # single leading system message is the canonical shape every server
    # accepts. Set False explicitly only for A/B testing the trailing
    # task-anchor position.
    # C2 (2026-11-20): the DEFAULT FLIPPED to False. Merging every system
    # block into messages[0] is what parked the volatile work-ledger AHEAD of
    # the replayed transcript, so its first-appearance byte busted ~11K tokens
    # of cache. Strict system-first templates (Qwen3.x) are now answered by
    # the wire-shape ladder in _query_provider instead of by this flag, which
    # stays available as an explicit override.
    mergeSystemMessages: bool = False
    # Explicitly attached context from the docked text-view panel: highlighted
    # line ranges and pinned tree rows, each with the findings in its scope as
    # the FRONTEND resolved them (severity visibility is frontend state, so the
    # server cannot re-derive which tiers the user wants to see).
    #
    # Rendered server-side into one extra system message. Empty (the default)
    # adds nothing at all, so an ordinary turn's prompt is byte-identical to
    # what it was before this feature existed.
    context_references: list[dict] = []
    # W8 pre-flight: the REAL context window the CLIENT already probed via
    # /ai/context-window (W7's store), sent per request so the backend can
    # refuse an obviously-over prompt without spending a provider call —
    # llama.cpp hangs rather than errors on over-long prompts, and the chat
    # path has no response timeout by design. Null/omitted = unknown window
    # = no block (W7 law: silence over guessing); harness and older clients
    # never send it.
    knownContextWindow: int | None = None
    # Prose-draft machinery (the fullRewriteGuard request field, server-side
    # draft validation/audit, and the KWC_SERVER_DRAFT_VALIDATION /
    # KWC_POST_APPLY_AUDIT env switches) was removed with the Phase-4 ratchet
    # (2026-09-22): prose→draft ingestion no longer exists.


@router.get("/ai/chat/approval")
async def chat_approval_poll(requestId: str = ""):
    """Poll the pending approval card for an in-flight /ai/chat request.

    The chat request itself stays open while the loop suspends on the
    approval Future (plan §97); the frontend discovers the card through
    this lightweight poll. ``{pending: false}`` when no card is open.
    """
    if not requestId:
        return {"pending": False}
    approval = approval_mod.find_approval_for_request(requestId)
    if approval is None:
        return {"pending": False}
    return {"pending": True, **approval.card_payload()}


class ApprovalDecisionRequest(BaseModel):
    approvalId: str
    decision: str  # "approve" | "decline"
    reason: str = ""
    # Frontend's latest working content at decision time ({file: {content,
    # label}}). An approve re-applies the op against THIS state — a manual
    # edit during the pending window can invalidate an anchor or create a
    # new error (never clobber).
    contextFiles: dict[str, dict[str, str]] = {}


@router.post("/ai/chat/approval")
async def chat_approval_decide(req: ApprovalDecisionRequest):
    """Resolve a pending approval card.

    approve  → op re-validated+committed against contextFiles (when
               provided); decision accepted only if clean. On anchor
               miss / new errors the decision is NOT accepted:
               {status: 'invalidated', reason} and the card stays open
               (user can decline or resolve the conflict and retry).
    decline  → accepted immediately; the model loop resumes with an
               honest declined tool result.
    """
    approval = approval_mod.get_approval(req.approvalId)
    if approval is None:
        # A decided-then-removed card answers already_decided, not
        # not_found (race: the loop completed between the first decision
        # and this POST). See approval_mod.remove_approval()'s tombstone.
        if approval_mod.was_decided(req.approvalId):
            return {"status": "already_decided"}
        return {"status": "not_found"}
    if req.decision not in ("approve", "decline"):
        return {"status": "invalid", "reason": "decision must be approve or decline"}
    outcome = approval.decide(
        req.decision,
        reason=req.reason[:500],
        context_files=req.contextFiles or None,
    )
    logger.info(
        "Approval decision | approvalId=%s decision=%s outcome=%s",
        req.approvalId, req.decision, outcome.get("status"),
    )
    return outcome


class ChatStopRequest(BaseModel):
    requestId: str


class ChatSteerRequest(BaseModel):
    requestId: str
    message: str


# Mid-loop steering (2026-10-02): user speech injected at the next tool-turn
# boundary of an IN-FLIGHT request. The channel is the same request id the
# progress poll uses, symmetrically (GET /ai/chat/progress -> pollChatProgress,
# POST /ai/chat/steer -> the steer). Queued, not applied inline: the loop is
# already turn-by-turn, so the boundary is free and no generation is ever
# cancelled mid-provider-call.
_chat_steers: dict[str, list[str]] = {}
STEER_MAX_CHARS = 2000


def _drain_steers(request_id: str | None) -> list[str]:
    """Take every steer queued for this request (in arrival order)."""
    if not request_id:
        return []
    return _chat_steers.pop(request_id, []) or []


class ChatStoppedError(Exception):
    """Raised when the user requests to stop the current AI chat request."""


# Registry of in-flight chat request stop events, keyed by client requestId.
_chat_stop_events: dict[str, asyncio.Event] = {}

# ── Mid-loop progress registry (Phase 6.5) ──
# Mirrors _chat_stop_events: registered by chat_proxy when a requestId is
# present, popped in its finally. Entries are written at the tool-loop emit
# point — after tool calls are EXTRACTED (canonical loop state), BEFORE
# execution — so GET /ai/chat/progress never observes in-flight-only
# guesses. Invariants carried from Hermes (response-loss class #65919):
# progress narration NEVER counts as the final answer — the registry is
# display state, fully disjoint from final_content.
_chat_progress: dict[str, dict] = {}

# Trailing-sentence tail of the ack guard's injected correction. Kept
# separate from the tool-availability prefix so tests can assert the guard
# picked the arm matching the CURRENT tool surface (locked vs unlocked).
_ACK_GUARD_TAIL = (
    " Do not describe the change in prose — an edit written in chat text "
    "is inert. Keep going with the tools."
)

# Continue-intent promise shapes: the model announces it WILL do the work
# and ends the turn with no tool call (the 2026-09 qwen-class ack loops).
# Sentence-level match only: the tail check requires the promise to sit at
# the END of the reply, so "I will read the file now. Here is what it
# means: ..." (an answered question) never matches.
_CONTINUE_INTENT_RE = re.compile(
    r"\b(?:i(?:'ll| will)|let me|i'd better|i can now|i need to (?:now )?make|"
    r"now i(?:'ll| will)|next i(?:'ll| will)|i am going to|i'm going to)\b",
    re.IGNORECASE,
)

# Clarifying-question shapes on the TAIL: the model asked the user
# something (interrogative phrase, or the sentence ends on '?'). These
# are an interaction, not a stall — checked BEFORE the promise match so
# 'I'll update max_accel — which value do you want?' stays unanswered
# (final-pass review 2026-09-29).
# Round-2 review 2026-09-29: bare 'which'/'what' triggers over-exempted —
# relative clauses ("I'll apply the change which corrects the offset
# now.") are promises, not asks. Interrogatives must be tied to the
# USER (do you / should I / you want...) or a final '?'.
_CLARIFYING_TAIL_RE = re.compile(
    r"(?:\?|do you (?:want|prefer|mean|need)|should i|let me know|"
    r"i(?:'ll| will) need to know|i need (?:you to|which)|need your input|"
    r"\b(?:which|what)(?:\s+\S+)?\s+(?:do|does|would|should|can|will)\s+(?:i|you)\b)",
    re.IGNORECASE,
)


def _ends_with_continue_intent(content: str) -> bool:
    """True when the reply ENDS on a promise to act rather than an answer.

    The ack guard fires only on a promise-shaped TAIL: strip tool-call
    markup, take the last non-empty paragraph/sentence, and match
    _CONTINUE_INTENT_RE against it. A full answer that merely mentions a
    future action early ("I will read the file now. Here is what it
    means: ...") has a non-matching tail and is left alone — answering is
    never gaslit (Q20 r3/B lesson).

    Final-pass review 2026-09-29: a tail that ASKS the user something is
    also never continue-intent. 'Let me know which fan you mean' and
    \"I'll need to know which extruder\" matched the promise regex, so the
    guard answered an honest clarifying question with 'Execute the edit
    now — do not describe it', forcing a guess between real candidates.
    """
    text = ai_tool_parsing._strip_tool_markup(content)
    if not text:
        return False
    # The promise must START the closing sentence — a whole-line match
    # window would false-positive on full answers that merely mention a
    # future action early ("I will check the docs. <the actual answer>").
    tail = text.splitlines()[-1].strip()
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", tail) if s.strip()]
    tail = sentences[-1] if sentences else tail
    if _CLARIFYING_TAIL_RE.search(tail):
        return False
    return bool(_CONTINUE_INTENT_RE.match(tail))


@router.post("/ai/chat/stop")
async def chat_stop(req: ChatStopRequest):
    """Signal an in-flight /ai/chat request to stop processing."""
    event = _chat_stop_events.get(req.requestId)
    logger.info(
        "Stop lookup | requestId=%s found=%s registry_size=%d",
        req.requestId, event is not None, len(_chat_stop_events),
    )
    if event is None:
        return {"stopped": False}
    event.set()
    return {"stopped": True}


@router.post("/ai/chat/steer")
async def chat_steer(req: ChatSteerRequest):
    """Queue a mid-request steer: a real user message for the next turn.

    Not a tool result and not a system nudge — this codebase has a
    documented pathology where machine text sent in the user role gets
    addressed back as if the user had said it, and a steer is the one
    thing here that genuinely IS user speech.

    ``{accepted: false}`` when the request is not in flight (already
    finished, stopped, or unknown): the caller's UI should treat the
    message as a fresh turn instead.
    """
    text = (req.message or "").strip()
    if not req.requestId or not text:
        return {"accepted": False, "reason": "empty steer"}
    if req.requestId not in _chat_stop_events:
        return {"accepted": False, "reason": "no in-flight request"}
    queue = _chat_steers.setdefault(req.requestId, [])
    queue.append(text[:STEER_MAX_CHARS])
    logger.info(
        "Steer queued | requestId=%s chars=%d queue=%d",
        req.requestId, len(text), len(queue),
    )
    return {"accepted": True, "queued": len(queue)}


@router.get("/ai/chat/progress")
async def chat_progress_poll(requestId: str = ""):
    """Poll mid-loop progress for an in-flight /ai/chat request (Phase 6.5.3).

    Shape mirrors the /ai/chat/approval poll rail: no requestId or no
    in-flight entry -> {pending: false}. While the loop runs, returns the
    latest extracted-but-not-yet-executed tool batch plus the turn's
    narration, so the UI can show a subordinate progress strip during long
    tool chains. Display-only: nothing here ever feeds the final answer.

    Also carries the request's staged edits (post-hoc review, 2026-10-02):
    the change set is applied to the working overlay as it accumulates, so
    the transcript rows and the editor are a live view of the same set —
    not a summary reconstructed after the fact.
    """
    if not requestId:
        return {"pending": False}
    entry = _chat_progress.get(requestId)
    if entry is None:
        return {"pending": False}
    payload = {
        "pending": True,
        "turn": entry["turn"],
        "toolNames": list(entry["toolNames"]),
        "narration": entry["narration"],
        "elapsedMs": int((time.monotonic() - entry["startedAt"]) * 1000),
    }
    staged = entry.get("stagedEdits")
    if staged:
        payload["stagedEdits"] = staged
        payload["changeSet"] = entry.get("changeSet")
    return payload


# ── Change-set registry (post-hoc edit review, 2026-10-02) ──
# A request's change set outlives the request: the user reviews it after
# the reply lands, and every keep/undo is a REPLAY of the kept ops onto
# the pre-request baseline (never a text revert), which needs the ops and
# the baseline the session holds. Bounded LRU — a session is a handful of
# file texts plus the op records, and only the most recent conversations
# can still be on screen. Registered only when the request actually
# staged something, so a pure Q&A turn keeps nothing alive.
#
# The bound is generous because the change set is a RUNNING TOTAL: a
# decision can span edits staged across many messages, so every request
# still carrying unreviewed edits has to stay resolvable.
# Declared tool substrate (DC-11/DC-13): production registers each request's
# session here and reads the local session object directly for changeSet /
# stagedEdits; after the /ai/chat/changes resolve routes were retired,
# get_edit_session is the only reader and it is test-pinned today.
_edit_sessions: "OrderedDict[str, EditSession]" = OrderedDict()
_EDIT_SESSIONS_MAX = 32


def register_edit_session(request_id: str | None, session) -> None:
    """Make a request's session (and so its change set) reachable by id.

    Called when the request STARTS, not when it ends: the user reviews and
    undoes while the model is still working — a group of staged edits can be
    thrown away long before the reply lands — so a session that only became
    resolvable at the end made every mid-loop decision answer 'not_found'
    (live UI find, 2026-10-02). The session object is shared by reference,
    so the registry always sees the live, growing change set.
    """
    if not request_id or session is None:
        return
    _edit_sessions[request_id] = session
    _edit_sessions.move_to_end(request_id)
    while len(_edit_sessions) > _EDIT_SESSIONS_MAX:
        _edit_sessions.popitem(last=False)


def get_edit_session(request_id: str | None):
    """Resolve a registered request's session by id.

    Declared tool substrate (DC-11/DC-13): no production caller after the
    /ai/chat/changes routes retired — tests and future MCP/chat tooling
    are the readers of the registry.
    """
    if not request_id:
        return None
    session = _edit_sessions.get(request_id)
    if session is not None:
        _edit_sessions.move_to_end(request_id)
    return session


def _publish_staged_edits(request_id: str | None, session) -> None:
    """Publish the accumulating change set to the progress poller.

    Called after every staging write (canonical loop state: the op is
    already in the working state, so this is a read of the session, never
    a prediction). ``stagedEdits`` mirrors the final response's
    ``pendingEdits`` shape — per-file NET text — so the client applies
    snapshots idempotently as they arrive instead of replaying deltas.
    """
    if not request_id or session is None:
        return
    entry = _chat_progress.get(request_id)
    if entry is None:
        return
    entry["stagedEdits"] = session.pending_edits_payload()
    entry["changeSet"] = session.change_set_payload()


def _is_local_provider(provider: str, api_url: str = "") -> bool:
    """Check if the provider is a local server (OpenAI Compatible).

    OpenAI-compatible endpoints on plain http are local servers (LM Studio,
    Ollama, llama.cpp on the LAN): auth optional, text-based ```tool
    protocol. https endpoints are cloud OpenAI-compatible APIs (DeepSeek,
    OpenRouter, Groq, ...): they get the cloud treatment — required API key
    and native function calling.
    """
    if provider != "openai-compatible":
        return False
    return not api_url.strip().lower().startswith("https://")


CONTEXT_REFERENCE_FINDING_CAP = 20


def _reference_basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _reference_label(ref: dict) -> str:
    """One-line heading for a reference — mirrors the panel's chip label."""
    name = _reference_basename(str(ref.get("file") or ""))
    kind = str(ref.get("kind") or "")
    if kind == "lines":
        start = ref.get("startLine")
        end = ref.get("endLine")
        if start == end:
            return f"{name}:{start}"
        return f"{name}:{start}-{end}"
    if kind == "section":
        return f"{name}:[{ref.get('section') or ''}]"
    if kind == "param":
        return f"{name}:[{ref.get('section') or ''}] {ref.get('param') or ''}".rstrip()
    if kind == "finding":
        return f"{ref.get('severity') or 'info'} · line {ref.get('line') or '?'}"
    return name


def render_context_references(references: list | None) -> str | None:
    """Render user-attached context as ONE trailing system message.

    Returns None when nothing usable is attached, so an ordinary turn's prompt
    is byte-identical to what it was before this feature existed.

    Rendered HERE rather than on the client on purpose: the block is prompt
    content, and this is where every other prompt element is built. Keeping a
    second formatter in TypeScript would mean two sources of truth for one
    format, drifting the moment either side is reworded. The client sends
    structured references — findings included, already filtered through the
    user's severity-visibility settings, which is frontend state the server
    cannot see.
    """
    if not references:
        return None

    parts = [
        "CONTEXT THE USER ATTACHED TO THIS MESSAGE",
        "These are the exact regions of the user's project they pointed at. "
        "Treat them as the subject of the question — do not ask which part of "
        "the config they mean.",
    ]

    rendered = 0
    for ref in references:
        if not isinstance(ref, dict):
            continue
        rendered += 1
        body = [f"[{rendered}] {_reference_label(ref)}"]

        text = ref.get("text")
        if isinstance(text, str) and text.strip():
            start = ref.get("startLine")
            if not isinstance(start, int) or start < 1:
                start = 1
            body.append("\n".join(
                f"{start + offset}| {line}"
                for offset, line in enumerate(text.splitlines())
            ))

        findings = ref.get("findings")
        if isinstance(findings, list) and findings:
            body.append(f"findings in [{rendered}]:")
            for finding in findings[:CONTEXT_REFERENCE_FINDING_CAP]:
                if not isinstance(finding, dict):
                    continue
                body.append(
                    f"  - {finding.get('severity') or 'info'} · "
                    f"line {finding.get('line_number')}: {finding.get('message') or ''}"
                )

        parts.append("\n".join(body))

    if rendered == 0:
        return None
    return "\n\n".join(parts)


@router.post("/ai/models")
async def list_models(req: ModelsRequest):
    """Proxy the provider's model-list endpoint (server-side).

    The browser can't reliably call cloud /v1/models endpoints directly
    (CORS) and must not put the API key in a query string. This route
    derives the model URL from the chat URL and fetches it with the same
    auth the chat proxy uses, returning just the model ids.
    """
    return await ai_provider_payload.list_models(req)


@router.post("/ai/reasoning-levels")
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
    return await ai_provider_payload.reasoning_levels(req)


@router.post("/ai/context-window")
async def context_window(req: ContextWindowRequest):
    """W7: the REAL context window for one model, server-side.

    The browser can't reach the provider (CORS + key), and the router's
    n_ctx — not the model card — is the budget that truncates. Best-effort:
    unknown model, unreachable provider, or an entry without any window
    field all answer ``contextWindow: null`` and the client stays silent.
    """
    return await ai_provider_payload.context_window(req)


@router.post("/ai/chat")
async def chat_proxy(req: ChatRequest, request: Request):
    """Proxy chat messages to the user's configured API provider."""
    return await ai_chat_proxy.chat_proxy(req, request)


@router.get("/ai/state")
async def get_ai_state() -> dict:
    """Load the saved AI settings and in-progress conversation.

    The stored provider key is never served — see API_KEY_STORED_SENTINEL.
    """
    return await ai_state_history.get_ai_state()


@router.post("/ai/state")
async def save_ai_state(payload: dict) -> dict:
    """Persist AI settings and the in-progress conversation to disk."""
    return await ai_state_history.save_ai_state(payload)


@router.get("/ai/history")
async def get_ai_history(full: bool = False) -> dict:
    """Load the saved chat history (list of conversations).

    DEFAULT = SLIM: metadata only (id/title/timestamp + message counts).
    The archive's message bodies are mostly tool traces and edit-diff text
    (multi-MB on a well-used printer) and a page load only renders the
    History list — shipping bodies there made every refresh download the
    whole archive. Use ?full=1 for the complete payload (one-time
    localStorage migration) or GET /history/{id} to lazily open ONE
    conversation.

    Conversation entries snapshot settings, so full payloads mask the
    provider key here too — history is otherwise a second cleartext
    channel. Slim entries carry no settings at all, so the default path
    cannot leak one even in principle.
    """
    return await ai_state_history.get_ai_history(full)


@router.get("/ai/history/{conversation_id}")
async def get_ai_history_conversation(conversation_id: str) -> dict:
    """One conversation's full body, fetched lazily when it is opened."""
    return await ai_state_history.get_ai_history_conversation(conversation_id)


@router.post("/ai/history/append")
async def append_ai_history_conversation(payload: dict) -> dict:
    """Prepend one conversation server-side.

    The meta-only client can no longer rewrite the whole archive (it does
    not hold the other bodies), so saves mutate the file here. The cap is
    enforced on this side too — the client cannot grow the file past it.
    """
    return await ai_state_history.append_ai_history_conversation(payload)


@router.post("/ai/history/delete")
async def delete_ai_history_conversation(payload: dict) -> dict:
    return await ai_state_history.delete_ai_history_conversation(payload)


@router.post("/ai/history/clear")
async def clear_ai_history() -> dict:
    return await ai_state_history.clear_ai_history()


@router.post("/ai/history")
async def save_ai_history(payload: dict) -> dict:
    """Persist the saved chat history to disk."""
    return await ai_state_history.save_ai_history(payload)


# ── Owner modules — bound at module bottom (import-cycle safe, call-time attrs) ──
from api import ai_prompts, ai_tool_parsing, ai_provider_payload, ai_chat_proxy, ai_state_history  # noqa: E402
