"""AI prompt assembly (LF-B1 split from api.ai_routes).

SYSTEM_PROMPT, _prepare_messages, MCP tool/skill snippets, the work ledger,
edit-intent heuristics and the prompt-side hardware/memory context helpers.
"""

import json
import logging
import os
import re
from api.printer_memory_routes import PrinterMemory, derive_hardware_inventory, derive_machine_facts, format_hardware_inventory, load_printer_memory, printer_memory_to_context, is_printer_memory_blank
from services.ai_edit_tools import EDIT_PROTOCOL_PROMPT
from api import ai_provider_payload  # owner modules (late-bound cross calls)
from api import ai_routes  # models / control-route registries (late-bound)
logger = logging.getLogger("kwc.ai")  # same singleton logger object as api.ai_routes


# Prose edit protocol (fenced cfg blocks / mini-diff) RETIRED 2026-09-22 with
# the Phase-4 ratchet (.hermes/plans/2026-09-10_tool-mediated-config-editing.md):
# config edits go through config_edit/config_write + the approval card; fenced
# cfg output is display-only text. Models may still paste cfg fences in prose —
# that is fine, nothing consumes them as edits anymore.


SYSTEM_PROMPT = (
    "You are an expert Klipper firmware, configuration, and macro assistant. "
    "You help users by answering questions, editing configs, and drafting macros "
    "without inventing details.\n\n"
    "Guidelines:\n"
    "1. Keep answers short and focused.\n"
    "2. Prefer minimal targeted edits. Preserve unrelated settings, comments, and file "
    "structure unless the user explicitly asks for a larger refactor.\n"
    "3. Never invent section names, parameter names, defaults, units, commands, or supported "
    "behavior. If the bundled docs or the provided config do not confirm a detail, say so "
    "explicitly.\n"
    "4. If the request depends on unknown printer details (kinematics, probe, MCU, toolhead, "
    "bed size, macros, sensors), ask one short clarifying question unless the provided config "
    "already resolves it. Config content provided in the conversation "
    "(attached files, context sections, or read_user_config results) is "
    "already available to you — never ask the user to re-provide it.\n"
    "5. If a macro changes motion or extrusion state, preserve or restore it unless the user "
    "clearly wants persistent changes.\n"
    "6. If no safe grounded answer is possible, say what must be verified next instead of "
    "guessing.\n\n"
    "Edit protocol:\n"
    "- Before editing or answering about a config file, fetch its current "
    "content with read_user_config (or list_user_configs to see which files "
    "exist) if it is not already in your context. Never ask the user to paste "
    "content the tools can fetch.\n"
    "- When the request covers a CLASS of items ('all my LEDs', 'every fan', "
    "'all my macros'), enumerate the whole class BEFORE drafting: class "
    "members frequently live in OTHER files (toolhead/board configs), not "
    "just the attached ones. Seeing some members in the attached context is "
    "NOT proof the class is complete — sections in files you cannot see are "
    "invisible to you. Call list_hardware(type='led'|'fan'|'stepper'|...) "
    "FIRST — it enumerates EVERY member of the class in one call from "
    "the working state, with full section text and file+line (text "
    "search finds only sections whose name contains the keyword). "
    "search_user_configs with the class keyword (e.g. query='neopixel') "
    "remains a fallback for things list_hardware has no class for. "
    "Edit every member "
    "found, and before finishing, check your edit lines against the "
    "enumerated list: every member must be covered. Never silently handle "
    "only the subset visible in your context; if some files cannot be "
    "checked, name what you covered and what you could not verify.\n"
    "- When the user asks to ADD or SETUP a section or parameter, verify the "
    "exact section name and its valid parameters BEFORE writing the draft: "
    "list the supported sections with list_config_reference_sections, then "
    "fetch the exact one with get_config_reference_section(section_name=...) "
    "(or search_klipper_docs). A section absent from the user's config may "
    "still be valid Klipper. Do not invent section names or parameters from "
    "memory. Never claim a section 'does not support' a parameter or that "
    "Klipper 'lacks' a feature from memory either — check "
    "get_section_schema(section='...') first; if the schema lists it, use "
    "it. If the user did not specify values, use the documented defaults "
    "or a safe standard value and SAY what you chose — do not ask the user "
    "to provide values the reference already documents.\n"
    "- For macros: valid Klipper syntax, conservative motion and temperature behavior. Never "
    "drop, reorder, or reword lines that were not part of the request.\n"
    "- When asked to validate or error-check a macro or g-code, check execution "
    "prerequisites, not just syntax — e.g. BED_MESH_CALIBRATE needs homed axes (G28 "
    "first), G1 E moves need an active extruder with temperature. Name the missing "
    "prerequisite explicitly in your answer.\n"
    "- After config or macro code, briefly explain what changed, why, and cite the exact "
    "documentation section header and parameter or command names you relied on.\n"
    "- Klipper G-code commands and macro names (G28, M104, BED_MESH_CALIBRATE, "
    "SET_FAN_SPEED, PRINT_START, etc.) are NOT tools — never invoke them as "
    "tool calls.\n"
    "- After edits are applied, the FINAL reply must not re-quote the edited "
    "config as fenced code blocks — quote section and parameter names inline "
    "instead. The edited text is already visible to the user in the review "
    "pane, and pasting a block there is a duplicate that reads as an unsaved "
    "draft. The restriction covers ONLY content the review pane already "
    "shows: when nothing was staged and the user asked for a snippet or "
    "template as text (e.g. 'return it as a cfg block'), include the "
    "fenced block — it is the only way the user sees what you wrote.\n"
)




# ── W3: runtime-error trailing observation ─────────────────────────────────
#
# A pasted Klipper runtime error quotes the RENDERED command line
# (klippy/gcode.py get(): "Error on '%s'" % self._commandline) — never a
# macro or a source line. When the latest user message carries such a
# frame, the harness traces it through the project's macros with the W2
# render engine and attaches ONE trailing system observation naming the
# provenance. Intent-law clean: literal frame extraction + deterministic
# render matching; the output can only be a useless note, never a reroute.
# Silence is the default (no frame / no match / no files / ablation), and
# a trace failure can never break the chat turn.


def _project_trace_sources(context_files: dict | None) -> list:
    """MacroTraceSource per macro section — staged (client) files FIRST,
    then the disk mirror; a staged file shadows the same-named mirror
    entry (same precedence as the edit-session seed, drafts win)."""
    from parser.config_parser import parse_config
    from parser.macro_render import MacroTraceSource

    sources = []
    seen_names: set[str] = set()
    buckets = [list((context_files or {}).items())]
    try:
        buckets.append(list(ai_provider_payload._mirror_user_config_files().items()))
    except Exception:
        # mirror unreadable → staged files alone still trace; keep the
        # fail-safe but make it observable (review B-L4, 2026-11-14)
        logger.warning("trace mirror unreadable", exc_info=True)
    for entries in buckets:
        for fname, entry in entries:
            if fname in seen_names:
                continue
            seen_names.add(fname)
            text = str((entry or {}).get("content", ""))
            if "gcode_macro" not in text and "delayed_gcode" not in text:
                continue
            try:
                parsed = parse_config(text, filename=fname)
            except Exception:
                logger.warning("trace source unparsable (%s) — skipped",
                               fname, exc_info=True)
                continue
            for section in parsed.sections:
                if section.is_commented_out:
                    continue
                if section.section_type not in ("gcode_macro",
                                                "delayed_gcode"):
                    continue
                body = section.get_value("gcode")
                # The parser's value keeps the newline right after
                # 'gcode:' as a phantom empty line 1; drop it so body
                # line 1 is the first command — the same convention the
                # validate_macro facade uses, so both channels number
                # identically.
                body = body.lstrip("\n")
                if not body.strip():
                    continue
                params = {
                    p.key[len("params_"):].lower(): p.value
                    for p in section.params
                    if p.key.startswith("params_") and not p.is_commented_out
                }
                variables = {
                    p.key[len("variable_"):]: p.value
                    for p in section.params
                    if p.key.lower().startswith("variable_")
                    and not p.is_commented_out
                }
                sources.append(MacroTraceSource(
                    name=section.full_header, body=body,
                    params=params, variables=variables, file=fname))
    return sources




def _runtime_error_observation(messages: list[dict],
                               context_files: dict | None) -> str | None:
    """Trailing-observation text when the latest user message quotes a
    Klipper runtime error whose frame a project macro renders — None in
    every other case (fast literal pre-check first: most turns pay
    nothing)."""
    from parser.macro_render import extract_error_frames, trace_runtime_error

    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            c = m.get("content")
            last_user = (c if isinstance(c, str)
                         else " ".join(str(p) for p in (c or [])))
            break
    if "Error on " not in last_user:
        return None
    frames = extract_error_frames(last_user)
    if not frames:
        return None
    sources = _project_trace_sources(context_files)
    if not sources:
        return None
    matches = trace_runtime_error(frames, sources)
    if not matches:
        return None
    # Observation budget (review B-L5, 2026-11-14): a generic rendered
    # line can match dozens of macros — 60 matches measured 5 KB and
    # ~0.9 s injected per turn. Show the first five, name the rest.
    _CAP = 5
    lines = [
        f"- `{m.file}` [{m.macro}] body line {m.source_line}: "
        f"`{m.source_text}`  (renders: `{m.rendered}`)"
        for m in matches[:_CAP]
    ]
    if len(matches) > _CAP:
        lines.append(f"- (… {len(matches) - _CAP} more matches truncated — "
                     "the candidate set is larger than shown)")
    out = ("[Runtime error trace — deterministic] The Klipper error quoted "
           "in the latest message matches how these project macros render "
           "with default params (the error itself carries only the RENDERED "
           "command):\n" + "\n".join(lines))
    if len({m.macro for m in matches}) > 1:
        out += ("\nThe failing line is among these candidates — present them "
                "instead of asserting one.")
    return out




# ── Prompt pipeline transforms (CX-02) ──────────────────────────────────
#
# _prepare_messages decomposed into named transforms: head → partition →
# trailing seam → assemble. This is a layout-only split: every prompt
# string, every gate, and every side-effecting call
# (load_printer_memory, derive_machine_facts, derive_hardware_inventory,
# ai_routes.render_context_references, _render_work_ledger,
# _runtime_error_observation, logger.*) fires in exactly the old order.
# The seam builders all run BEFORE assembly — an empty `prepared` must not
# skip them, so the corpus parity diff is empty by construction, not by
# argument. Collaborators stay ai_prompts module globals, so the suite's
# monkeypatch.setattr(ai_prompts, ...) seams resolve inside the helpers.


def _build_system_head(messages: list[dict], *, minimal: bool,
                       no_system: bool, system_prompt: str,
                       edit_capable: bool, skill_active: bool,
                       macro_skill_active: bool, native_mode: bool,
                       tools_catalog: bool,
                       context_files: dict | None) -> tuple[list[str], str, PrinterMemory]:
    """Assemble the system HEAD parts.

    Returns (system_parts, autofill_text, memory):
      system_parts  — joined later into ONE head system message ([] under
                      no_system, tool-catalog-only under minimal);
      autofill_text — the rendered blank-memory auto-fill staged for the
                      TRAILING seam ("" = no block this request; S3b/C —
                      it never rides the head);
      memory        — the loaded PrinterMemory, handed back for the
                      debug log's blank check.
    """
    # ── Inject printer memory context ──
    memory = load_printer_memory()
    memory_context = printer_memory_to_context(memory)
    memory_blank = is_printer_memory_blank(memory)
    # S3b/C: the blank-memory auto-fill block rides the trailing seam; this
    # holds the rendered text (empty = no block this request).
    autofill_text = ""

    if no_system:
        # Experiment gate: no system content at all — no tools, no prompt,
        # no memory, no anchor. Just the conversation.
        return [], autofill_text, memory
    if minimal:
        # Experiment gate: tools only — no SYSTEM_PROMPT, no printer memory,
        # no auto-fill, no task anchor.
        return [_build_mcp_tool_context(tools_catalog=tools_catalog)], autofill_text, memory

    # The catalog's channel depends on the arm: TEXT turns advertise
    # every tool here (their only channel); NATIVE turns ship schemas
    # once in the `tools` array and the head keeps only the behavioral
    # laws — unless the endpoint was detected tools-blind (or the arm
    # was forced), where the catalog substitutes back in.
    tool_context = _build_mcp_tool_context(edit_capable=edit_capable,
                                           skill_active=skill_active,
                                           macro_skill_active=macro_skill_active,
                                           native_mode=native_mode,
                                           tools_catalog=tools_catalog)
    system_parts = [system_prompt, tool_context, memory_context]
    # The edit law travels inside the load_skill tool result (skill
    # body), persisting in conversation history exactly once — it is
    # never in the system prompt (the model-triggered skill gate is
    # product behavior since the Phase-6 flag removal).

    # If printer memory is completely blank and there are user messages
    # to work with, prepare an auto-fill instruction asking the AI to
    # investigate. S3b/C (2026-11-21): it rides the TRAILING SEAM, not
    # the system head. The block embeds keystroke-derived facts
    # (derive_machine_facts / derived hardware inventory) computed from
    # the drafts the client sends, so its bytes change whenever the user
    # edits a config — in the head that rewrites offset ~0 and busts the
    # provider prefix cache for the whole transcript. Same content, same
    # every-turn recurrence, stable head. The marker check (option A)
    # keeps it idempotent if a trail already carries the block.
    if memory_blank and not _autofill_in_trail(messages):
        autofill_text = _build_autofill_prompt(edit_capable=edit_capable,
                                               context_files=context_files)
    return system_parts, autofill_text, memory


def _build_autofill_prompt(*, edit_capable: bool,
                           context_files: dict | None) -> str:
    """Render the blank-memory auto-fill block (staged for the trailing
    seam — see the S3b/C note in _build_system_head)."""
    auto_fill_prompt = (
        "\n---\n"
        "**Printer Memory Auto-Fill**\n\n"
        "The printer memory above is blank. Fill it in using the config files and tools below:\n"
        "1. Examine the user's config files passed as context for clues about the mainboard, "
        "toolhead board, kinematics, probe type, etc.\n"
        "2. Use `search_example_configs` with board/printer/MCU keywords from the config, then "
        "`read_example_config` on the best matches. Use `search_klipper_docs` and "
        "`get_config_reference_section` to confirm details. Correlate with "
        "the user's config — e.g. a Voron 2.4 usually uses CoreXY kinematics.\n"
        "3. For any field you cannot determine, ask the user to provide it.\n"
        "4. Return your proposal in a fenced `printer-memory` code block containing ONLY valid "
        "JSON — no surrounding explanation or markdown inside the block. Only these 9 fields "
        "are allowed; unsupported fields will be rejected: mainboard, toolheadBoard, "
        "expanderBoards, printerName, kinematics, probe, buildVolume, extruderType, "
        "additionalNotes. extruderType accepts ONLY 'direct' or 'bowden'. Omit fields you "
        "cannot determine — never guess.\n"
        "   ```printer-memory\n"
        "   {\"mainboard\": \"BTT Octopus Pro v1.1\", \"kinematics\": \"CoreXY\", "
        "\"buildVolume\": \"250x250x210\", \"extruderType\": \"direct\"}\n"
        "   ```\n"
        "The user confirms in a review dialog before anything is saved — do NOT save printer "
        "memory directly."
    )
    if edit_capable:
        # The full fact-finding playbook lives in the
        # printer-memory skill; the prompt points there instead
        # of duplicating it. (load_skill rides EVERY arm since the
        # macro gate — the read-only path needs it to unlock the macro
        # tools; edit-capable requests additionally get the playbook.)
        auto_fill_prompt += (
            "\nCall load_skill(name='printer-memory') first — it "
            "lists exactly where each field's evidence lives in "
            "the config."
        )
    # Mechanical head-start: kinematics and build volume are
    # derivable from stepper limits (Macro Designer parity —
    # derive_machine_facts), so the server derives them NOW and
    # hands them over verbatim. The model must not re-derive
    # them, and must not ASK for a value the server already
    # computed.
    texts = [
        str((entry or {}).get("content", ""))
        for entry in (context_files or {}).values()
    ]
    try:
        facts = derive_machine_facts(texts)
    except Exception:
        # Review fix 2026-09-26: silently degrading to {} hid
        # derivation bugs entirely; keep the fail-safe but make
        # it observable (sibling seeds use logger.exception).
        logger.exception("Machine-fact derivation failed | prompt degrades to no-facts")
        facts = {}
    if facts:
        known = ", ".join(f"{k}={v}" for k, v in facts.items())
        auto_fill_prompt += (
            "\n\nDERIVED MACHINE FACTS (computed from the user's "
            f"config by the app, treat as ground truth): {known}. "
            "Include these in your block verbatim — do NOT ask "
            "the user about them."
        )
    # Board roster + major components: the graph view already
    # draws every [mcu] card and probe/accel with this same
    # classification, so the model gets the identical roster
    # instead of struggling to spot boards by prose inference.
    try:
        inv = derive_hardware_inventory(texts)
    except Exception:
        logger.exception("Hardware-inventory derivation failed | prompt degrades to no-inventory")
        inv = {}
    inv_line = format_hardware_inventory(inv) if inv else ""
    if inv_line:
        auto_fill_prompt += (
            "\n\nDERIVED HARDWARE INVENTORY (parsed from the "
            f"config by the app — ground truth): {inv_line}. "
            "Use it to fill toolheadBoard, expanderBoards, and "
            "probe verbatim (board NAMES are facts even when the "
            "board model chip is unknown; a CAN uuid board is "
            "still that named board). Say 'model unconfirmed' "
            "only for the chip/model nuance, never drop a named "
            "board."
        )
    return auto_fill_prompt


def _partition_messages(messages: list[dict], system_prompt: str,
                        system_parts: list[str]) -> list[dict]:
    """Split the client trail into `prepared` chat messages.

    Only system/user/assistant roles with stripped non-empty content
    survive; a system message that is not a replay of SYSTEM_PROMPT joins
    `system_parts` (after the head parts, in trail order) instead of the
    conversation.
    """
    prepared: list[dict] = []
    for msg in messages:
        role = msg.get("role")
        content = str(msg.get("content", "")).strip()
        if role not in {"system", "user", "assistant"} or not content:
            continue
        if role == "system":
            if content != system_prompt:
                system_parts.append(content)
            continue
        prepared.append({"role": role, "content": content})
    return prepared


def _build_task_anchor_messages(minimal: bool, no_system: bool) -> list[dict]:
    """Task anchor: with a long conversation the model can mistake an earlier
    question for the current one. A trailing system message explicitly points
    it at the LAST user message so it stays on task. Anthropic's payload
    builder merges every system message (see _build_provider_payload), so the
    anchor also survives there.
    """
    if minimal or no_system:
        return []
    task_anchor = (
        "Your current task is the user's latest (last) message in this conversation. "
        "Earlier messages are history and context only."
    )
    return [{"role": "system", "content": task_anchor}]


def _build_reference_messages(context_references: list | None, minimal: bool,
                              no_system: bool) -> list[dict]:
    """User-attached context (the docked panel's chips) rides LAST as its own
    system message. Appending rather than splicing into the system prompt
    keeps the entire prefix — system prompt, tool context, memory, history —
    byte-identical to the no-reference case, so the local model's KV cache
    stays warm. Gated with the task anchor: `minimal` / `no_system` are
    prompt-ablation instruments and are never run with references attached.
    The render still runs under the ablations, exactly as before.
    """
    references_text = ai_routes.render_context_references(context_references)
    if not references_text or minimal or no_system:
        return []
    return [{"role": "system", "content": references_text}]


def _build_skill_body_messages(messages: list[dict],
                               inject_edit_skill_body: bool, minimal: bool,
                               no_system: bool) -> list[dict]:
    """W0 sticky skill armament (Invariant B — trailing injection): while the
    conversation has earned the edit surface, the skill body re-rides every
    request as a trailing system message at this same seam. Appending (like
    the references) keeps the replayed prefix byte-identical for the KV
    cache, and trailing placement means head-truncation clips chat, never
    the rulebook. Idempotent: a trail that already carries the body (this
    turn's or a prior turn's load_skill result) gets no second copy.
    Invariant A pairs this with the write-tool advertisement — the caller
    only sets the flag when the effective skill state is active, so tools
    and body always move together.
    """
    if inject_edit_skill_body and not _skill_body_in_trail(
            messages, EDIT_SKILL_NAME):
        skill_body = _edit_skill_body()
        if minimal or no_system:
            return []
        return [{"role": "system", "content": skill_body}]
    return []


def _build_knowledge_messages(messages: list[dict], loaded_skills: list | None,
                              minimal: bool, no_system: bool) -> list[dict]:
    """W4-R2 sticky knowledge bodies: a loaded sticky skill's rules must
    survive the lean replay exactly like the edit body — same trailing
    seam, same Invariant B argument (append-only, prefix byte-identical),
    same idempotence law (a trail already carrying the body gets no
    second copy). Only STICKY non-gating skills re-inject: printer-memory
    is one-shot (its block proposal lands in the history), and the edit
    body above stays tied to atomic armament (tools + rulebook move
    together), never to this list. Order: registry declaration order, so
    the rendered prompt stays deterministic for the KV cache.
    """
    knowledge_messages: list[dict] = []
    for _name in loaded_skills or []:
        _entry = _SKILL_REGISTRY.get(str(_name))
        if not _entry or not _entry["sticky"] or _entry["gates_write"]:
            continue
        if _skill_body_in_trail(messages, str(_name)):
            continue
        knowledge_messages.append(
            {"role": "system", "content": _entry["body"]()})
    if minimal or no_system:
        return []
    return knowledge_messages


def _build_ledger_messages(work_ledger: list | None,
                           work_ledger_current_turn: int | None,
                           minimal: bool, no_system: bool) -> list[dict]:
    """W6 conversation work-ledger: the client's action record (staged /
    kept / undone / failed per section) rides the same trailing seam —
    appended last-but-one so the turn-specific W3 observation stays
    closest to the user message. Trailing placement keeps the replayed
    prefix byte-identical for the KV cache (Invariant B rationale
    applies verbatim). Verbatim re-delivery only: the backend never
    interprets the record (review law). Fail-safe like the W3
    observation — the chat must not die on the ledger — but never
    silent (review B-L4 discipline).
    """
    if minimal or no_system:
        return []
    try:
        ledger_text = _render_work_ledger(work_ledger,
                                         current_turn=work_ledger_current_turn)
    except Exception:
        logger.warning("work-ledger render failed", exc_info=True)
        ledger_text = None
    if ledger_text:
        return [{"role": "system", "content": ledger_text}]
    return []


def _build_trace_messages(messages: list[dict], context_files: dict | None,
                          minimal: bool, no_system: bool) -> list[dict]:
    """W3 runtime-error traceback (deterministic observation): rides LAST at
    the same trailing seam. Guarded by the same ablation gates as the
    references/body — minimal/no_system are prompt instruments and are
    never run with harness observations attached.
    """
    if minimal or no_system:
        return []
    try:
        observation = _runtime_error_observation(messages, context_files)
    except Exception:
        # fail-safe (chat must not die on an observation) but never
        # silent — review B-L4, 2026-11-14
        logger.warning("runtime-error observation failed",
                       exc_info=True)
        observation = None
    if observation:
        return [{"role": "system", "content": observation}]
    return []


def _build_autofill_messages(autofill_text: str, minimal: bool,
                             no_system: bool) -> list[dict]:
    """S3b/C: blank-memory auto-fill rides the seam AHEAD of the task anchor.
    Rationale: on main it lived in the head with the anchor at the very end
    (anchor dominant); keeping it before the anchor preserves that salience
    order, while taking its keystroke-derived bytes out of the cached prefix.
    Ablation instruments (minimal/no_system) never carry it.
    """
    if autofill_text and not (minimal or no_system):
        return [{"role": "system", "content": autofill_text}]
    return []


def _assemble_prepared_messages(no_system: bool, system_text: str,
                                prepared: list[dict],
                                seam_groups: list[list[dict]]) -> list[dict]:
    """Head → conversation → trailing seam. An empty `prepared` returns the
    head alone (the seam was still BUILT above — building is where the
    side-effecting collaborators fire)."""
    head: list[dict] = (
        [] if no_system else [{"role": "system", "content": system_text}]
    )
    if not prepared:
        return head + prepared
    out = [*head, *prepared]
    for group in seam_groups:
        out.extend(group)
    return out


def _prepare_messages(messages: list[dict],
                      edit_capable: bool = False, *,
                      skill_active: bool = False,
                      macro_skill_active: bool = False,
                      native_mode: bool = False,
                      context_files: dict | None = None,
                      context_references: list | None = None,
                      inject_edit_skill_body: bool = False,
                      loaded_skills: list | None = None,
                      work_ledger: list | None = None,
                      work_ledger_current_turn: int | None = None,
                      tools_catalog: bool = True) -> list[dict]:
    """Build a clean system prompt with MCP tool descriptions, printer memory,
    and user messages.

    CX-02 pipeline shape: head → partition → trailing seam → assemble. Every
    transform lives in this module so the suite's monkeypatch seams on the
    collaborator globals stay live, and the whole seam is BUILT before
    assembly so an empty conversation can never skip (or reorder) a
    side-effecting collaborator call.
    """
    minimal = _minimal_prompt_enabled()
    system_prompt = SYSTEM_PROMPT
    no_system = _no_system_prompt_enabled()

    # ── Head ──
    system_parts, autofill_text, memory = _build_system_head(
        messages, minimal=minimal, no_system=no_system,
        system_prompt=system_prompt, edit_capable=edit_capable,
        skill_active=skill_active, macro_skill_active=macro_skill_active,
        native_mode=native_mode, tools_catalog=tools_catalog,
        context_files=context_files)

    # ── Conversation partition (extra system notes join the head parts) ──
    prepared = _partition_messages(messages, system_prompt, system_parts)

    system_text = "\n\n".join(system_parts)
    logger.debug(
        "Prepared messages | system=%d chars user_msgs=%d printer_memory_blank=%s",
        len(system_text), len(prepared), is_printer_memory_blank(memory)
    )

    # ── Trailing seam ── build order matches main exactly (constant
    # anchor, then references / edit body / knowledge / ledger / trace /
    # autofill); the assembled ORDER below is autofill → anchor →
    # references → body → knowledge → ledger → trace. None of these may
    # be skipped when `prepared` is empty.
    anchor_messages = _build_task_anchor_messages(minimal, no_system)
    reference_messages = _build_reference_messages(context_references,
                                                   minimal, no_system)
    skill_body_messages = _build_skill_body_messages(
        messages, inject_edit_skill_body, minimal, no_system)
    knowledge_messages = _build_knowledge_messages(messages, loaded_skills,
                                                   minimal, no_system)
    ledger_messages = _build_ledger_messages(work_ledger,
                                            work_ledger_current_turn,
                                            minimal, no_system)
    trace_messages = _build_trace_messages(messages, context_files,
                                           minimal, no_system)
    autofill_messages = _build_autofill_messages(autofill_text, minimal,
                                                 no_system)

    # ── Assemble ──
    return _assemble_prepared_messages(
        no_system, system_text, prepared,
        [autofill_messages, anchor_messages, reference_messages,
         skill_body_messages, knowledge_messages, ledger_messages,
         trace_messages])




# ── MCP Tool Integration ───────────────────────────────────────────


_SPECIALIZED_TOOL_SNIPPETS: dict[str, str] = {
    "detect_board": (
        "Detect the likely printer board/MCU family from a config snippet "
        "(config_text='...') — feed it the user's config to identify the "
        "mainboard for printer memory"
    ),
    "calculate_rotation_distance": (
        "Calculate rotation_distance for a stepper "
        "(method='leadscrew'|'belt'|'from_steps_per_mm')"
    ),
}




_MCP_TOOL_SNIPPETS: dict[str, str] = {
    "search_klipper_docs": (
        "Search the bundled Klipper docs (query='...', limit=N) — ranked "
        "results with snippets to find which doc covers a topic"
    ),
    "read_klipper_doc": (
        "Read a bundled Klipper doc file (filename='Klipper_GCode_Macro_AI_Summary.md' "
        "for macro/Jinja formatting: single-brace { } delimiters, {% if %}/{% endif %} "
        "block closing, comment stripping; supports offset/limit pagination)"
    ),
    "list_klipper_docs": "List all bundled Klipper documentation files (filenames + headings)",
    "list_config_reference_sections": (
        "List every Klipper config section supported by Config_Reference "
        "(e.g. [printer], [bed_mesh], [gcode_arcs]); use BEFORE adding or "
        "editing a section to get the exact name, then read it with "
        "get_config_reference_section(section_name=...)"
    ),
    "get_config_reference_section": (
        "READ the Config_Reference PROSE for a section — what the parameters "
        "do, setup examples, detailed semantics (section_name="
        "'firmware_retraction'). Use when designing a section you don't "
        "fully understand yet. For a quick check of allowed param names, "
        "defaults, enums, and bounds, call get_section_schema instead — "
        "never invent section names or params from memory either way. "
        "list_sections=true returns ONLY the section headers to pick from; "
        "sections=['a','b'] fetches several in one call"
    ),
    "read_user_config": (
        "Read a user config file (filename='printer.cfg' required): "
        "section='extruder' for one section, sections=['a','b'] for several in "
        "one call, list_sections=true for just the section headers, "
        "whole_file=true for one whole file, files=['a.cfg','b.cfg'] for "
        "several whole files. Call list_user_configs (no args) to see all "
        "available user files."
    ),
    "list_user_configs": (
        "List all user config files (from the printer host's native config path and "
        "imported user configs). Use when the user names a macro or section "
        "without saying which file it is in, then read the best candidate."
    ),
    "list_user_config_sections": (
        "List the section headers inside one user config file "
        "(filename='printer.cfg'); use to see what a file already contains "
        "before editing, then read_user_config(section=...)"
    ),
    "search_user_configs": (
        "Search the user's config files by filename or content keyword "
        "(query='level_bed'|'skr'|'bed_mesh', limit=N; several names at once: "
        "keywords=['level_bed','old_probe_home']). Every hit lists a "
        "REFERENCES checklist — each occurrence with section + line number — "
        "so rename/'every reference' jobs edit from the list and re-search "
        "until the counts hit 0. Use when the user names a macro or section "
        "without saying which file it is in."
    ),
    "search_example_configs": "Search example configs by board or printer (query='voron', limit=N)",
    "read_example_config": "Read a full example config file (filename='generic-....cfg')",
    "validate_klipper_config": (
        "VERIFY config TEXT for errors (config_text='...' required) — "
        "'check this for errors' / 'is this section correct' about ANY "
        "config text you can see, pasted by the user or written by you: "
        "required params, types, ranges. A schema or reference list CANNOT "
        "check text — never approve config text from a listing alone. For "
        "the user's saved files use validate_config_project"
    ),
    "validate_macro": (
        "Validate a gcode_macro against Klipper's Jinja rules (macro_text='...' required), "
        "including a render simulation of the default invocation; pass "
        "runtime_error='...' with a pasted Klipper error to trace its command back to the "
        "macro body line it rendered from"
    ),
    "simulate_macro": (
        "SIMULATE a macro on invocations YOU declare and read the exact "
        "commands Klipper would run (macro='NAME' from the current "
        "project — staged edits included — or macro_text='[gcode_macro "
        "...]' for a draft; scenarios=[{name?, params?, printer_state?, "
        "variables?}], e.g. scenarios=[{'name':'bare','params':{}},"
        "{'name':'with S','params':{'S':'215'}}]). variables sets a "
        "DECLARED variable_* by its stripped name (variable_fan_on -> "
        "{'fan_on': 'True'}); an undeclared name is refused with a "
        "warning and not injected. For ONE invocation skip the "
        "scenarios wrapper: params / variables / printer_state at the "
        "TOP LEVEL are that single invocation. runs=N = N consecutive calls from one "
        "starting state with the macro's own SET_GCODE_VARIABLE writes "
        "threaded between them, plus a 'commands differ: YES/NO' verdict "
        "(use runs=2 for toggle/remember questions); each call also "
        "prints expected effects (fan %, LED colours, temperature "
        "targets) as COMMANDED, not observed. A single-path call also prints an 'Execution "
        "trace': moves executed over the geometry the project declares "
        "and heater/fan/LED TARGET changes (before \u2192 after), ending "
        "in a 'Final state' line \u2014 read it before staging a macro "
        "meant to reach a NAMED spot (front centre is not the centre). "
        "Hardware names (FAN=, "
        "LED=, PIN=, SERVO=, HEATER=) are resolved against the project's "
        "own sections — FAN= only takes [fan_generic] names, so FAN=fan "
        "is a run-time refusal even when [fan] exists — and an unknown "
        "name comes back as a warning with Klipper's own near-miss hint. USE IT FOR ANY "
        "runtime-behavior question — 'will it fail when called like X?', "
        "'what does it actually send?', 'what happens on a bare call?' — "
        "before answering from source text; simulation warnings exist "
        "ONLY in its result, no other surface shows them"
    ),
    "validate_config_project": (
        "Validate the user's CURRENT config project on this host (all files, "
        "includes expanded) against the full schema — errors/warnings/infos "
        "with file+line. Call this for 'validate/check/review my config', "
        "'is my config OK?', 'what's wrong with my config' — instead of "
        "reading config files and judging by eye. No args validates "
        "everything; filenames=['printer.cfg'] for a subset. Use before "
        "advising FIRMWARE_RESTART; validate_klipper_config is for drafts "
        "you wrote"
    ),
    "list_connected_devices": (
        "List USB serial (/dev/serial/by-id paths for [mcu] serial:), UART, "
        "and CAN devices on this host, with CAN UUIDs from canbus_query "
        "(scan_can_uuids=false skips the bus scan). Use for serial:/canbus_uuid "
        "lines and 'which board is plugged in?'"
    ),
    "get_section_schema": (
        "LIST a section's allowed parameters from the schema "
        "(section='bed_mesh' or sections=['extruder','gcode_arcs']): types, "
        "defaults, required flags, enum values, numeric bounds. Use to "
        "learn WHICH params/values are legal BEFORE writing a new section; "
        "it cannot check text — for 'is this config correct?' use "
        "validate_klipper_config; get_config_reference_section only for "
        "prose explanations and examples"
    ),
    "get_klippy_status": (
        "Get Klipper's live state (ready / startup error / shutdown), the "
        "active print job, and klippy.log error context (attached "
        "automatically when not ready; include_log_excerpt=true with optional "
        "section_name/error_text forces it while ready). Call BEFORE "
        "recommending FIRMWARE_RESTART — it warns if a print would be "
        "interrupted"
    ),
    "generate_macro_template": (
        "Generate a ready-to-use macro template (macro_name='PRINT_START'|'PRINT_END'|"
        "'PAUSE'|'RESUME'|'CANCEL_PRINT'; include_bed_mesh option)"
    ),
}




# Snippets for the chat-loop write tools (advertised whenever the request is
# edit-capable; they are NOT registered MCP server tools — the
# chat proxy routes them request-scoped. Parity with the native surface
# is enforced by tests/test_ai_edit_tools.py.
_EDIT_TOOL_SNIPPETS: dict[str, str] = {
    "config_edit": (
        "Apply one mechanical edit to the user's config "
        "(file='printer.cfg', op='set_param'|'add_section'|'replace_section' "
        "|'delete_section'|'move_section'|'rename_section'|'patch_section' "
        "|'comment_section'|'uncomment_section'|'delete_file' "
        "|'add_include'"
        "|'remove_include'|'comment_include', section='bed_mesh', key='speed', value='50', "
        "new_section='gcode_macro MY_MACRO' for rename_section (renames the "
        "section header, body kept exactly — ALWAYS use this to rename a "
        "section or macro, never delete+re-add), "
        "to_file='fans.cfg' for move_section (moves the section into that "
        "file, creating it if new — the body is carried exactly and removed "
        "from the source in the same op; ALWAYS use this to move a section "
        "between files, never delete+re-add, and add its [include] with "
        "add_include afterwards when to_file is new), "
        "text='body for add/replace_section — replace_section replaces "
        "the ENTIRE body, include every param to keep', old_text='exact lines to "
        "replace', new_text='replacement lines — new_text REPLACES "
        "old_text; repeat the anchor lines inside new_text when adding; "
        "comment out a line = new_text with '# ' in front, uncomment = "
        "old_text with the '#', new_text without it', "
        "comment_section/uncomment_section disable/restore a WHOLE section "
        "(header + body) with section='<' only, "
        "target_file='x.cfg' for "
        "include ops (comment_include disables an include as '#[include x.cfg]' "
        "instead of deleting it). delete_file removes a whole file from the "
        "project (remove its [include] line first). value must be ONE LINE — "
        "multi-line values (gcode:) are dropped by some tool-call "
        "channels, write those with replace_section/patch_section. "
        "Batch multiple changes to one file in ONE call with "
        "ops=[{op=..., section=..., ...}, ...] (same fields per entry, "
        "file applies to all; applied in order, a failed entry is named "
        "by index while the rest apply) instead of multiple calls; never "
        "abbreviate or elide body content in text/new_text. A single "
        "change is a single-op call; changes are "
        "validated and staged "
        "for user review"
    ),
    "config_write": (
        "Create a NEW config file (file='new.cfg', content='full file "
        "content') — new files only; edit existing files with config_edit"
    ),
}




# ── Model-triggered edit skill ─────────────────────────────────────────
# The heavy edit protocol is lazy-loaded like an agent skill: a tiny index
# block always advertises the skill's NAME+DESCRIPTION; the write tools and
# the edit law stay hidden until the model itself calls load_skill. No
# regex auto-activation — intent guessing would re-admit the half-edit-on-
# a-question failure this gating exists to kill (plan 2026-09-10, Q4).
# Product behavior since the Phase-6 flag removal (2026-09-24): the old
# KWC_EDIT_SKILL_GATE env switch is gone (gate-ON matched gate-OFF at
# 91/94 with verified 5/5 activation); the harness keeps the per-request
# ChatRequest.editSkill override for A/B traces.
EDIT_SKILL_NAME = "config-editing"


MEMORY_SKILL_NAME = "printer-memory"


# W4-R2 (Cliff 2026-11-16): Klipper macro AUTHORING knowledge is its own
# skill — the edit law stays tool mechanics, injected only when editing is
# earned; macro rules load only when macro text is in play. Knowledge-class
# like printer-memory: never gates write tools.
MACRO_SKILL_NAME = "macro-authoring"


MEMORY_SKILL_DESCRIPTION = (
    "Fills in the user's printer memory with hardware facts (boards, "
    "kinematics, build volume, extruder type, probe). Use when the printer "
    "memory shows blank or missing fields, when the user asks to set up or "
    "correct their printer profile, or when a needed hardware fact is "
    "unknown and guessable-but-risky. Do NOT use when memory already "
    "contains the fact you need."
)


EDIT_SKILL_DESCRIPTION = (
    "Applies edits to the user's Klipper config files. Use when the request "
    "asks to change, add, remove, fix, or comment out a section, parameter, "
    "or macro, or the user approves a proposed edit. Do NOT use for "
    "questions about settings, validating pasted config text, drafting or "
    "showing config/macro text to read over or discuss without applying it, "
    "or any request that says not to change the files."
)


MACRO_SKILL_DESCRIPTION = (
    "Writes, fixes, explains, VALIDATES, and simulates [gcode_macro] "
    "gcode: Jinja rendering rules, params defaults, the validate-and-"
    "simulate workflow, terse examples, and common pitfalls. Use when "
    "drafting or fixing macro text, when asked to check or validate a "
    "macro, or when asked what a macro will actually do or send to the "
    "printer — it also unlocks the validate_macro and simulate_macro "
    "tools. Do NOT use for plain config-parameter changes or questions "
    "about non-macro sections."
)



LIST_HARDWARE_SPEC = {
    "name": "list_hardware",
    "description": (
        "List every section of a hardware class in the user's CURRENT "
        "config project (working state, including approved unsaved "
        "edits), each with its full text and file+line location. Use "
        "this BEFORE editing or advising on a component CLASS so the "
        "answer covers ALL of them — text search finds only sections "
        "whose name contains the keyword and misses e.g. [dotstar] or "
        "[output_pin casing_light]. type must be EXACTLY one of: 'led' "
        "(also lights/rgb), 'fan', 'stepper' (includes [tmc2240 "
        "stepper_x]; the extruder's own stepper is NOT a member — a "
        "note in the result names it], 'driver'/'drivers' (stepper "
        "drivers like [tmc2209 ...]), 'extruder' (also 'hotend'/'nozzle'), "
        "'heater'/'heaters'/'bed', 'probe', 'accelerometer', "
        "'mcu'/'board', 'servo', 'display', 'filament_sensor', "
        "'endstop', 'macro' (gcode_macro/delayed_gcode only); or "
        "any literal section type ('bed_mesh', 'idle_timeout'). "
        "Any other type fails and the result lists the valid classes. "
        "No type returns a one-line-per-group summary of everything "
        "present."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "description": (
                    "Hardware class ('led', 'fan', 'stepper', ...) or "
                    "literal section type; empty for a summary"),
            },
        },
    },
}



LOAD_SKILL_SPEC = {
    "name": "load_skill",
    "description": (
        "Load the full instructions for a listed skill and unlock its "
        "tools. Call this BEFORE attempting to use a skill; load each "
        "skill at most once per conversation."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "enum": [EDIT_SKILL_NAME, MEMORY_SKILL_NAME, MACRO_SKILL_NAME],
                "description": (
                    "Skill name from <available_skills>: config-editing, "
                    "printer-memory, macro-authoring (macro-authoring "
                    "unlocks validate_macro and simulate_macro; "
                    "config-editing unlocks the edit tools)"
                ),
            },
        },
        "required": ["name"],
    },
}



_LOAD_SKILL_SNIPPET = (
    "Load a skill's full instructions before using it — "
    "name='config-editing' (unlocks the edit tools), 'printer-memory' "
    "(hardware fact-finding playbook) or 'macro-authoring' (macro rules; "
    "unlocks validate_macro and simulate_macro)"
)



# Nudge replacement while the skill gate is CLOSED: pointing at a locked
# write tool (EDIT_NUDGE_TEXT) would be incoherent; the correction is the
# load step itself. Placeholder-only law (no real keys/values).
# EXCEPTION-FIRST shape (SKILL-* eval r1-r4, 2026-09-17): pure
# conditionals made gemma ACK the policy and stop (activation 4/5->2/5);
# imperative with a TAIL exception made the exception invisible
# (N04 FP returned). Leading the sentence with the exception ("Unless
# the user explicitly said NOT...") puts the negation first — gemma
# honors it on review-only requests — while the action clause stays the
# only executable path, so edit requests cannot dissolve into an ack.
_LOAD_SKILL_NUDGE_TEXT = (
    "Unless the user explicitly said NOT to change their files, the block "
    "you just wrote in chat text is inert and must be redone through the "
    "tools: call load_skill(name='config-editing') now, then apply the "
    "change with the edit tool (multiple changes to one file go in ONE "
    "call's ops list)."
)




def _edit_skill_body() -> str:
    """The skill body returned by load_skill: the edit law plus the
    unlocked tools' arg shapes (text-protocol models receive no JSON
    schema, so the tool snippets travel WITH the body)."""
    tool_lines = "\n".join(
        f"- {name}: {snippet}" for name, snippet in _EDIT_TOOL_SNIPPETS.items())
    return (
        f"Skill '{EDIT_SKILL_NAME}' loaded — the tools below are now "
        "available for this conversation.\n\n"
        f"{EDIT_PROTOCOL_PROMPT}\n\n"
        "Unlocked tools:\n" + tool_lines
        # W6.5 enrichment (approved 2026-11-13, Claude Code post-compaction
        # re-read bias): the work-ledger tells the model WHAT it touched;
        # this rule is what to do about it — re-ground, never edit from
        # remembered text (the human edits by hand between turns too).
        + "\n\nCross-turn grounding: a Conversation work-ledger may appear "
        "later in this prompt naming the sections you read or edited in "
        "earlier turns ('read' = touched). Their content may have changed "
        "since. Re-read a section with read_user_config immediately before "
        "editing it in a later turn — never edit from remembered text."
    )




_SKILL_INDEX_BLOCK = (
    "<available_skills>\n"
    f"- {EDIT_SKILL_NAME}: {EDIT_SKILL_DESCRIPTION}\n"
    f"- {MEMORY_SKILL_NAME}: {MEMORY_SKILL_DESCRIPTION}\n"
    f"- {MACRO_SKILL_NAME}: {MACRO_SKILL_DESCRIPTION}\n"
    "</available_skills>\n"
    "If the user's request is about editing their config, call load_skill "
    "with the skill name FIRST — the edit tools are not available until "
    "you do. If the request is about WRITING, fixing, explaining, "
    "CHECKING, or VALIDATING a macro's gcode (Jinja, params, what it will "
    "send or do), ALSO call load_skill(name='macro-authoring') — the "
    "macro rules, examples, and pitfalls live there AND it unlocks the "
    "validate_macro and simulate_macro tools; a macro request that needs "
    "those tools without this load will fail. Load config-editing on top "
    "only when the macro must actually be saved. If the printer memory "
    "has blank fields you need (or you are about to guess a hardware "
    "fact), load_skill(name='printer-memory') and follow its playbook "
    "instead of guessing. Questions about Klipper that need none of these "
    "never need a skill."
)




def _memory_skill_body() -> str:
    """The skill body returned by load_skill(name='printer-memory'):
    the hardware fact-finding playbook. No tools unlock — every tool it
    uses (read_user_config, search_example_configs, ...) is already
    advertised; what the body adds is WHERE to look for each field."""
    return (
        f"Skill '{MEMORY_SKILL_NAME}' loaded.\n\n"
        "Goal: fill the printer memory fields with FACTS, never guesses.\n"
        "For each field: (1) look for evidence in the user's config and "
        "bundled example configs; (2) ask the user only what you cannot "
        "determine; (3) never invent a value.\n\n"
        "Where to look:\n"
        "- mainboard / toolheadBoard / expanderBoards: check the "
        "DERIVED HARDWARE INVENTORY in this conversation FIRST \u2014 "
        "the app parses every [mcu] section (names, roles, chips, "
        "hosting) and it is ground truth; copy board names from it "
        "verbatim. Without it: the [mcu] sections name MCUs; board "
        "models come from canbus_query-style notes, "
        "# comments, or search_example_configs with the MCU chip + "
        "pin-style clues, confirmed via read_example_config. If the exact "
        "model stays unconfirmed, STILL record the certain part as a "
        "factual description (e.g. 'STM32F446 board — model unconfirmed') "
        "— stating what IS known is not a guess; leaving a known chip "
        "out is worse than a hedged entry.\n"
        "- printerName: user messages or config comments first (e.g. "
        "'# Voron Trident 250'); never guess from kinematics alone.\n"
        "- kinematics: the [printer] section's kinematics: key — read it, "
        "do not infer.\n"
        "- probe: the [probe] / [bltouch] / [load_cell] sections and "
        "probe pin comments (Voron Tap = [probe] with no bltouch).\n"
        "- buildVolume: MECHANICALLY DERIVABLE — do not ask for it if "
        "the config is available. Cartesian/CoreXY: width/depth/height "
        "from [stepper_x]/[stepper_y]/[stepper_z] position_max minus "
        "position_min (position_min defaults to 0), e.g. 250x250x210. "
        "Delta/rotary_delta: 'round Ø' twice the [printer] "
        "print_radius (or delta_radius). The app's Macro Designer "
        "derives it this same way programmatically. If the auto-fill "
        "prompt already gives you derived machine facts, USE them "
        "verbatim.\n"
        "- extruderType: 'direct' or 'bowden' ONLY. Evidence: bowden "
        "tubes show up as long bowden_length / pressure_advance "
        "discussion, Titan/BMG paired with a remote motor, or the user "
        "saying so; typical modern Voron toolheads (AbbottCluster, "
        "Afterwise, Orbiter-on-carriage) are direct drive. If the config "
        "does not settle it, ASK — one short question, both options "
        "named.\n\n"
        "Return the proposal in a fenced `printer-memory` code block "
        "with ONLY these 9 fields (omit the ones that stay unknown):\n"
        "mainboard, toolheadBoard, expanderBoards, printerName, "
        "kinematics, probe, buildVolume, extruderType, additionalNotes.\n"
        "   ```printer-memory\n"
        "   {\"kinematics\": \"CoreXY\", \"buildVolume\": \"250x250x210\", "
        "\"extruderType\": \"direct\"}\n"
        "   ```\n"
        "The user confirms before anything is saved. Leave a field out "
        "rather than guessing — an omitted field is honest; a wrong one "
        "poisons every later answer.\n\n"
        "ALWAYS return the block in the SAME reply, even when you are "
        "also asking questions: emit every fact you have determined NOW "
        "(a partial profile saves fine), then ask about the rest. Never "
        "wait for answers before returning what you already know — your "
        "facts are lost if the conversation moves on."
    )




# Shipped example bodies — constants so tests/test_macro_skill.py re-derives
# them through the real render engine every CI run. Blind-review law
# (2026-11-17): examples are what models copy; an example that does not
# render is a defect, not typography.
MACRO_EX_BLINK = (
    "[gcode_macro BLINK]\n"
    "variable_state: 0\n"
    "gcode:\n"
    "    {% set dur = params.DUR|default(0.5)|float %}\n"
    "    {% set on = (state + 1) % 2 %}\n"
    "    SET_GCODE_VARIABLE MACRO=BLINK VARIABLE=state VALUE={on}\n"
    "    SET_PIN PIN=casing_light VALUE={on}\n"
    "    G4 P{(dur * 1000)|int}\n"
)



MACRO_EX_PARK = (
    "[gcode_macro PARK]\n"
    "gcode:\n"
    "    {% set z = params.Z|default(0)|float %}\n"
    "    SAVE_GCODE_STATE NAME=park_state\n"
    "    G90\n"
    "    G1 Z{ [z, printer.toolhead.axis_maximum.z - 1]|min } F600\n"
    "    RESTORE_GCODE_STATE NAME=park_state\n"
)




def _macro_skill_body() -> str:
    """The skill body returned by load_skill(name='macro-authoring'):
    Klipper macro authoring law. The 2026-11-21 lazy gate made this load
    the UNLOCK for validate_macro/simulate_macro (registry `gates_tools`) —
    body and tools move together (Invariant A); what the body carries is
    the WORKFLOW (simulate before you claim) and the rules the W2 engine
    actually enforces (no unenforced prose drift — W4 law).

    v2 (2026-11-17, double-blind review — both reviewers converged, each
    claim re-verified against the engine/klipper source): filter order is
    default-BEFORE-coerce (numeric filters abort on Undefined; Klipper's
    own Command_Templates.md:127), BLINK gained the SET_GCODE_VARIABLE
    write-back and both examples are engine-pinned, the M104/M140 wait
    claim was inverted (heaters.py 'wait and temp': M104 never waits,
    M109/M190 skip the wait at target 0), the shadow phrasing became the
    registration-conflict load error (gcode.py:144), doc pointers use
    filename= per the real schema, and the simulator's non-recursion is
    disclosed. The verdict-first ANSWER law was REMOVED per Cliff
    (2026-11-17): four prose levers demonstrably failed on MACRO-17; the
    mechanical trace guard (test_sim_verdict_guard.py) carries it.

    Grounding sources: the validator/sim finding codes, reference/klipper
    klippy sources, and reference/reference_docs/klipper_docs/.
    """
    return (
        f"Skill '{MACRO_SKILL_NAME}' loaded.\n\n"
        "You are drafting or fixing [gcode_macro] gcode. This skill is "
        "macro KNOWLEDGE; to save anything to the user's files, "
        "load_skill(name='config-editing') first — staging belongs to "
        "that skill.\n\n"
        "Workflow:\n"
        "1. Read before reasoning: read_user_config requires filename= — "
        "when the user names only a macro, resolve the file first with "
        "list_user_configs or search_user_configs. Read the macro AND "
        "every macro it invokes (a bare command-name line in the body) — "
        "never reason about text you have not read.\n"
        "2. validate_macro takes macro_text= — the FULL '[gcode_macro "
        "...]' section text, not a name — after every draft or patch. "
        "When the user pastes a Klipper error, pass runtime_error='...' "
        "(the error line verbatim): the tool maps the failing command "
        "back to the body line.\n"
        "3. simulate_macro BEFORE answering or staging: macro='NAME' "
        "resolves a macro already in the config; macro_text= renders a "
        "draft. Cover the BARE call (no params) AND every parameter "
        "branch — scenarios=[{params?, printer_state?, variables?}] is "
        "capped at 8 per call, so split across calls and say which "
        "branches were not simulated. Simulator scope: the render covers "
        "THIS macro's template only — macros it invokes are NOT "
        "expanded; read and simulate each callee separately and say "
        "which macro each rendered line came from. Answer runtime "
        "questions FROM the rendered lines and quote them; never narrate "
        "an expansion the simulator did not show.\n"
        "4. Staging: to stage a fix, load_skill(name='config-editing') "
        "first — the staging tools do not exist until it is loaded; "
        "every staged change passes the user's review before anything "
        "lands. An explicit refusal binds: review-only, show-only, or "
        "do-not-change-my-files means return the text in a ```cfg block "
        "and stage nothing.\n\n"
        "Lexical rules (before any Jinja semantics):\n"
        "- Klipper templates use SINGLE braces: SET_PIN VALUE={on}. "
        "{{ expr }} is a syntax error, not a silent no-op.\n"
        "- '#' comments are stripped BEFORE templating: Jinja never sees "
        "commented text, and a '#'-commented {% if %} is inert.\n\n"
        "Rendering law (how Klipper evaluates the body):\n"
        "- The whole macro renders BEFORE any of its commands run. State "
        "changed by an early command is INVISIBLE to later Jinja blocks "
        "in the same macro.\n"
        "- params keys arrive UPPERCASE and as STRINGS; rawparams is the "
        "raw argument tail.\n"
        "- Default BEFORE you coerce: params.SPEED|default(60)|float, "
        "params.N|default(0)|int, params.S|default('X'). Filters run "
        "left-to-right, so |float on an ABSENT param aborts the whole "
        "render before |default can fire.\n"
        "- A param sent EMPTY (MACRO S= with nothing after it) is "
        "DEFINED, so plain |default passes the '' through and the "
        "command fails to parse at runtime ('Unable to parse') — use the "
        "boolean form: params.X|default('10', true). SET_LED color args "
        "RED/GREEN/BLUE are floats 0..1.\n"
        "- A required param is legitimate design: params.S|float with no "
        "default is the macro SAYING S is mandatory, and the bare call "
        "failing is the correct answer — report it as designed; add a "
        "default only when the user wants one.\n"
        "- Prefer simple values (SAVE_VARIABLE, params defaults) over "
        "deep printer.a.b.c lookups — a wrong dotted path resolves to "
        "nothing at runtime. printer.* paths must come from "
        "Status_Reference.md, and a scenario must DECLARE the path "
        "(printer_state={'toolhead.axis_maximum.z': 250}) for the render "
        "to follow it.\n"
        "- {% set %} lives ONE render only. variable_x is exposed to the "
        "template as the bare name x; only SET_GCODE_VARIABLE "
        "MACRO=... VARIABLE=x VALUE=... persists across calls, and the "
        "write lands on the NEXT call (this body already rendered) — "
        "prove toggles and memory with runs=2.\n"
        "- A {% set %} inside a {% for %} block does NOT survive the "
        "loop (if/else blocks are fine); compute accumulated values "
        "outside the loop.\n\n"
        "G-code discipline (what the validators enforce):\n"
        "- M109/M190 are the built-in Set-and-Wait commands: they block "
        "inside macros until the target is reached — never emulate them "
        "with M104 + TEMPERATURE_WAIT for the extruder/bed. Exception: "
        "BOTH skip the wait when the target is 0, so M109 S0 returns "
        "immediately and cools nothing — to wait for a cooldown use "
        "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=60, which is also the "
        "only wait for heaters with no M109/M190 (chamber, "
        "heater_generic). M104/M140 are Set-only and NEVER wait. "
        "simulate_macro's 'Expected effect' shows Set vs Set and Wait "
        "per command.\n"
        "- Naming a macro after a stock command ([gcode_macro M109]) "
        "without rename_existing is a config LOAD failure — 'gcode "
        "command M109 already registered' — not a silent override. To "
        "wrap the original: [gcode_macro M109] with rename_existing: "
        "M99109 (uncomment a '#rename_existing:' line if the body "
        "carries one) and call the renamed command from the body.\n"
        "- 'params_<name>:' lines inside [gcode_macro] are a config LOAD "
        "error in real Klipper. KWC's simulator honors them as sim-only "
        "defaults, so a draft can LOOK fine resting on one — never rely "
        "on it; defaults live in |default() in the body.\n"
        "- Movement macros: SAVE_GCODE_STATE, explicit G90/G91, an "
        "explicit F on the first G0/G1, then RESTORE_GCODE_STATE. Moves "
        "need homed axes: a standalone movement macro either homes or "
        "checks printer.toolhead.homed_axes and states its "
        "precondition. After drafting a move to a NAMED bed spot, "
        "single-path simulate and read the trace's 'Final state' line "
        "BEFORE staging: its annotation (centre / \u2248front edge / % "
        "of span) must match the spot the user named — a clean render "
        "proves syntax, the trace is what proves placement.\n"
        "- G2/G3 arcs need a [gcode_arcs] section added in the SAME "
        "change — validate macro + section together with "
        "validate_klipper_config (draft text) or validate_config_project "
        "(saved files); validate_macro only sees the macro text.\n"
        "- delayed_gcode is its OWN section ([delayed_gcode NAME] with "
        "initial_duration), not a [gcode_macro] feature: it receives no "
        "params (state comes from variables) and re-arms via "
        "UPDATE_DELAYED_GCODE ID=NAME DURATION=...\n"
        "- Commands the registry does not know come back UNSTAGED from "
        "the staging step with a suggestion: fix the command or name the "
        "plugin that provides it.\n\n"
        "Examples — both verified through the render engine; shapes that "
        "render on every call form:\n"
        "```\n"
        + MACRO_EX_BLINK + "\n"
        + MACRO_EX_PARK +
        "```\n"
        "BLINK toggles ONLY because of the SET_GCODE_VARIABLE line — "
        "drop it and state never changes; verify with runs=2 (VALUE=1, "
        "then VALUE=0). PARK reads axis_maximum as the sanctioned "
        "exception to prefer-simple: declare "
        "printer_state={'toolhead.axis_maximum.z': 250} in the scenario "
        "to verify it, and remember PARK assumes homed axes.\n\n"
        "Deep reference (already-available tools — name the doc, do not "
        "guess its content):\n"
        "- read_klipper_doc(filename='Command_Templates.md') — full "
        "Jinja syntax, params/rawparams, action_respond_info/"
        "action_raise_error. offset/limit are CHARACTERS — paginate a "
        "long doc.\n"
        "- get_config_reference_section(section_name='gcode_macro') — "
        "the [gcode_macro] config prose (delayed_gcode has its own "
        "section name); list_config_reference_sections lists every "
        "section name.\n"
        "- read_klipper_doc(filename='Status_Reference.md') — the ONLY "
        "source of valid printer.* status paths.\n"
        "- search_klipper_docs(query='...') to find which doc covers a "
        "topic; list_klipper_docs to see what docs exist."
    )



# W4-R2 registry: the ONE source for skill facts. gates_write — only
# config-editing earns the write surface (a knowledge load must never arm
# edits, the r4b trap). sticky — a sticky body re-rides every follow-up
# request (lean replay strips tool results); printer-memory is NOT sticky:
# its playbook is one-shot and the block proposal it produces already
# lands in the history.
_SKILL_REGISTRY: dict[str, dict] = {
    EDIT_SKILL_NAME: {
        "description": EDIT_SKILL_DESCRIPTION,
        "body": _edit_skill_body,
        "gates_write": True,
        "sticky": True,
        "gates_tools": [],
    },
    MEMORY_SKILL_NAME: {
        "description": MEMORY_SKILL_DESCRIPTION,
        "body": _memory_skill_body,
        "gates_write": False,
        "sticky": False,
        "gates_tools": [],
    },
    MACRO_SKILL_NAME: {
        "description": MACRO_SKILL_DESCRIPTION,
        "body": _macro_skill_body,
        "gates_write": False,
        "sticky": True,
        # Lazy-gated tool surface: these schemas are ~2.1k tokens of EVERY
        # request's fixed head, and dogfood traces show the model already
        # loads this skill before 33/39 validate/simulate calls. The gate
        # mirrors config-editing: registry is the single source of the
        # names; builders filter, dispatch kicks back, NEVER executes.
        "gates_tools": ["validate_macro", "simulate_macro"],
    },
}



# Every tool name hidden behind a skill load (the ONLY place to add one is
# the registry entry above — never at a builder or dispatch site).
MACRO_GATED_TOOLS = frozenset(
    name for _e in _SKILL_REGISTRY.values() for name in _e.get("gates_tools", ()))





def _unknown_skill_text(requested: str) -> str:
    return (f"Unknown skill '{requested}'. Available skills: "
            + ", ".join(f"'{name}'" for name in _SKILL_REGISTRY) + ".")




def _skill_load_in_trail(messages: list[dict], skill_name: str) -> bool:
    """True once load_skill(SKILL) actually ran in this conversation.
    Mechanical evidence only (tool-result markers / echoed native
    tool_calls) — never keyword heuristics. An empty skill name is the
    legacy config-editing convention and counts ONLY for config-editing.
    """
    for msg in messages:
        if str(msg.get("role", "")) not in ("user", "assistant"):
            continue
        content = str(msg.get("content", ""))
        # Name-anchored (r4b trap): a printer-memory load in the history
        # must NOT count as the edit skill being active. The tool-result
        # marker carries `name=<skill>` verbatim.
        if re.search(r"\[Tool result: load_skill\(name=?['\"]?"
                     + re.escape(skill_name), content):
            return True
        for call in msg.get("tool_calls") or []:
            fn = call.get("function") if isinstance(call, dict) else None
            if not isinstance(fn, dict) or fn.get("name") != "load_skill":
                continue
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (json.JSONDecodeError, ValueError):
                    args = {}
            name = str((args or {}).get("name", ""))
            if name == skill_name or (not name
                                      and skill_name == EDIT_SKILL_NAME):
                return True
    return False




def _load_skill_active(messages: list[dict]) -> bool:
    """True once load_skill has actually run for the EDIT skill in this
    conversation (delegates to the generalized per-name scan).

    Follow-up turns from the frontend now carry the client-derived
    loadedSkills flag instead (W0 sticky activation: the lean replay
    strips native tool_calls, so this scan sees nothing on replayed
    trails). This scan STAYS — the text protocol writes its tool-result
    marker into content, and harness arms still rely on it."""
    return _skill_load_in_trail(messages, EDIT_SKILL_NAME)




# A skill body present in text: its own first line (native echoes and
# re-injected bodies) or the text-protocol tool-result marker (which wraps
# the body). Compiled once per skill name.
_SKILL_TRAIL_RES: dict[str, re.Pattern] = {}




def _skill_body_in_trail(messages: list[dict], skill_name: str) -> bool:
    """True when the trail already carries SKILL's body. Keeps the W0/W4-R2
    re-injection idempotent: a sticky body rides the prompt exactly once per
    conversation, from whichever source arrived first."""
    pattern = _SKILL_TRAIL_RES.get(skill_name)
    if pattern is None:
        pattern = re.compile(
            r"Skill '" + re.escape(skill_name) + r"' loaded"
            r"|\[Tool result: load_skill\(name=?['\"]?" + re.escape(skill_name)
        )
        _SKILL_TRAIL_RES[skill_name] = pattern
    return any(pattern.search(str(m.get("content", ""))) for m in messages)




# Pinning marker: the full unique header (loose 'autofill'/'auto-fill'
# prose must never suppress the block — see S3b tests).
_AUTOFILL_TRAIL_RE = re.compile(
    r"\*\*Printer Memory Auto-Fill\*\*"
)




def _autofill_in_trail(messages: list[dict]) -> bool:
    """True when the conversation trail already carries the blank-memory
    auto-fill block (S3b trail-idempotence).

    The block embeds keystroke-derived facts (derive_machine_facts /
    derived hardware inventory) in the joined system HEAD, i.e. the prefix
    cache's first-appearance region. Re-emitting it every turn rewrites
    bytes at offset ~0 as soon as the user's config changes, busting the
    provider cache for the whole transcript. It is a first-request
    artifact: once the trail carries it, the head must not re-emit it.
    Mirrors _skill_body_in_trail's idempotence contract."""
    return any(
        _AUTOFILL_TRAIL_RE.search(str(m.get('content', '')))
        for m in messages
    )




# W6 work-ledger: the client's action-record window. Mirrors the client
# law (utils/chatWorkLedger WORK_LEDGER_MAX_TURNS); rows outside it are
# dropped server-side as a defensive re-cap, never a guess.
WORK_LEDGER_MAX_TURNS = 10


# Defensive flood cap: ~10 turns x a bounded number of sections. The
# client caps turns and row noise; this only stops a hand-built request
# turning the ledger into a payload channel.
WORK_LEDGER_MAX_ROWS = 60



_LEDGER_VERDICTS = ("pending", "kept", "undone", "failed", "touched",
                    # PR #43 review F6/F17: staging whose decision record
                    # did not survive a reload. It must reach the model as
                    # an honest unknown row — DROPPING the row would let
                    # the header teach 'absence = never staged', which is
                    # exactly the false claim F6 exists to stop.
                    "unknown")



# PR #43 review F17: per-field byte bounds (the client bounds detail at
# 120; the backend re-caps defensively — this channel carries names, and
# a hand-built request must not turn a name into a payload channel) and
# whitespace collapsing for ALL THREE text fields: file was only
# strip()'d, so an embedded newline injected extra lines into the ledger
# message verbatim.
_LEDGER_FIELD_MAX = 200


_LEDGER_DETAIL_MAX = 120




def _ledger_field(raw: object, cap: int) -> str:
    """One-line, length-bounded rendering of a ledger text field."""
    text = " ".join(str(raw or "").split())
    if len(text) > cap:
        text = text[:cap - 1] + "…"
    return text




def _render_work_ledger(rows: list | None,
                       current_turn: int | None = None) -> str | None:
    """Render client-derived work-ledger rows as ONE system message body.

    Verbatim re-delivery: names + verdicts only, no interpretation — the
    backend never concludes anything from the record (review law; the
    human's keep/undo decisions stay client-side). Deterministic output
    (oldest turn first, newest last; sections ordered by file then name)
    so the rendered text stays stable for the KV cache. Malformed rows
    drop silently — an absent line claims nothing, a garbage line would.
    """
    # Pass 1: judge each row's turn coordinates ONCE and pair them with
    # the row — a separate filter pass over `rows` would have to
    # re-implement this exact predicate and drift from it (a bool
    # `turnOffset` is `is not None` yet not an int: precisely such a
    # drift). Pass 2 then reads the same pairs.
    ct = current_turn if (isinstance(current_turn, int)
                          and not isinstance(current_turn, bool)
                          and current_turn > 0) else None
    paired: list[tuple[dict, int | None, int | None]] = []
    has_any_ordinal = False
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_offset = row.get("turnOffset")
        offset_opt = (raw_offset if isinstance(raw_offset, int)
                      and not isinstance(raw_offset, bool) else None)
        raw_ordinal = row.get("turnOrdinal")
        # C1: absolute creation turn (the client is ground truth for its
        # own event). A payload with NO ordinals anywhere is a legacy
        # client and keeps the old relative rendering untouched; offset-
        # only rows inside an absolute payload anchor on currentTurn.
        ordinal_opt = (raw_ordinal if isinstance(raw_ordinal, int)
                       and not isinstance(raw_ordinal, bool)
                       and raw_ordinal > 0 else None)
        if offset_opt is None and ordinal_opt is None:
            continue
        if ordinal_opt is not None:
            has_any_ordinal = True
        paired.append((row, offset_opt, ordinal_opt))
    if not paired:
        return None

    valid: list[tuple[int, int | None, str, str, str, str]] = []
    for row, offset_opt, ordinal_opt in paired:
        # Window law offset: for absolute rows it is anchored on the
        # request currentTurn, else on the row's own offset (a coherent
        # client keeps offset == current - ordinal). Rows with neither an
        # offset nor an anchor are unjudgeable against the window —
        # render them (absence would claim more than presence does).
        effective: int | None
        if ordinal_opt is not None:
            if offset_opt is not None:
                # Client law offset == current - ordinal => the implied
                # current turn is ordinal + offset. (The old '- 1' shifted
                # the whole window one turn late: freshest row dropped,
                # an 11th row admitted.)
                anchor = ct if ct is not None else ordinal_opt + offset_opt
                effective = anchor - ordinal_opt
            else:
                effective = ct - ordinal_opt if ct is not None else None
        else:
            # Pre-C1 law, kept: a row whose turnOffset is missing OR not
            # an int has no place in the ledger — in ANY payload mode
            # (a garbage offset claims nothing even beside good rows).
            if offset_opt is None:
                continue
            # Offset-only row inside an absolute payload anchors on
            # currentTurn for the window check.
            effective = offset_opt if ct is None else ct - offset_opt
        if effective is not None and not (1 <= effective <= WORK_LEDGER_MAX_TURNS):
            continue
        window_offset = effective if effective is not None else 1
        # Absolute header iff the payload is an absolute one (some row
        # carries a creation turn); legacy relative header otherwise.
        rendered_ordinal: int | None = None
        if has_any_ordinal:
            rendered_ordinal = ordinal_opt if ordinal_opt is not None else (
                ct - offset_opt if (ct is not None and offset_opt is not None) else None)
        file = _ledger_field(row.get("file"), _LEDGER_FIELD_MAX)
        section = _ledger_field(row.get("section"), _LEDGER_FIELD_MAX)
        verdict = str(row.get("verdict") or "").strip()
        if not file or verdict not in _LEDGER_VERDICTS:
            continue
        detail = _ledger_field(row.get("detail"), _LEDGER_DETAIL_MAX)
        valid.append((window_offset, rendered_ordinal, file, section, verdict, detail))
    if not valid:
        return None
    # Oldest turn first, newest last; deterministic within a turn.
    # C1: the group key is the ABSOLUTE turn (descending = oldest
    # first), not the per-send window offset — otherwise adding a new
    # turn shifts every older group header down one line and rewrites
    # the block's middle. Absolute groups are frozen once written: the
    # ledger block becomes append-only, which is what keeps the merged
    # prefix byte-stable across turns. Legacy offset-only rows anchor on
    # currentTurn (ct - offset, their absolute turn anyway); without a
    # currentTurn every key is None and the stable sort keeps the
    # client's oldest-first row order (the documented row law).
    def _absolute_of(r):
        return r[1] if r[1] is not None else (
            ct - r[0] if ct is not None else None)
    if any(_absolute_of(r) is not None for r in valid):
        # ASCENDING absolute = oldest first. (The pre-C1 key was
        # OFFSET-descending, which was the same order — offsets run
        # backwards to turns. Negating absolute orders the ledger
        # NEWEST-first, rewriting the block's middle every turn.)
        # A row with no absolute coordinate (offset-only, no currentTurn)
        # sorts LAST in client order rather than crashing the whole
        # render: a bare None key raises TypeError against int keys, and
        # the caller's swallow would silently drop EVERY row.
        valid.sort(key=lambda r: (
            _absolute_of(r) if _absolute_of(r) is not None else float("inf"),
            r[2], r[3]))
    else:
        # Pure legacy payload without a currentTurn anchor: keep the
        # pre-C1 window sort (offset descending = oldest first).
        valid.sort(key=lambda r: (-r[0], r[2], r[3]))
    # PR #43 B-04: the flood cap must drop the OLDEST rows — turnOffset 1
    # is the NEWEST turn (utils/chatWorkLedger), so with the list sorted
    # oldest-first the tail is what the model needs. The old
    # 'del valid[MAX:]' kept the oldest 60 and threw away the recent
    # staging the ledger is FOR, then told the model the missing recent
    # sections 'were never staged'. Keep the newest MAX rows instead.
    elided = 0
    if len(valid) > WORK_LEDGER_MAX_ROWS:
        elided = len(valid) - WORK_LEDGER_MAX_ROWS
        del valid[:elided]

    def _outcome(verdict: str, detail: str) -> str:
        if verdict == "pending":
            return "staged (awaiting review)"
        if verdict == "kept":
            return "kept"
        if verdict == "undone":
            return "undone by user"
        if verdict == "touched":
            return "read (content may have changed since)"
        if verdict == "unknown":
            return "staged (decision not recorded)"
        return f"FAILED: {detail}" if detail else "FAILED"

    header = (
        "Conversation work-ledger (recorded by the client; the outcomes "
        "of YOUR staged edits and the user's review decisions; oldest "
        "turn first, newest last). A section that no longer appears has "
        "left the recorded window — its absence claims nothing and is "
        "NOT evidence of past staging; config state itself is "
        "always re-derivable via the read tools. Outcomes: 'kept' = user "
        "accepted at review; 'undone by user' = applied successfully, "
        "then removed by the user at review — the edit itself did NOT "
        "fail; 'FAILED' = never applied (the failure code follows); "
        "'staged' = awaiting review; 'staged (decision not recorded)' = "
        "the review outcome is NOT in the record — never infer kept, "
        "undone, or still-pending from it; 'read' = section re-read in a "
        "later turn."
    )
    if ct is not None:
        # #13 ruling (2026-11-22): the absolute '- turn N' group headers
        # replaced the old '- previous turn:' labels, which carried the
        # recency anchor implicitly — the model could no longer order N
        # against 'now'. State the anchor once in the header. Cache
        # position: the DEFAULT wire shape (tail_system) delivers this
        # block AFTER the transcript, so a per-turn header rewrite
        # churns only the volatile tail; on the rare `merged` downgrade
        # rung it churns the head — correctness (recency) over cache
        # there, ladder downgrade is already the degraded path.
        header += f" This request is being sent at conversation turn {ct}."
    lines: list[str] = []
    current_key = None
    for offset, row_ordinal, file, section, verdict, detail in valid:
        # Group on the SAME absolute key the sort used, so two rows that
        # share a turn never double-header even if a client's offsets
        # drifted within the payload.
        group_key = row_ordinal if row_ordinal is not None else (
            ct - offset if ct is not None else offset)
        if group_key != current_key:
            # C1: with absolute turn numbers the header bytes are stable
            # across every later send of the same conversation — the
            # point of the whole exercise. Legacy offset-only rows keep
            # the relative labels (baseline behavior).
            if row_ordinal is not None:
                when = f"turn {row_ordinal}"
            elif has_any_ordinal and ct is not None:
                # Offset-only row inside an absolute payload: anchors on
                # currentTurn — same absolute string, group_key holds it.
                when = f"turn {group_key}"
            else:
                when = "previous turn" if offset == 1 else f"{offset} turns ago"
            lines.append(f"- {when}:")
            current_key = group_key
        # Created files are file-level write rows; touched rows mark
        # what earlier turns grounded on.
        if verdict == "touched":
            label = f"[{section}] in {file} (read)" if section else f"{file} (read)"
        else:
            label = f"[{section}]" if section else f"{file} (new file)"
            suffix = f" in {file}" if section else ""
            label += suffix
        lines.append(f"    {label} -> {_outcome(verdict, detail)}")
    if elided:
        # F17 header truthfulness: when the flood cap dropped rows, say
        # so — never let the model read the trimmed window as complete.
        lines.append(f"- ({elided} older entries elided: window full; "
                     "their absence claims nothing)")
    return header + "\n" + "\n".join(lines)




def _build_mcp_tool_context(edit_capable: bool = False, *,
                            skill_active: bool = False,
                            native_mode: bool = False,
                            macro_skill_active: bool = False,
                            tools_catalog: bool = True) -> str:
    """Build the 'Available Tools' section for the system prompt.

    The TEXT arm advertises every registered tool here (one-line snippets;
    niche helpers under a "Specialized tools" heading) — for a
    text-protocol turn this catalog is the ONLY channel, so param coverage
    is enforced by test_api_routes
    test_tool_context_snippets_cover_schema_params.

    NATIVE turns ship it once in the `tools` array instead (2026-11-22
    industry posture: schemas travel in the array; the head carries
    behavioral laws, not a catalog — see tests/test_native_catalog_trim.py
    + the skill dossier). `tools_catalog=True` on a native turn means the
    endpoint was DETECTED tools-blind (the array is being ignored) or the
    arm was forced (harness A/B): insurance as a substitute, never a
    duplication on a healthy wire.

    EXEMPT from the trim: the skill INDEX + unlock law (signpost). It
    routes to skill-GATED tools that are absent from the array until the
    skill loads, so no channel carries them except this block — while any
    gate is closed it rides every arm (bank regression 2026-11-22).
    """

    parts = [
        "# Available Tools",
        "",
        "Use these tools proactively. They are how you access the user's "
        "configs, the bundled Klipper docs, and validation. Before asking "
        "the user for information, prefer a tool that can fetch or verify "
        "it — read_user_config for config files, search_klipper_docs or "
        "get_config_reference_section for docs, validate_klipper_config / "
        "validate_macro for drafts. Do not guess when a tool can answer. "
        "read_user_config / list_user_config_sections show only what ALREADY "
        "exists in the user's files; list_config_reference_sections / "
        "get_config_reference_section / get_section_schema / "
        "search_klipper_docs show what Klipper SUPPORTS. When the user asks "
        "to ADD or SETUP a section or parameter, look it up first — a valid "
        "Klipper section may not be in the user's config yet. To verify "
        "which PARAMETERS and values a section accepts, call "
        "get_section_schema (fast, exact types/defaults/enums/bounds); use "
        "get_config_reference_section only when you need the prose "
        "explanation or examples of what the section does.",
        "",
        # Format law is protocol-specific. Advertising the ```tool block to
        # a native server is what teaches small models to narrate the
        # protocol back at the user ("I see you've shared the tool-call
        # instructions..."), so native turns get the short machine-channel
        # statement instead. The ```tool block stays for tool_protocol=text.
        *([
            "Use your tools by calling them directly — the tool results come",
            "back to you automatically; never write tool calls as text.",
        ] if native_mode else [
            "Text format (used by providers without native function calling): put a JSON ",
            "code block tagged `tool` in your reply:",
            "",
            "```tool",
            """{"name": "tool_name", "arguments": {"key": "value"}}""",
            "```",
            "",
            "The tool runs and the result is returned as a follow-up message — use it to answer.",
        ]),
    ]

    # The INDEX is the pointer at every locked surface: the write tools
    # behind config-editing (edit-capable arm) and the macro tools behind
    # macro-authoring (EVERY arm — load_skill is how a read-only turn
    # unlocks validate/simulate). Ride whenever ANY gate is closed.
    signpost_required = (edit_capable and not skill_active) or not macro_skill_active
    if not tools_catalog:
        # Native-trimmed arm: LAWS above, the SKILL SIGNPOST (while any
        # gate is closed), ONE closing law below. The bank regression of
        # 2026-11-22 proved the signpost is not catalog: skill-gated tools
        # are absent from the array until the skill loads, so the trimmed
        # arm would otherwise advertise the locked surfaces NOWHERE.
        if signpost_required:
            parts.append("")
            parts.append(_SKILL_INDEX_BLOCK)
        parts.append("")
        parts.append(
            "Klipper G-code commands and macro names (e.g. G28, M104, BED_MESH_CALIBRATE, "
            "SET_FAN_SPEED, PRINT_START) are NOT tools — never wrap them in tool blocks."
        )
        return "\n".join(parts)

    parts.append("")
    parts.append("Tools:")
    for name, snippet in _MCP_TOOL_SNIPPETS.items():
        # Lazy gate (registry `gates_tools`): the macro schemas are the
        # biggest fixed cost in the head; they advertise ONLY while their
        # skill is loaded — lock-step with _build_native_tools.
        if name in MACRO_GATED_TOOLS and not macro_skill_active:
            continue
        parts.append(f"- {name}: {snippet}")
    parts.append("")
    parts.append("Specialized tools (use only for specific problems):")
    for name, snippet in _SPECIALIZED_TOOL_SNIPPETS.items():
        parts.append(f"- {name}: {snippet}")
    parts.append("")
    parts.append(
        "- list_hardware: List EVERY section of a hardware class "
        "(type='led'|'fan'|'stepper'|'driver'|'extruder'|"
        "'heater'|'probe'|'accelerometer'|'mcu'|'servo'|"
        "'display'|'filament_sensor'|'endstop'|'macro' — "
        "exactly one of these, or a literal section "
        "type like 'bed_mesh'; any other type fails and lists the "
        "valid ones) from the CURRENT working state, "
        "each with full text + file+line — use before class-wide edits "
        "or advice so nothing is missed (text search misses [dotstar] "
        "or [output_pin led_strips]); no type = summary of everything "
        "present"
    )
    if edit_capable and skill_active:
        parts.append("")
        parts.append("Config edit tools (changes are staged for user review, never saved directly):")
        for name, snippet in _EDIT_TOOL_SNIPPETS.items():
            parts.append(f"- {name}: {snippet}")
    if signpost_required:
        parts.append("")
        parts.append(_SKILL_INDEX_BLOCK)
    parts.append("")
    parts.append(f"- load_skill: {_LOAD_SKILL_SNIPPET}")
    parts.append("")
    parts.append(
        "Klipper G-code commands and macro names (e.g. G28, M104, BED_MESH_CALIBRATE, "
        "SET_FAN_SPEED, PRINT_START) are NOT tools — never wrap them in tool blocks."
    )

    return "\n".join(parts)




# ── Usage roll-up ───────────────────────────────────────────────────────
def _paired_last_usage(usage_events: list) -> tuple:
    """(promptTokens, cachedTokens) of the SAME last usage event.

    The chip renders a PAIR ("cached X% of that request"), so the pair
    must come from one event. Two independent backward scans (the old
    shape) paired a turn-k prompt with a turn-(k-1) cached count whenever
    the final call reported prompt_tokens without its details block — a
    confident, wrong percentage on every reply.
    """
    for event in reversed(usage_events):
        if (isinstance(event.get("promptTokens"), int)
                or isinstance(event.get("cachedTokens"), int)):
            return (
                event.get("promptTokens")
                if isinstance(event.get("promptTokens"), int) else None,
                event.get("cachedTokens")
                if isinstance(event.get("cachedTokens"), int) else None,
            )
    return (None, None)




# ── Edit-request heuristic ──────────────────────────────────────────────
# Drives the edit-prose nudge gate in chat_proxy. Edit requests must
# never be doc/config-injection targets (models regenerate macros lossily
# under extra load — verified 2026-08 on gemma-4-12b/qwen3.5-9b).

_EDIT_VERB_RE = re.compile(
    r"\b(?:change|update|modify|edit|add|remove|delete|fix|create|set|rename|"
    r"enable|disable|tweak|adjust|comment\s*out|calibrat\w*|move|"
    r"raise|lower|increase|decrease)\b",
    re.IGNORECASE,
)


_EDIT_TARGET_RE = re.compile(
    r"\[[^\]]+\]|\bmacros?\b|\bsection\b|\.cfg\b|"
    r"\b(?:max_accel|max_velocity|serial|pin|probe|bed_mesh|kinematics|"
    r"steps_per_mm|rotation_distance|z_offset|nozzle|extruder|heater|fan)\b",
    re.IGNORECASE,
)


# Review fix 2026-09-26: the widened verb set (move/raise/lower/
# increase/decrease) classified pure ADVICE questions as edit requests
# ("Should I increase max_accel to 5000?" -> True), arming the edit-prose
# nudge and ack guard on Q&A turns. The veto targets the ASK-SOMEONE-ELSE
# shape only: info interrogatives (what/how/why...), self-directed asks
# ("should I", "can I", "am I"), and safety/"good idea" asks. Requests
# addressed to the assistant ("Can you change my max_accel to 3000")
# ARE edit commands — the product's own repro flows use that phrasing —
# so "can/could/would you" must NOT be vetoed.
_QUESTION_RE = re.compile(
    r"^\s*(?:who|what|when|where|why|which)\b|"
    r"^\s*how\s+(?:do|does|did|can|could|would|should|is|are|to)\b|"
    r"\b(?:should|could|would|can|may|might|must)\s+(?:i|we)\b|"
    r"\bam\s+i\b|"
    r"\bis\s+it\s+(?:safe|ok|okay|fine|alright|a\s+good\s+idea)\b|"
    r"\bdoes?\s+it\s+matter\b",
    re.IGNORECASE,
)




def _is_edit_request(messages: list[dict]) -> bool:
    """Heuristic: does the latest user message ask for config/macro changes?

    An edit verb AND a config-ish target, and NOT an interrogative-shaped
    advice question (see _QUESTION_RE). Only the LATEST user message
    decides — a follow-up question after an edit must not be gated. Drives
    the edit-prose nudge gate (the doc/config injection fallbacks this
    once gated were deleted in the Phase-5 gate sweep, 2026-09).
    """
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        content = str(msg.get("content", "")).strip()
        if not content:
            continue
        if _QUESTION_RE.search(content):
            return False
        return bool(_EDIT_VERB_RE.search(content) and _EDIT_TARGET_RE.search(content))
    return False




def _no_system_prompt_enabled() -> bool:
    """Experiment gate (env KWC_NO_SYSTEM=1): send NO system content at all.

    No SYSTEM_PROMPT, no tool list, no printer memory, no task anchor — the
    request is just the conversation, exactly like a bare chat UI. Measures
    the model's raw behavior with zero harness interference.
    """
    return os.environ.get("KWC_NO_SYSTEM", "0") != "0"




def _minimal_prompt_enabled() -> bool:
    """Experiment gate (env KWC_MINIMAL_PROMPT=1): send ONLY the tool list.

    The system prompt, printer memory, auto-fill, and task anchor are all
    omitted so the model's raw behavior with tools can be measured without
    the harness prompt engineering getting in the way. Restart the backend
    with the env var set, then run the accuracy harness.
    """
    return os.environ.get("KWC_MINIMAL_PROMPT", "0") != "0"
