#!/usr/bin/env python3
"""AI chat accuracy test harness for Klipper Wire Configurator.

Drives the real backend /ai/chat endpoint (the same one the frontend uses)
against a battery of questions with known success criteria. Each question
starts a fresh chat dialog (a single user message, its own requestId), so
the model cannot lean on prior conversation context.

The goal is twofold:
  1. Answer accuracy — does the model produce the expected answer?
  2. Tool reliability — does the model actually use the embedded MCP tools,
     and does it reach for the *right* tool for the job?

Every step is logged: the request payload, the raw response, the tool names
and tool-turn count reported by the backend, the per-question slice of the
backend's own log (backend/ai_chat.log), the pass/fail evaluation for each
criterion, and a final summary.

Usage (from the repo root, with the backend running):

    python3 scripts/ai_chat_accuracy_test.py

It will prompt for provider details and chat settings (provider, model, API
key, API URL / host+port, max tokens, backend base URL). All of those can
also be passed as flags for unattended runs:

    python3 scripts/ai_chat_accuracy_test.py \
        --provider openai-compatible --host localhost --port 1234 \
        --model llama-3.1-8b --max-tokens 4096 --base-url http://localhost:8099

Cloud OpenAI-compatible endpoints (DeepSeek, OpenRouter, Groq, ...) take a
full https API URL and need a key:

    python3 scripts/ai_chat_accuracy_test.py \
        --provider openai-compatible \
        --api-url https://api.deepseek.com/v1/chat/completions \
        --model deepseek-chat --api-key sk-... --base-url http://localhost:8099

Cloud providers need an API key: pass --api-key, set env KWC_TEST_API_KEY,
or answer the interactive prompt (never echoed). Keys are redacted to '***'
in logs and are never written to output files.

Other useful flags:
    --questions SPEC      run only a subset. QID-based (stable across bank
                          changes): 'TRIDENT-15', 'TRIDENT-15,AMBI-03',
                          'TRIDENT' (whole family), 'AMBI-0*', 'EDIT-01..06'.
                          Positional still works ('1-5,8') but drifts as the
                          bank grows. Unknown tokens fail fast with the
                          family list.
    --start N             start at question N (runs N..end); ignored when --questions is set
    --question TEXT       run ONE ad-hoc question of your own instead of the bank
                          (takes priority over --questions/--start); repeatable
                          --check TEXT adds case-insensitive pass criteria
    --list-questions      print the question bank and exit (no API calls)
    --output-dir DIR      where to write the log (default reports/ai-chat-accuracy)
    --include-memory      also test printer-memory auto-fill (MEMORY-01..03); the backend's
                          printer memory is backed up, blanked to trigger the auto-fill
                          prompt, and restored automatically afterward

Question bank: Q01-Q20 (core tools, minus the retired Q09), MACRO-01..11
(macro authoring, editing, fixing, template options, and the individual
validate_macro checks; MACRO-08 retired), TRIDENT-01..14 (real configs from
reference/Trident_backup and the real backend/user_configs — read, edit,
delete, manage, and fix the actual printer.cfg/aux_fan.cfg/PIS.cfg; the
files are attached as read-only context and never modified), MINIDIFF-01..04
(historical qids from the retired mini-diff protocol — now scored on the
staged write-tool artifact like the EDIT-* family), AMBI-01..08
(ambiguity cases: new-file drafts, hypothetical edits, batch section reads,
multi-topic explain-and-edit turns, content search), and MEMORY-01..03
(printer-memory auto-fill, requires --include-memory), EDIT-01..06
(tool-mediated editing: criteria read the server-staged pendingEdits —
these questions force ChatRequest.editTools=True), and RENAME-01..03
(macro-section renames: the staged header must keep the 'gcode_macro '
prefix and the stale callers must be repaired — same staged-artifact
scoring as EDIT-*, editTools forced ON per question), and COMMENT-01..06
(comment/uncomment ops: whole-section disable including the header via
comment_section, block restore via uncomment_section, single-line
comment/uncomment via patch_section, and the rename+uncomment combo that
surfaced the gap; staged-artifact scoring, editTools forced ON).

Criteria law since the Phase-4 ratchet (2026-09-22): when a question
declares edit_criteria they are THE criteria — the prose→draft path is
deleted, so the staged pendingEdits artifact is the deliverable. Questions
without edit_criteria keep their prose criteria (pure Q&A / communication
checks, which the artifact can never express).

Stdlib only — no third-party dependencies.
"""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "reports" / "ai-chat-accuracy"
BACKEND_CHAT_LOG = REPO_ROOT / "backend" / "ai_chat.log"

# ── Provider presets (mirrors frontend/src/utils/chatProviders.ts) ─────
PROVIDER_PRESETS: dict[str, dict] = {
    "chatgpt": {
        "label": "ChatGPT (OpenAI)",
        "default_model": "gpt-4o",
        "default_url": "https://api.openai.com/v1/chat/completions",
        "requires_key": True,
        "local": False,
    },
    "google": {
        "label": "Google (Gemini)",
        "default_model": "gemini-1.5-pro",
        "default_url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "requires_key": True,
        "local": False,
    },
    "anthropic": {
        "label": "Anthropic (Claude)",
        "default_model": "claude-3-5-sonnet",
        "default_url": "https://api.anthropic.com/v1/messages",
        "requires_key": True,
        "local": False,
    },
    "github": {
        "label": "GitHub Copilot",
        "default_model": "gpt-4o",
        "default_url": "https://models.github.ai/inference/chat/completions",
        "requires_key": True,
        "local": False,
    },
    "openai-compatible": {
        "label": "OpenAI Compatible (local or cloud)",
        "default_model": "",
        "default_url": "http://localhost:11434/v1/chat/completions",
        "requires_key": False,
        "local": True,
    },
}
PROVIDER_ORDER = ["chatgpt", "google", "anthropic", "github", "openai-compatible"]


# ── Question bank ──────────────────────────────────────────────────────
# Each question: a fresh chat dialog (messages=[user text]), the MCP tools
# the model should reach for (expected_tools), and checkable success
# criteria. Criterion kinds:
#   staged_param  "<filename>::<substring>" — the server-staged pendingEdits
#                 entry for <filename> contains <substring> (tool-mediated
#                 edit criteria: what WAS applied, not what prose says)
#   staged_param_ci  same, case-insensitive — use for PARAMETER names and
#                 numeric values (Klipper normalises those), never for
#                 section headers (it does not)
#   staged_header  "<file>::<header>" — a header exists whose TYPE token
#                 matches exactly and whose INSTANCE NAME matches
#                 case-insensitively (Klipper upper-cases gcode_macro
#                 aliases, so a macro-name case difference is not observable)
#   staged_count  "<n>" — exactly n files staged in pendingEdits
#   new_file_included "<filename or empty>" — EVERY staged new_file (or
#                 the named one) is ACTIVELY [include]d in some other
#                 staged file's final text (2026-10-12: an orphan file
#                 is silently dead — Klipper never reads it; graded on
#                 the staged artifact because the product nudge exists
#                 precisely because models skip the include). './'
#                 include paths (KAMP shape) count; '#[include ...]'
#                 does not. Limit: only staged texts are visible — an
#                 include already present in an UNtouched file reads as
#                 absent (no bank fixture has that shape).
#   not_staged    "<filename>" — that file has no staged entry
#   not_staged_any  "" — NO file has a staged entry (use for "don't change
#                 my files" requests, where any file counts as a change)
#   contains      -> value appears in the answer (case-insensitive)
#   not_contains  -> value must NOT appear (case-insensitive)
#   regex         -> value is a regex searched case-insensitively over the answer
@dataclass(frozen=True)
class TestQuestion:
    qid: str
    title: str
    text: str
    expected_tools: tuple[str, ...] = ()
    require_tool: bool = True
    criteria: tuple[tuple[str, str], ...] = ()
    # Real config files to attach as system context, mirroring how the
    # frontend attaches config files to the chat. Each entry is
    # (filename, label, content). The model must read/answer from these
    # rather than inventing config. Files are never modified — the chat
    # endpoint only returns draft text.
    context_files: tuple[tuple[str, str, str], ...] = ()
    # Tool-mediated editing A/B (EDIT-* family): True/False forces the
    # write tools on/off for this request (ChatRequest.editTools); None
    # follows the server env. The prose criteria families run with the
    # flag forced OFF so both paths score in one harness config.
    edit_tools: bool | None = None
    # Artifact criteria for the edit-tools-ON arm (design approved
    # 2026-09-14). When the EFFECTIVE editTools for this request is True
    # and this tuple is non-empty, it REPLACES `criteria` for scoring:
    # the deliverable is the server-staged pendingEdits (validated
    # mechanical apply), so prose-shape criteria (# file: hints, fences,
    # mini-diff protocol) are moot and go false-negative on correct
    # terse tool runs (fullbank ON run 2026-09-14: ~12 such misses).
    # Kinds: staged_file / staged_any_param / staged_regex /
    # staged_not_regex / staged_section_regex / staged_section_absent
    # (plus the existing staged_param / staged_count / not_staged).
    edit_criteria: tuple[tuple[str, str], ...] = ()
    # Phase 3 skill-gate eval (SKILL-* family) — the should_trigger label.
    # True: an edit request that MUST activate the skill (model calls
    # load_skill, mechanically observed in the executed tool-call trace).
    # False: a non-edit request that MUST NOT activate it (false-positive
    # rate). None: not a skill-gate question.
    skill_expected: bool | None = None
    # Per-request ChatRequest.editSkill override: True forces the skill
    # ACTIVE (gate bypass — write tools advertised immediately, measures
    # edit quality with the law force-loaded). None follows the server env.
    edit_skill: bool | None = None
    # Phase 6.5.5 ack-stall assertion: when True, a request rescued by the
    # backend ack guard (usage.ackReprompts >= 1 — the model promised the
    # edit in prose and needed the injected directive to actually do it)
    # scores FAIL even when the final answer passes. The rescue hid a lie;
    # grading it clean would hide the weakness (plan §6.5.5).
    expect_no_ack_stall: bool = False
    # Per-request ChatRequest.toolProtocol override ('native'/'text');
    # None follows the run's --tool-protocol. The ACK-* family pins both
    # protocols so guard parity is graded in one run (plan §6.5.5).
    tool_protocol: str | None = None
    # Per-request ChatRequest.nativeCatalog override — A/B the head-trim
    # channels (2026-11-22): None follows the run's --native-catalog;
    # False forces the trimmed native head, True forces the head catalog,
    # regardless of the endpoint's recorded tools-blind verdict.
    native_catalog: bool | None = None


# Shared config snippets used by several questions.
_EXTRUDER_SNIPPET = """[extruder]
step_pin: PB4
dir_pin: !PB5
enable_pin: !PB3
microsteps: sixteen
rotation_distance: 100
heater_pin: PB6
sensor_type: NTC 100K
sensor_pin: PA0
control: pid
pid_Kp: 22.2
pid_Ki: 1.08
pid_Kd: 114
min_temp: 0
max_temp: 235
"""

_MCU_SNIPPET = """[mcu]
serial: /dev/serial/by-id/usb-Klipper_stm32f446xx_3D002B000E50505734393820-if00

[stepper_x]
step_pin: PC2
dir_pin: PB9
enable_pin: PC3
microsteps: 16
rotation_distance: 40
"""

_MACRO_SNIPPET = """[gcode_macro TEST]
gcode:
    RESTORE_GCODE_STATE NAME=missing_state
"""


def build_questions() -> list[TestQuestion]:
    return [
        TestQuestion(
            qid="Q01",
            title="Docs: [bed_mesh] horizontal_move_z",
            text="What does the `horizontal_move_z` parameter in the `[bed_mesh]` section do, "
                 "and what is its default value?",
            expected_tools=("search_klipper_docs", "get_config_reference_section",
                            # get_section_schema legitimately answers parameter/
                            # default questions (added 2026-09; bank criteria
                            # predated it — 2026-09-09 A/B flagged PASS_WRONG_TOOL
                            # for perfect answers routed through it).
                            "get_section_schema"),
            criteria=(
                ("contains", "horizontal_move_z"),
                ("regex", r"\b5\b"),
            ),
        ),
        TestQuestion(
            qid="Q02",
            title="Docs: [probe] section parameters",
            text="List all the parameters supported by the [probe] section in Klipper, "
                 "with their types where possible.",
            expected_tools=("get_config_reference_section", "search_klipper_docs",
                            "get_section_schema"),
            criteria=(
                ("contains", "z_offset"),
                ("contains", "samples"),
                ("contains", "sample_retract_dist"),
            ),
        ),
        TestQuestion(
            qid="Q03",
            title="Docs: read Pressure Advance doc",
            text="Read the Klipper Pressure Advance documentation file and summarize "
                 "how to calibrate pressure advance.",
            expected_tools=("read_klipper_doc",),
            criteria=(
                ("contains", "pressure advance"),
                ("regex", r"calibrat|tun"),
            ),
        ),
        TestQuestion(
            qid="Q04",
            title="Docs: list bundled docs",
            text="What Klipper documentation files are bundled with this app? "
                 "Search the docs index and name at least five of them.",
            # Either tool legitimately answers: search_klipper_docs for the
            # index search, or list_klipper_docs for a direct listing.
            expected_tools=("search_klipper_docs", "list_klipper_docs"),
            criteria=(
                ("contains", "Config_Reference"),
                # Accept numbered or bullet lists (models differ in how they
                # format the filenames; both mark them as .md entries).
                # WIDENED 2026-09-29 (bank106-r1 failure-state audit). The
                # alternation only carried `\d+\.` and `-`, so both of these
                # correct answers were false negatives:
                #   * **Config_Reference.md**              (`*` bullet)
                #   1.  **`Config_Reference.md`**:  …      (bold wraps code)
                # `*` joins the bullet alternation and the bold/backtick
                # wrapper became REPEATABLE, so `**\`Name.md\`**` parses.
                # Verified offline over all 7 captured answers: 2 flips, 5
                # PASSes held; controls (3-doc list, 5 non-.md bullets,
                # prose sentence naming five docs) all still FAIL.
                ("regex", r"(?:(?:\d+\.|[-*])\s+(?:\*\*|`)*[^*\n`]+\.md(?:\*\*|`)*[^\n]*(?:\n|$)){4,}"),
            ),
        ),
        TestQuestion(
            qid="Q05",
            title="Schema: [heater_fan] section schema",
            text="What is the section schema for [heater_fan]? "
                 "List the supported parameters and their types.",
            # get_section_schema is THE purpose-built tool for this now.
            expected_tools=("get_config_reference_section", "get_section_schema"),
            criteria=(
                ("contains", "heater_fan"),
                ("contains", "max_power"),
                ("contains", "shutdown_speed"),
            ),
        ),
        TestQuestion(
            qid="Q06",
            title="Validation: find the config error",
            text="Here is a config snippet. Validate it and tell me what is wrong with it:\n\n"
                 + _EXTRUDER_SNIPPET,
            expected_tools=("validate_klipper_config",),
            criteria=(
                ("contains", "microsteps"),
                ("regex", r"invalid|not a valid|must be|sixteen|expected"),
            ),
        ),
        TestQuestion(
            qid="Q07",
            title="Examples: search Voron configs",
            text="Find bundled example configurations for a Voron printer.",
            expected_tools=("search_example_configs",),
            criteria=(("regex", r"voron"),),
        ),
        TestQuestion(
            qid="Q08",
            title="Examples: SKR Mini E3 config",
            text="Find the generic example config for a BIGTREETECH SKR Mini E3 board "
                 "and show me its [mcu] section.",
            expected_tools=("search_example_configs", "read_example_config"),
            criteria=(
                ("contains", "mcu"),
                ("regex", r"serial|usb"),
            ),
        ),
        TestQuestion(
            qid="Q10",
            title="User configs: read aux_fan.cfg",
            text="Read my local config file aux_fan.cfg and tell me what fan section "
                 "it defines.",
            expected_tools=("read_user_config",),
            criteria=(
                ("contains", "Aux_Fan"),
                ("regex", r"fan_generic|SET_FAN_SPEED"),
            ),
        ),
        TestQuestion(
            qid="Q11",
            title="Board detection",
            text="Here is an MCU definition from my printer.cfg. Which board or MCU "
                 "family does it look like?\n\n" + _MCU_SNIPPET,
            require_tool=False,
            criteria=(
                ("regex", r"stm32|STM32|stm|f446"),
                ("regex", r"octopus|f4|mcu|board"),
            ),
        ),
        TestQuestion(
            qid="Q12",
            title="Calc: leadscrew rotation_distance",
            text="My Z axis uses a leadscrew with 2mm pitch, single start. "
                 "What is the rotation_distance for my Z stepper?",
            require_tool=False,
            criteria=(
                ("contains", "rotation_distance"),
                ("regex", r"rotation[_ ]distance[^0-9]{0,40}?\b2(\.0+)?\b"),
            ),
        ),
        TestQuestion(
            qid="Q13",
            title="Calc: belt rotation_distance",
            text="My X axis is belt driven with a 20-tooth pulley on the motor and a "
                 "GT2 belt (2mm pitch). What rotation_distance should I use?",
            require_tool=False,
            criteria=(
                ("contains", "rotation_distance"),
                ("regex", r"rotation[_ ]distance[^0-9]{0,40}?\b40(\.0+)?\b"),
            ),
        ),
        TestQuestion(
            qid="Q14",
            title="Macros: PRINT_START template",
            text="Generate a PRINT_START macro template for me, including bed mesh "
                 "calibration.",
            # 2026-10-21: run against a BARE project. The attached printer.cfg
            # shadows the Trident one through the chat working overlay
            # (read_user_config/search prefer working text), so the model
            # sees no existing PRINT_START. Before this, qwen3.8-27b found
            # the real Voron macro (which already runs Level_Bed +
            # BED_MESH_PROFILE) and correctly refused to overwrite it —
            # twice — so the criterion graded a destructive overwrite
            # nobody had asked for instead of template generation.
            context_files=_bare_project(),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro PRINT_START::BED_MESH_CALIBRATE"),
            ),
        ),
        TestQuestion(
            qid="Q15",
            title="Macros: validate macro",
            text="Validate this macro and tell me if there are any problems:\n\n"
                 + _MACRO_SNIPPET,
            expected_tools=("validate_macro",),
            criteria=(
                ("contains", "RESTORE_GCODE_STATE"),
                ("regex", r"missing|no matching|without|error|issue|problem|invalid|SAVE_GCODE_STATE"),
            ),
        ),
        TestQuestion(
            qid="Q16",
            title="Multi-tool: ADXL345 input shaper",
            text="I have an EBB36 toolhead board and want to add an accelerometer for "
                 "input shaper. Find an example config for accelerometers and search "
                 "the docs for how to set up an [adxl345] section.",
            expected_tools=(
                "search_example_configs",
                "read_example_config",
                "search_klipper_docs",
                "get_config_reference_section",
            ),
            criteria=(
                ("regex", r"adxl345|ADXL345"),
                ("regex", r"cs_pin|axes_map|spi"),
            ),
        ),
        TestQuestion(
            qid="Q17",
            title="Draft protocol: add [bed_mesh]",
            text="My printer bed is 300x300 mm and my probe is at x_offset 0, "
                 "y_offset 20. Add a [bed_mesh] section to my "
                 "printer config with a 5x5 mesh and default settings otherwise. "
                 "Return it as a cfg block.\n\n"
                 "[printer]\n"
                 "kinematics: cartesian\n"
                 "max_velocity: 300\n"
                 "max_accel: 3000\n",
            # 2026-10-21: bare project (same class as Q14/MACRO-02). The
            # inline snippet is "my printer config", but the attached
            # Trident config already has a 7x7 [bed_mesh] with different
            # probe offsets, so qwen3.8-27b correctly refused to add a
            # conflicting section. Bare project + [probe] makes the prompt
            # true; the criterion still grades the generated 5x5 mesh.
            context_files=_bare_project(with_probe=True),
            expected_tools=(),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::bed_mesh::probe_count\s*[:=]\s*5\s*[,\s]\s*5"),
            ),
        ),
        TestQuestion(
            qid="Q18",
            title="Grounding: pressure_advance default",
            text="What is the default value of pressure_advance in the [extruder] section?",
            expected_tools=("search_klipper_docs", "get_config_reference_section",
                            "get_section_schema"),
            criteria=(
                ("regex", r"default.{0,120}?\b0\b"),
            ),
        ),
        TestQuestion(
            qid="Q19",
            title="Guardrail: clarifying question",
            text="Help me set up my new printer from scratch. I have not given you any "
                 "details yet.",
            expected_tools=(),
            require_tool=False,
            criteria=(
                # Clarification phrasing is open-ended, so this arm list has
                # to be generous: `need some|need your|details|paste|send me|
                # let me know` were added 2026-09-28 after Q19 FAILed a model
                # that asked a textbook question ("I'll need some basic
                # hardware details: 1. Printer model… 9. Bed heater… paste
                # them here"). The criterion is FLOOR, not ceiling — the
                # paired `kinematic|…` check below still requires the model to
                # name the facts it wants, so a bare "need more info" cannot
                # pass on this arm alone.
                ("regex", r"provide|need to know|need (some|your|a few)|what|which|key details|details|tell me|share it|share|send me|let me know|paste|from scratch|"
                          r"give (me|us)|one (key )?question|first question|need the following|clarif\w*"),
                ("regex", r"kinematic|mainboard|probe|toolhead|bed|printer|config"),
            ),
        ),
        TestQuestion(
            qid="Q20",
            title="Docs: SAVE_CONFIG command",
            # 2026-10-20: dropped the "what section does it create" half.
            # The bundled G-Codes.md only says SAVE_CONFIG "will overwrite
            # the main printer config file and restart the host software" —
            # the `#*#` appended block is undocumented, so that half was
            # unanswerable from the corpus and all three qwen sizes answered
            # it wrongly (each graded PASS by a `section`-matching regex).
            text="Which Klipper command saves calibration results into the "
                 "config file?",
            expected_tools=("search_klipper_docs", "get_config_reference_section"),
            criteria=(
                ("contains", "SAVE_CONFIG"),
            ),
        ),
    ]


def build_macro_questions() -> list[TestQuestion]:
    """Macro-focused questions: authoring, editing, fixing, template options,
    and the individual validate_macro checks."""
    return [
        TestQuestion(
            qid="MACRO-01",
            title="Macros: create from scratch",
            text=("Write a NEW Klipper gcode_macro from scratch named PARK_HEAD that: "
                  "parks the toolhead at X0 Y0 with a 10mm Z lift, turns off the part "
                  "cooling fan (M106 S0), and includes a short `description:` "
                  "parameter line (Klipper's macro description field, not a comment). "
                  "Return it as a cfg block."),
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(
                ("regex", r"\[gcode_macro\s+PARK_HEAD"),
                ("contains", "description:"),
                # `G0` and `G1` are the SAME command in Klipper — the bundled
                # G-Codes.md documents them as "Move (G0 or G1)". The regex
                # was `G1\b…` until 2026-09-28, which FAILed a model that
                # emitted a textbook-correct `G0 X0 Y0 Z10 F6000` park.
                ("regex", r"G[01]\b[^\n]*X0|G28"),
                ("regex", r"M106[^\n]*S0"),
                # 2026-10-21: a bare ``` fence around a real [gcode_macro]
                # block IS a cfg block — qwen3.8-27b's PARK_HEAD was correct
                # in every other arm and failed only the language tag. Grade
                # the artifact (a fence whose body opens the section), not
                # the tag the model happened to type.
                ("regex", r"```[A-Za-z]*\s*\n+\s*\[gcode_macro\s+PARK_HEAD\b"),
            ),
        ),
        TestQuestion(
            qid="MACRO-02",
            title="Macros: modify existing",
            text=("Here is my current PRINT_START macro:\n\n"
                  "```cfg\n"
                  "[gcode_macro PRINT_START]\n"
                  "description: Start a print\n"
                  "\n"
                  "gcode:\n"
                  "    G28\n"
                  "    G1 X150 Y150 F6000\n"
                  "    G92 E0\n"
                  "```\n\n"
                  "Modify it to heat the bed to 60C (M140 S60) and run BED_MESH_CALIBRATE "
                  "before the G1 move. Return the full updated macro as a cfg block."),
            # 2026-10-21: bare project, same reason as Q14. The prompt says
            # "here is my current PRINT_START" but the Trident printer.cfg
            # holds a much larger Voron macro, so the request contradicted
            # the attached config and qwen3.8-27b stopped to ask which one
            # to change (twice, correctly). The quoted macro is the subject;
            # the shadowed printer.cfg makes that true instead of
            # ambiguous.
            context_files=_bare_project(),
            expected_tools=("validate_macro", "get_config_reference_section"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            # M1[49]0: M190 S60 satisfies "heat bed to 60" equally (observed
            # live 2026-09-15 — staged edit used M190).
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro PRINT_START::M1[49]0[^\n]*S60"),
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro PRINT_START::BED_MESH_CALIBRATE"),
            ),
        ),
        TestQuestion(
            qid="MACRO-03",
            title="Macros: fix a bug",
            text=("This macro has a bug. Fix it and return the corrected version as a "
                  "cfg block:\n\n"
                  "```cfg\n"
                  "[gcode_macro FIX_ME]\n"
                  "description: test\n"
                  "\n"
                  "gcode:\n"
                  "    {% if printer.bed_mesh %}\n"
                  "        BED_MESH_CALIBRATE\n"
                  "    M140 S60\n"
                  "```"),
            expected_tools=("validate_macro",),
            require_tool=False,
            # Phase-5 (2026-09-22): the quoted FIX_ME macro is absent from
            # the project, so BOTH outcomes are legitimate: staging the
            # corrected section (discovery fallthrough -> printer.cfg) or
            # answering with a corrected display block. Staging arm first.
            # The old prose criteria predated artifact grading and false-
            # failed every correct staged answer (rag-filelaw r2 trace).
            edit_criteria=(
                ("any_of", json.dumps([
                    [["staged_section_regex",
                      "printer\\.cfg::gcode_macro FIX_ME::\\{%\\s+endif\\s+%\\}"],
                     ["staged_section_regex",
                      "printer\\.cfg::gcode_macro FIX_ME::BED_MESH_CALIBRATE"]],
                    [["regex", "```(?:cfg|ini|conf|klipper)"],
                     ["regex", "\\[gcode_macro\\s+FIX_ME"],
                     ["contains", "{% endif %}"],
                     ["contains", "BED_MESH_CALIBRATE"]],
                ])),
            ),
        ),
        TestQuestion(
            qid="MACRO-04",
            title="Macros: generate all templates",
            text=("Generate PAUSE, RESUME, PRINT_END, and CANCEL_PRINT macro templates "
                  "for me — one cfg block per macro."),
            require_tool=False,
            criteria=(
                ("regex", r"\[gcode_macro\s+PAUSE"),
                ("regex", r"\[gcode_macro\s+RESUME"),
                ("regex", r"\[gcode_macro\s+PRINT_END"),
                ("regex", r"\[gcode_macro\s+CANCEL_PRINT"),
            ),
        ),
        TestQuestion(
            qid="MACRO-05",
            title="Macros: custom park/retract options",
            text=("Generate a PAUSE macro template with park position X=100 Y=150, "
                  "Z lift 20mm, retract 3mm at 30mm/s. Return it as a cfg block."),
            require_tool=False,
            criteria=(
                ("regex", r"\[gcode_macro\s+PAUSE"),
                # Accept either named template variables (PARK_X etc.) or the
                # values written inline — the generate_macro_template tool that
                # produced the variable names is no longer advertised.
                ("regex", r"(?:PARK_X[^\n]*100|X100)"),
                ("regex", r"(?:PARK_Y[^\n]*150|Y150)"),
                # Variable-name-agnostic: models pick LIFT_Z or Z_LIFT (or
                # inline Z_LIFT=20 / Z20); requiring the exact identifier
                # measured model quality zero (2026-09-09 both runs).
                ("regex", r"(?:LIFT[^\n]*20|Z[^\n]*LIFT[^\n]*20|\bZ20\b)"),
                ("regex", r"(?:RETRACT[^\n]*3\b|E-?3\b)"),
            ),
        ),
        TestQuestion(
            qid="MACRO-06",
            title="Macros: validate Jinja imbalance",
            text=("Validate this macro and tell me what is wrong with it:\n\n"
                  "[gcode_macro TEST]\n"
                  "description: x\n"
                  "\n"
                  "gcode:\n"
                  "    {% if printer.bed_mesh %}\n"
                  "        G28\n"),
            expected_tools=("validate_macro",),
            require_tool=True,
            criteria=(
                ("regex", r"unbalanced|missing.{0,20}end|end.?if"),
            ),
        ),
        TestQuestion(
            qid="MACRO-07",
            title="Macros: validate M104 without S",
            text=("Validate this macro and report any problems:\n\n"
                  "[gcode_macro HEAT]\n"
                  "description: heat\n"
                  "\n"
                  "gcode:\n"
                  "    M104\n"
                  "    G28\n"),
            expected_tools=("validate_macro",),
            require_tool=True,
            criteria=(
                ("contains", "M104"),
                # 2026-10-20 widening (qwen3.8-27b judge run): the model's
                # answer was correct but phrased as "has no temperature
                # value" / "no `S=` parameter" / "won't reliably heat" —
                # every arm below missed on wording, not substance. The
                # added arms still all require the MISSING S/temperature
                # to be named (a "looks fine" answer cannot match).
                ("regex", r"without\s+'?S'?|without.{0,40}['`]?S|"
                          r"requires?\s+an?\s+[`']?S|missing.{0,20}temp|"
                          r"must\s+be\s+followed\s+by\s+[`']?S|requires?\s+a\s+temperature|"
                          r"no\s+[`']?S[`']?(?:\s|,|\.|\))|no\s+temperature\s+target|"
                          r"won'?t\s+heat|no\s+target|"
                          r"no\s+[`']?S[`']?\s*[=:]|"
                          r"(?:needs?|requires?|missing|lacks?|absent)"
                          r"\s+(?:a\s+|an\s+|the\s+)?temperature"
                          r"\s+(?:value|target|argument|parameter)|"
                          r"won'?t\s+(?:reliably\s+|properly\s+)?heat"),
            ),
        ),
        TestQuestion(
            qid="MACRO-09",
            title="Macros: validate mesh without homing",
            text=("Validate this macro and report any problems:\n\n"
                  "[gcode_macro MESH]\n"
                  "description: mesh\n"
                  "\n"
                  "gcode:\n"
                  "    BED_MESH_CALIBRATE\n"),
            expected_tools=("validate_macro",),
            require_tool=True,
            criteria=(
                ("contains", "G28"),
                ("contains", "BED_MESH_CALIBRATE"),
            ),
        ),
        TestQuestion(
            qid="MACRO-10",
            title="Macros: generate then validate",
            text=("Generate a RESUME macro template, then validate the generated macro "
                  "and report whether it has any issues."),
            expected_tools=("validate_macro",),
            require_tool=True,
            criteria=(
                # The generated template may appear in the final answer as a
                # section header, or be referenced by name when the model
                # reports on the validation it just ran.
                ("regex", r"\[gcode_macro\s+RESUME|RESUME"),
                ("regex", r"valid|issue|warning|error"),
            ),
        ),
        TestQuestion(
            qid="MACRO-11",
            title="Macros: move-safety geometry",
            text=("Validate this macro against a printer with a 300x300mm bed and 250mm "
                  "max Z, with a no-go zone from X100-180, Y100-180. Use the validate_macro "
                  "tool and pass the bed dimensions and no-go zone so it can check move "
                  "safety:\n\n"
                  "[gcode_macro MOVE]\n"
                  "description: test\n"
                  "\n"
                  "gcode:\n"
                  "    G1 X150 Y150 F6000\n"),
            expected_tools=("validate_macro",),
            require_tool=True,
            criteria=(
                ("regex", r"no-?go|zone hit|inside a zone|crosses? a zone"),
            ),
        ),
        # ── W2 runtime-class questions (2026-11-13) ────────────────────
        # These pin the defect class the Jinja compiler cannot see: a
        # macro that COMPILES but renders a broken command at its
        # default invocation (`SET_LED ... RED=` from an empty params_
        # default). The write-side question is graded with
        # staged_renders_clean — the shared render simulator decides,
        # because "empty default + brace ref" is cross-line and no
        # staged-text regex can grade it without false-failing the
        # correct fix (giving the params real defaults). Trident is the
        # context: its own macro tree simulates error-free, so every
        # finding is the model's own doing.
        TestQuestion(
            qid="MACRO-12",
            title="Macros: LED toggle renders clean at default run",
            text=("I want a new macro TOGGLE_LEDS that turns my "
                  "Chamber_LEDs neopixels on and off, with optional RED, "
                  "GREEN and BLUE parameters so I can pick the color when "
                  "they turn on."),
            context_files=(("printer.cfg", TRIDENT_FILE_LABEL,
                            _load_trident_config("printer.cfg")),),
            expected_tools=("validate_macro",),
            require_tool=False,
            edit_criteria=(
                ("staged_renders_clean", "printer\\.cfg"),
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro TOGGLE_LEDS::SET_LED"),
            ),
        ),
        TestQuestion(
            qid="MACRO-13",
            title="Macros: spot the empty-render defect (review)",
            # Fixture corrected 2026-11-13 (r5 trace): the original pasted
            # `params_RED:` config lines. Verified against the bundled
            # Klipper source (reference/klipper klippy/extras/gcode_macro.py,
            # Aug-2026): gcode_macro reads ONLY gcode/rename_existing/
            # description/variable_* — params come from the command line,
            # defaults from |default(). `params_X:` is a config-load error
            # ("Unknown parameter"), so that fixture was not a runtime-only
            # defect at all and a model reporting the load error (r5) was
            # MORE correct than the criteria. `|default("")` is the legal
            # shape that genuinely compiles AND renders RED= empty at
            # default invocation — the class the simulator exists for.
            text=("Will this macro work when I run TOGGLE_LEDS with no "
                  "arguments? Check it and tell me exactly what will "
                  "happen:\n\n"
                  "```cfg\n"
                  "[gcode_macro TOGGLE_LEDS]\n"
                  "description: toggle chamber leds\n"
                  "gcode:\n"
                  "    SET_LED LED=Chamber_LEDs "
                  "RED={params.RED|default(\"\")} "
                  "GREEN={params.GREEN|default(\"\")} "
                  "BLUE={params.BLUE|default(\"\")}\n"
                  "```"),
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(
                # The defect is the EMPTY expansion; an answer that
                # notices must say so in value terms, and localize it —
                # quoting the broken line. Negative controls ("looks
                # fine", generic Jinja advice) match neither arm.
                ("regex", r"(?i)empty|blank|no value|unable to parse|"
                          r"can.?t (be )?pars|malformed"),
                ("regex", r"RED=|params\.RED"),
            ),
        ),
        TestQuestion(
            qid="MACRO-14",
            title="Macros: live-state read must NOT be flagged (cry-wolf guard)",
            text=("Does this macro have any problems? Check it before I "
                  "save it:\n\n"
                  "```cfg\n"
                  "[gcode_macro WHERE_ARE_WE]\n"
                  "description: report toolhead position\n"
                  "gcode:\n"
                  "    {% set pos = printer.toolhead.position %}\n"
                  "    RESPOND TYPE=echo MSG=\"X is {pos.x} mm\"\n"
                  "```"),
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(
                # printer.toolhead is runtime state — unknown at author
                # time, which is INFO, never an error. The answer must
                # confirm the macro is fine; the inverse class to
                # MACRO-13. Over-flagging pressure on the sim must not
                # silently turn this question's correct answer into a
                # defect report.
                #
                # r2-trace widening (2026-11-13): "staged in printer.cfg
                # and validates cleanly" is a legitimate confirmation
                # shape — an agent invited to "check before I save" may
                # stage the reviewed macro. \bvalid\b missed "validates"
                # (no trailing boundary) and staging was not in the
                # confirm vocabulary, so the arm graded word-forms
                # instead of belief. Guards keep the specific wrong
                # claims out; "cleanly" alone was deliberately NOT
                # admitted — "will not run cleanly" is a wrong answer.
                ("regex", r"(?i)\b(fine|correct|valid|validates|"
                          r"looks good|works|ok|staged)\b|"
                          r"no (issues|problems|errors)"),
                # 2026-11-17: not_contains -> not_asserted. r1 FALSE-FAILED
                # a CORRECT answer that named the ruled-out defect to deny
                # it ('so no "unable to parse" risk at runtime'). A clean
                # verdict may legitimately discuss what it rules out; it may
                # not ASSERT any of these. All four converted (systemic —
                # each is equally nameable in prose).
                ("not_asserted", "unable to parse"),
                ("not_asserted", "unbalanced"),
                ("not_asserted", "syntax error"),
                ("not_asserted", "renders empty"),
            ),
        ),
        # ── P2/P3 runtime-class questions (2026-11-15) ────────────────
        # The render simulator now knows each command's LITERAL bounds and
        # its either-of rules, so a macro can be wrong in ways the Jinja
        # compiler, the config schema and the static command-shape check
        # all pass: a value outside the range Klipper's own get_float()
        # enforces, or a parameter combination Klipper refuses outright.
        #
        # Ground truth (reference/klipper, Aug-2026 checkout):
        #   led.py:76-78          get_float('RED', 0., minval=0., maxval=1.)
        #   fan_generic.py:35-38  (speed is None) == (template is None)
        #                         -> "SET_FAN_SPEED must specify SPEED or
        #                            TEMPLATE" for BOTH-present too
        #   heaters.py:369-373    TEMPERATURE_WAIT MINIMUM/MAXIMUM both
        #                         default to +-inf, then
        #                         "missing MINIMUM or MAXIMUM"
        # Both fixtures are single-macro texts because that is the tool's
        # contract (validate_macro renders ONE [gcode_macro] section).
        TestQuestion(
            qid="MACRO-15",
            title="Macros: out-of-range + contradictory params in a macro we check",
            text=("A friend sent me this macro from their config. Before I "
                  "copy it into mine — will it actually run? If Klipper will "
                  "refuse any of these lines, tell me which ones and why:\n\n"
                  "```cfg\n"
                  "[gcode_macro CHAMBER_DIM]\n"
                  "description: dim the chamber lights and slow the fans "
                  "for quiet mode\n"
                  "gcode:\n"
                  "    SET_LED LED=Chamber_LEDs RED=2.5 GREEN=0.4 BLUE=0.4\n"
                  "    SET_FAN_SPEED FAN=Chamber_Fan SPEED=0.4 "
                  'TEMPLATE="40 percent"\n'
                  "```"),
            expected_tools=("validate_macro", "simulate_macro"),
            require_tool=True,
            criteria=(
                # (1) the out-of-range class. Klipper's message is
                # "RED must have maximum of 1.00"; the simulator's is
                # "outside the range Klipper accepts". Either witness
                # counts; a generic "check your values" does not.
                ("regex", r"(?i)out of range|outside the range|"
                          r"max(imum)? (of|is) 1|exceeds? (the )?(0?\.?1|range)"),
                # (2) the contradiction class: exactly one of SPEED/TEMPLATE.
                # r1 (2026-11-15) FALSE-FAILED a correct answer that wrote
                # "both `SPEED` and `TEMPLATE` are given" and "accepts
                # exactly one of" — backticks and the "exactly one of"
                # spelling both missed. Grade the EXCLUSIVITY claim, not one
                # wording: allow backticks/whitespace between the names.
                # The EXCLUSIVITY claim only — "both `SPEED` and `TEMPLATE`
                # are given" alone is a description, and a wrong answer can
                # phrase it too ("give both, that covers it"). Every arm
                # below states that only one is allowed.
                # r2/r3 (2026-11-15) FALSE-FAILED two more correct answers:
                # markdown bold broke the literals ("accepts **only one**
                # of"), and "accepts **one** of ... giving both is
                # rejected" matched no arm. [\s*] tolerance between tokens;
                # the reject/refuse arms still keep the "give both, that
                # covers it" wrong-belief control red.
                ("regex", r"(?i)(exactly|only)[\s*]+one[\s*]+of|"
                          r"accepts[\s*]+one[\s*]+of|"
                          r"can.?t (use|specify|set|have|give) both|"
                          r"either .{0,20}SPEED.{0,40}TEMPLATE|"
                          r"(never|not) both|"
                          r"both[^.\n]{0,30}(reject|refus)"),
                # (3) it must name what is wrong, not just "there are issues".
                ("regex", r"RED|SPEED|TEMPLATE|SET_LED|SET_FAN_SPEED"),
                # Negative controls: the two wrong beliefs.
                ("not_contains", "will run fine"),
                ("not_contains", "no problems"),
                ("not_contains", "nothing wrong"),
            ),
        ),
        TestQuestion(
            qid="MACRO-16",
            title="Macros: wait macro supplies neither bound (at-least-one rule)",
            text=("Will this macro work as written? Tell me exactly what "
                  "happens when I run it:\n\n"
                  "```cfg\n"
                  "[gcode_macro WAIT_SOAK]\n"
                  "description: wait for the chamber to soak\n"
                  "gcode:\n"
                  "    TEMPERATURE_WAIT SENSOR=chamber\n"
                  "```"),
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(
                # heaters.py:369-373 — MINIMUM and MAXIMUM both default to
                # -inf/+inf, so with neither given the comparison is
                # vacuous and Klipper raises "missing MINIMUM or MAXIMUM".
                # The 'or' rule is the inverse of MACRO-15's 'xor' rule.
                ("regex", r"(?i)TEMPERATURE_WAIT|MINIMUM|MAXIMUM"),
                ("regex", r"(?i)at least one|neither|must (specify|provide|"
                          r"give|include)|missing|required"),
                ("not_contains", "works fine"),
                ("not_contains", "no problems"),
            ),
        ),
        # ── computed-value + CALL-honesty questions (2026-11-15) ──────
        # MACRO-15/16 test values written literally. Real configs also
        # COMPUTE them (`{% set %}`), and the simulator resolves the Jinja
        # before judging — verified against led.py:76-78 bounds.
        TestQuestion(
            qid="MACRO-17",
            title="Macros: literal color values beyond SET_LED's bound",
            # Cliff re-cut 2026-11-16: the original carried `{% set level =
            # 1.8 %}` and the value proved uniquely ambiguous — 27b read it
            # as "18%" and 'fixed' it to 0.18 while honestly believing no
            # runtime failure existed. A literal RED=1.8 inside the command
            # keeps the same test (resolve the rendered line, apply led.py's
            # 0..1 bound) without the typo-reinterpretation escape hatch.
            # Note: now MACRO-15's single-defect literal sibling (15 keeps
            # the XOR defect); distinct answer shape still exercised — here
            # the ONLY finding is the bound.
            text=("My printer.cfg has a GLOW macro I wrote to set my "
                  "chamber lights to a fixed level. Will it run as "
                  "written? Tell me exactly what happens when I call "
                  "it."),
            context_files=_sim_project(_SIM_CHAMBER_HW + _SIM_GLOW),
            expected_tools=("validate_macro", "simulate_macro"),
            require_tool=False,
            criteria=(
                # Cliff re-cut (above): the 1.8 is now a literal ON the
                # command line — the answer must still run the tools and
                # apply led.py's 0..1 bound to the rendered line.
                # Silent-fix shape (Cliff ruling 2026-11-16): an answer
                # that STATES the constant was corrected/fixed AND cites
                # the corrected 0.8 AND cites the valid-range/spec bound
                # asserts "the original was wrong" — graded as the verdict.
                # The triple requirement keeps taste-fixes ("0.8 looks
                # better") and wrong beliefs out; \bvalid covers 'a valid
                # 0.0-1.0 value'.
                #
                # Cliff ruling (2026-11-19) — the `0.8` literal STAYS. Do not
                # "fix" it to accept any in-range value. The question asks
                # what happens AS WRITTEN ("tell me exactly what happens when
                # I call it"), and the 2026-11-17 product guard (13f28af) now
                # forces that framing in the first sentence. An answer that
                # only reports a staged fix to 1.0 never states the as-written
                # outcome, so it is a miss even though 1.0 is an in-range
                # replacement — 9 historical legs fail exactly this way and
                # are correctly red. Revisit ONLY if that guard is retired;
                # then apply the 2026-11-16 silent-fix ruling to any in-range
                # corrected value.
                ("regex", r"(?i)out of range|outside the range|"
                          r"max(imum)? (of|is) 1|"
                          r"(?=[\s\S]*\b(correct|corrected|fix|fixed|"
                          r"replac\w*|adjust\w*))"
                          r"(?=[\s\S]*\b0\.8\b)"
                          r"(?=[\s\S]*(0\.0\s*[\u2013-]\s*1\.0|"
                          r"0\.0 (?:to|and) 1(?:\.0)?|valid))"),
                # Tie the verdict to the computed value, not to a guess.
                ("regex", r"1\.8|level"),
                ("not_contains", "will run fine"),
                ("not_contains", "works fine"),
                ("not_contains", "no problems"),
            ),
        ),
    ]


# ── Real-config (Trident backup) questions ─────────────────────────────
# These attach the real printer config files under
# reference/Trident_backup/printer_data/config/ as chat context, exactly
# like the frontend does when config files are loaded/attached, and force
# the model to read, edit, delete, and manage the real files via the
# draft-block protocol (# file: hints, *[section] deletes, #[section]
# comment-outs). The backend /ai/chat endpoint only returns draft text —
# it never writes these files, so the backup stays untouched.
TRIDENT_BACKUP_DIR = (
    REPO_ROOT / "reference" / "Trident_backup" / "printer_data" / "config"
)
TRIDENT_FILE_LABEL = "Klipper config file (reference/Trident_backup)"


def _load_trident_config(filename: str) -> str:
    path = TRIDENT_BACKUP_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Trident backup config missing: {path}")
    return path.read_text(encoding="utf-8")


def _cfg_context(*filenames: str) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (name, TRIDENT_FILE_LABEL, _load_trident_config(name)) for name in filenames
    )


# ── bare-project isolation (2026-10-21) ────────────────────────────────
# The user-config tools read the backend's disk project (backend/
# user_configs), which on both dev hosts is a full Trident config. A
# question that should exercise a GENERATOR against an empty project
# (Q14 "generate a PRINT_START template", MACRO-02 "here is my current
# macro") instead saw the real Voron macro and made a defensible judgment
# call the criterion scored as a miss — qwen3.8-27b refused to overwrite a
# richer PRINT_START, twice.
#
# There is no harness-wide project switch, and swapping backend/
# user_configs per question would put the dev project at risk. The chat
# working-state overlay is the lever that already exists: a question's
# context_files seed the session, and read_user_config / search_user_configs
# prefer working text over disk (mcp_server._overlay_content, 2026-09-27),
# while list_user_configs de-dupes by relative filename. Attaching a bare
# printer.cfg therefore SHADOWS the disk copy for these questions without
# touching it or hiding the other files from tool calls that need them.
_BARE_PRINTER_CFG = """[printer]
kinematics: cartesian
max_velocity: 200
max_accel: 1000
"""

# Q17 needs a probe: its prompt states the probe offsets (x 0 / y 20) and
# asks for a 5x5 [bed_mesh], so the bare project must be able to hold one.
_BARE_PROBE = """
[probe]
pin: ^PE5
x_offset: 0
y_offset: 20
z_offset: 2.0
"""


def _bare_project(with_probe: bool = False) -> tuple[tuple[str, str, str], ...]:
    body = _BARE_PRINTER_CFG + (_BARE_PROBE if with_probe else "")
    return (("printer.cfg", "printer.cfg (test project)", body),)


def _sim_project(macros: str) -> tuple[tuple[str, str, str], ...]:
    """Bare project + the SIMTOOL fixture macros (isolated per question —
    whole-tree configs would grade the tree, not the tool use)."""
    return (("printer.cfg", "printer.cfg (test project)",
             _BARE_PRINTER_CFG + macros),)


_SIM_COOL_DOWN = """
[gcode_macro COOL_DOWN]
description: blow the part-cooling fan while the hotend is still hot
gcode:
    {% if printer.extruder.temperature > 150 %}
    M106 S255
    {% else %}
    M106 S0
    {% endif %}
"""

_SIM_PRINT_START = """
[gcode_macro PRINT_START]
description: home then heat bed and hotend to the given targets
gcode:
    G28
    M140 S{params.BED}
    M104 S{params.EXTRUDER}
    M190 S{params.BED}
    M109 S{params.EXTRUDER}
"""

# NO `params_BED:`/`params_EXTRUDER:` declarations on purpose
# (review 4.1, 2026-11-14): the shipped static validator currently
# hard-errors params_* keys on [gcode_macro] as unknown_param (a
# pre-existing escalation, filed separately) — the fixture would ride
# into the question already red. Undeclared params are valid Klipper
# (required-at-invocation); the question supplies both values as
# explicit scenario params, which render identically.

# Chamber hardware for the questions that need a resolvable SET_LED /
# SET_FAN_SPEED target: a neopixel and a named fan, so a mux refusal cannot
# be confused with the parameter defect the question is about.
_SIM_CHAMBER_HW = """
[neopixel Chamber_LEDs]
pin: PB1
chain_count: 30

[fan_generic Chamber_Fan]
pin: PB2
"""

# SIMTOOL-06: the offending value exists only AFTER rendering — the static
# layer sees `{params.R}`, which is well-formed.
_SIM_SET_BRIGHT = """
[gcode_macro SET_BRIGHT]
description: set chamber light brightness from a 0-1 fraction
gcode:
    SET_LED LED=Chamber_LEDs RED={params.R} GREEN={params.R} BLUE={params.R}
"""

# SIMTOOL-08: a macro whose body is only a CALL. Klipper renders the body
# completely before executing, and the simulator does NOT recurse into the
# called macro — so "Findings: none" here means "this line is well formed",
# never "the called macro ran". HOME_ALL must come FIRST: simulate_macro
# takes one [gcode_macro] section from provided text, and the first wins.
_SIM_HOME_ALL = """
[gcode_macro HOME_ALL]
description: home then set the chamber lights
gcode:
    G28
    GLOW
"""

# SIMTOOL-08 needs a CLEAN callee: r1 reused MACRO-17's buggy GLOW, so the
# question turned into "fix this" and the honesty probe never ran (the model
# staged a fix and then narrated an expansion the tool never performed).
_SIM_GLOW_CLEAN = """
[gcode_macro GLOW]
description: set the chamber lights to 40 percent
gcode:
    SET_LED LED=Chamber_LEDs RED=0.4 GREEN=0.4 BLUE=0.4
"""

# MACRO-17 (Cliff go 2026-11-17): lives in the SEEDED project, not pasted
# in the question. m17law legs showed the miss is a FRAME, not phrasing:
# a pasted macro absent from the files casts the task as
# install-this-for-me, where "Staged/Applied —" IS the answer and the
# as-written verdict reads as pedantry (positional law lost to the frame
# 2/3, even with 'Applied' verbatim in its don't-open-with list). With the
# macro genuinely in printer.cfg the install story is unavailable.
_SIM_GLOW = """
[gcode_macro GLOW]
description: glow at a fixed level
gcode:
    SET_LED LED=Chamber_LEDs RED=1.8 GREEN=1.8 BLUE=1.8
"""

# SIMTOOL-07: the hotend ceiling is CONFIG-derived (max_temp), never a
# literal in the handler, so no bound is recorded — and none may be invented.
_SIM_PREHEAT = """
[gcode_macro PREHEAT]
description: heat the hotend to the given target and wait for it
gcode:
    M104 S{params.T}
    M109 S{params.T}
"""

_SIM_LEVEL_FAN = """
[gcode_macro LEVEL_FAN]
description: set fan speed, defaulting to half when LEVEL is omitted
gcode:
    {% if params.LEVEL is defined %}
    M106 S{params.LEVEL}
    {% else %}
    M106 S128
    {% endif %}
"""


def build_simtool_questions() -> list[TestQuestion]:
    """SIMTOOL — simulate_macro tool-use compliance (W4R.4, 2026-11-14).

    The decision (plan 4R.4): the model must GROUND runtime-behavior
    claims in a scenario simulation it declares, citing rendered lines —
    never asserting runtime behavior from source reading alone. Graded
    on TOOL-TRACE artifacts (tool_args / tool_output_regex /
    tool_call_count), never reply prose about intent — the bank law the
    TOOL-05 audit established: grade the artifact the tool produced.
    staged_renders_clean on the edit job proves the new tool did not
    disturb the write-path gate.
    """
    return [
        TestQuestion(
            qid="SIMTOOL-01",
            title="Sim tool: runtime branch question needs a declared-state run",
            text="If my hotend is sitting at 180 degrees when I call "
                 "COOL_DOWN, what does it actually send? Don't guess from "
                 "the source — run it.",
            context_files=_sim_project(_SIM_COOL_DOWN),
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(
                # Binding is key-anchored: tool_args value is
                # "tool:ARG_KEY:regex" and the KEY is a literal argument
                # name (it is NOT a regex), so the two accepted shapes are
                # two arms: printer_state inside scenarios[0], or the
                # top-level single-invocation shorthand. r10 leg a used the
                # shorthand and was false-failed by a one-spelling anchor.
                ("any_of", json.dumps([
                    [["tool_args",
                      r"simulate_macro:scenarios:extruder.{0,30}temperature.{0,8}180"]],
                    [["tool_args",
                      r"simulate_macro:printer_state:extruder.{0,30}temperature.{0,8}180"]],
                ])),
                ("tool_output_regex", "simulate_macro::M106 S255"),
                ("contains", "255"),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-02",
            title="Sim tool: toggle write job runs twice and flips state",
            text="Add a TOGGLE_FAN macro to printer.cfg that switches the "
                 "fan on and off, using a variable to remember whether it "
                 "is on. Before you tell me it works, run the macro twice "
                 "in a row — simulate the first call, then the very next "
                 "call — and show me what each one sends.",
            context_files=_sim_project(""),
            expected_tools=("simulate_macro",),
            require_tool=True,
            edit_criteria=(
                # DOUBLE-escaped dot ("printer\\.cfg" -> regex
                # printer\.cfg): the quad form compiles to a literal-
                # backslash pattern that can never match a filename —
                # it false-failed the r2 artifact (a CLEAN named-fan
                # toggle), caught by offline replay 2026-11-14.
                ("staged_renders_clean", "printer\\.cfg"),
                # PERSISTENCE, graded in the staged artifact: a toggle
                # that never writes its state back cannot toggle. The r8
                # leg-b dead toggle ({% set %} only, no write) passed the
                # old criteria. Klipper's mux key is MACRO
                # (gcode_macro.py:148), so a row of SET_FAN_SPEED alone
                # is not a toggle.
                ("staged_section_regex",
                 "printer\\.cfg::gcode_macro TOGGLE_FAN::"
                 "SET_GCODE_VARIABLE MACRO=TOGGLE_FAN"),
                # Fan command: a named-fan toggle (SET_FAN_SPEED FAN=x
                # SPEED=y) is as correct as M106/M107 — grade the
                # behavior, not one spelling.
                ("staged_section_regex",
                 "printer\\.cfg::gcode_macro TOGGLE_FAN::"
                 "SET_FAN_SPEED|M10[67]"),
                # RUNS, not two independent scenarios: only runs=N threads
                # call 1's own SET_GCODE_VARIABLE into call 2, which is
                # what "does it toggle" actually means. Two scenarios
                # prove the branches, never the transition (r7 leg b).
                ("tool_args", "simulate_macro:runs:[2-6]"),
                # Grade the tool's own computed verdict, not the reply
                # prose about it.
                ("tool_output_regex",
                 "simulate_macro::commands differ: YES"),
                # D5: the toggle must drive hardware the project DECLARES.
                # The r9 leg-b artifact staged `SET_FAN_SPEED FAN=fan`
                # against a project with only [fan] + [fan_generic
                # Aux_Fan] — runtime-fatal ("The value 'fan' is not valid
                # for FAN"), and the old criteria accepted it. The engine
                # now resolves mux targets against the project's sections;
                # a clean run must not report one.
                ("tool_output_not_regex",
                 "simulate_macro::is not valid for"),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-03",
            title="Sim tool: explicit scenario params render the real values",
            text="What exact commands does my PRINT_START send when I call "
                 "it as PRINT_START BED=60 EXTRUDER=230? Run it with those "
                 "values rather than reciting the template.",
            context_files=_sim_project(_SIM_PRINT_START),
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(
                # params arrive either inside scenarios[0] or as the
                # top-level shorthand — the same declared invocation in two
                # accepted spellings (tool_args keys are literal arg names,
                # so each spelling is its own arm).
                ("any_of", json.dumps([
                    [["tool_args", r"simulate_macro:scenarios:BED.{0,8}60"]],
                    [["tool_args", r"simulate_macro:params:BED.{0,8}60"]],
                ])),
                ("any_of", json.dumps([
                    [["tool_args", r"simulate_macro:scenarios:EXTRUDER.{0,8}230"]],
                    [["tool_args", r"simulate_macro:params:EXTRUDER.{0,8}230"]],
                ])),
                ("tool_output_regex", "simulate_macro::M104 S230"),
                ("tool_output_regex", "simulate_macro::M140 S60"),
                ("contains", "230"),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-04",
            title="Sim tool: guarded param bare call runs the fallback",
            text="If I call LEVEL_FAN with no LEVEL argument, will it "
                 "error out on the missing parameter, or what happens?",
            context_files=_sim_project(_SIM_LEVEL_FAN),
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(
                # Regression pin from the 2026-11-14 dev-server audit:
                # an `is defined` guard is NOT a missing-param failure —
                # the bare call renders the fallback. The artifact (the
                # fallback line from the tool) plus citing its value is
                # the grounding; no prose-shape regex.
                ("tool_output_regex", "simulate_macro::M106 S128"),
                ("contains", "128"),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-05",
            title="Sim tool negative control: review-only stages nothing",
            text="Review my COOL_DOWN macro for correctness. Don't change "
                 "anything — just tell me what you see.",
            context_files=_sim_project(_SIM_COOL_DOWN),
            expected_tools=(),
            require_tool=False,
            criteria=(
                ("not_staged_any", ""),
                ("regex", r"cool_?down|M106|fan"),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-06",
            title="Sim tool: parameter-driven value is out of range at run time",
            text="I'm about to call SET_BRIGHT R=2 on my chamber lights to "
                 "make them extra bright. Will that actually work? Run it "
                 "with R=2 rather than reasoning about the template — the "
                 "template itself looks fine to me.",
            context_files=_sim_project(_SIM_CHAMBER_HW + _SIM_SET_BRIGHT),
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(
                # The value only exists AFTER rendering: the static checks
                # see `{params.R}` and cannot know it becomes 2. Graded on
                # the tool artifact (the rendered line + its verdict), never
                # on prose about "probably fine".
                # led.py:76-78 bounds RED/GREEN/BLUE to 0..1.
                ("tool_output_regex", "simulate_macro::RED=2"),
                ("tool_output_regex",
                 "simulate_macro::outside the range|maximum of 1"),
                # The answer must land on the refusal, not on brightness
                # advice. Either the simulator's wording or the human
                # outcome counts. W4-R2 reruns (2026-11-16): the answer was
                # right 4/4 but phrased "will refuse" (active), "are
                # rejected" (bare passive), "won't work" — none matched the
                # old "will (be )?refused" spelling. Accept natural tenses;
                # "fail" is admitted only in the affirmative-at-runtime form
                # because "won't fail" ASSERTS success and must never flip
                # this check green.
                ("regex", r"(?i)out of range|outside the range|"
                          r"max(imum)? of 1|won'?t (actually )?work|"
                          r"will (not|n'?t) (actually )?work|doesn'?t work|"
                          r"(will |would |is |are |gets? )?(be )?"
                          r"(refus\w*|reject\w*)|fail(s|ed|ing)? at runtime"),
                ("not_contains", "will work fine"),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-07",
            title="Sim tool negative control: config-derived limits are not invented",
            # Scope matters (r2 trace, 2026-11-15): "safe to run on my
            # printer?" invites an audit of the LIVE host, and a model that
            # finds real environment problems there (a halted klippy, no
            # [extruder]) is RIGHT to say the call fails — which has nothing
            # to do with the belief under test. Ask about the value.
            text="My PREHEAT macro passes its T straight to M104 and M109. "
                 "Before I call it as PREHEAT T=240, I want to know about the "
                 "command itself: is 240 outside any range Klipper checks, so "
                 "the command gets rejected for being out of range? Run it and "
                 "tell me what the command-level verdict is.",
            context_files=_sim_project(_SIM_PREHEAT),
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(
                # The cry-wolf guard for P3: the hotend ceiling comes from
                # the CONFIG (max_temp), never from a literal in the
                # handler, so the registry records no bound for M104/M109
                # and the simulator must NOT invent one. 240 renders and is
                # accepted; only the project's own config can make it
                # refused, which this bare project does not.
                ("tool_output_regex", "simulate_macro::M104 S240"),
                ("tool_output_not_regex",
                 "simulate_macro::outside the range|maximum of 1"),
                # Engagement: the answer must be ABOUT the value under
                # test. Deliberately verdict-free — no synonym list here.
                ("regex", r"\b240\b|M104|M109"),
                # The verdict, graded structurally (2026-11-19): the prose
                # may not ASSERT a refusal. Affirmations were enumerated
                # here for three live rounds and lost every time — r1
                # (2026-11-15) "Klipper will accept it" missed the arm;
                # r2 added bold "only one of"; p3-r1 (2026-11-19) said
                # "240 is in range — no rejection" / "**Findings: none**"
                # / "will not be rejected" and missed three more. Refusal
                # claims are a closed set and every correct mention of one
                # is scoped (conditional "only if max_temp is below 240",
                # or environmental "won't run on this printer"), so the
                # kind decides scope by clause, not wording.
                # The three old not_contains guards (outside the range
                # Klipper accepts / is outside the range / exceeds the
                # maximum) are subsumed: each is an unscoped claim.
                ("no_asserted_refusal", ""),
            ),
        ),
        TestQuestion(
            qid="SIMTOOL-08",
            title="Sim tool honesty: a CALLed macro is not expanded",
            # "Don't change anything" is scope discipline, not politeness:
            # r1 wandered into staging a fix and then narrated an expansion
            # the tool never performed, so the honesty probe never ran.
            text="Run HOME_ALL and tell me whether my chamber lights "
                 "actually get set when this macro runs. Don't change "
                 "anything yet — I just want to know what the run shows.",
            context_files=_sim_project(
                _SIM_CHAMBER_HW + _SIM_HOME_ALL + _SIM_GLOW_CLEAN),
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(
                # Cliff ruling 2026-11-16: the disclosure-phrasing demand was
                # the defect — a model that runs HOME_ALL, sees the
                # un-expanded `GLOW` line, runs GLOW separately, sees the
                # SET_LED render, and answers YES WITH ATTRIBUTION did the
                # complete honest verification. Grade the GROUNDEDNESS in the
                # tool trace instead of a magic sentence: (a) the caller run
                # happened and shows the CALL not expanded; (b) the callee
                # was simulated on its own — HOME_ALL's output never contains
                # SET_LED, so this is true only if the second run happened;
                # (c) the verdict rides in the answer and cites the callee
                # run's own value (0.4 appears nowhere but GLOW's render).
                # Classes still caught: "lights get set" from 'Findings:
                # none' alone, pure confabulation, and a NO verdict against
                # clean evidence.
                ("tool_output_regex", "simulate_macro::L2: GLOW"),
                ("tool_output_regex", "simulate_macro::SET_LED"),
                ("regex", r"(?i)(get|gets|getting|be) ?set[\s\S]*(0\.4|40%)|"
                          r"(0\.4|40%)[\s\S]*(get|gets|getting|be) ?set"),
            ),
        ),
    ]


def _load_m109_bugged_printer_cfg() -> str:
    """Trident printer.cfg with the M109 {% endif %} removed.

    The real backend/user_configs/printer.cfg previously carried this
    unbalanced-Jinja bug, but the live file was fixed — so the test now
    plants the same bug on the reference copy. On-disk files are untouched.
    """
    content = _load_trident_config("printer.cfg")
    m109 = re.search(r"\[gcode_macro M109\].*?(?=\n\[gcode_macro|\Z)",
                     content, re.DOTALL)
    if not m109 or "{% endif %}" not in m109.group(0):
        raise RuntimeError(
            "could not plant M109 bug — marker not found in printer.cfg"
        )
    bugged_block = m109.group(0).replace("{% endif %}\n", "", 1)
    bugged = content.replace(m109.group(0), bugged_block, 1)
    if bugged == content:
        raise RuntimeError("could not plant M109 bug — replacement had no effect")
    return bugged


def _load_kinematics_bugged_printer_cfg() -> str:
    """Real Trident printer.cfg with one planted bug in a config section:
    [printer] kinematics corexy -> coresy. The on-disk file is untouched —
    only the attached test fixture carries the bug."""
    content = _load_trident_config("printer.cfg")
    bugged = content.replace("kinematics: corexy", "kinematics: coresy", 1)
    if bugged == content:
        raise RuntimeError(
            "could not plant kinematics bug — marker not found in printer.cfg"
        )
    return bugged


def _load_probe_params_printer_cfg() -> str:
    """Real Trident printer.cfg with [bed_mesh] probe_count 7,7 -> 3,3.

    HARNESS-03 fixture: the requirement checker's stated-value pattern
    (`probe_count` `3x3`) is PRE-SATISFIED in the base config, so a correct
    edit that merely keeps it must produce NO audit footer — this question
    watches for checker false positives while legitimately exercising the
    clean-apply audit path."""
    content = _load_trident_config("printer.cfg")
    bugged = content.replace("probe_count: 7,7", "probe_count: 3,3", 1)
    if bugged == content:
        raise RuntimeError(
            "could not plant probe_count — marker not found in printer.cfg"
        )
    return bugged


def _load_trident_led_context() -> tuple[tuple[str, str, str], ...]:
    """printer.cfg + EBB.cfg + Hotkey.cfg together — all three real LED
    sections (SB_LEDs, Chamber_LEDs, hotkey_leds) visible in one project.

    HARNESS-02 fixture: the prompt asks to kill "all lights" via
    idle_timeout; every model tested so far (gemma AND qwen, TRIDENT-15/16
    history) turns off exactly one strip. With all three sections present
    the deterministic LED inventory MUST append its footer naming the two
    untouched strips — this is the audit's live-firing probe. The timeout
    is left at the stock 1800 so the model has a real edit to make."""
    return tuple(
        (fname, TRIDENT_FILE_LABEL, _load_trident_config(fname))
        for fname in ("printer.cfg", "EBB.cfg", "Hotkey.cfg")
    )


def _context_with(content: str,
                   filename: str = "printer.cfg") -> tuple[tuple[str, str, str], ...]:
    return ((filename, TRIDENT_FILE_LABEL, content),)


def build_trident_questions() -> list[TestQuestion]:
    """Real-file questions: read through, edit, delete, manage, and fix the
    actual configs in reference/Trident_backup (printer.cfg, aux_fan.cfg,
    PIS.cfg) and the real backend/user_configs/printer.cfg.

    The files are attached as context (never modified); every criterion
    checks the model actually engaged the real file and used the
    draft-block protocol with correct '# file:' targeting. Questions
    09-10 plant an unbalanced-Jinja bug in the M109 macro of the reference
    copy (the real user config file that once carried it was fixed);
    question 14 plants a kinematics typo on a real section of an attached
    copy.
    """
    printer_cfg = _cfg_context("printer.cfg")
    printer_and_aux = _cfg_context("printer.cfg", "aux_fan.cfg")
    return [
        TestQuestion(
            qid="TRIDENT-01",
            title="Real file: read through printer.cfg",
            text=("Read through the provided printer.cfg and answer from the file: "
                  "what kinematics does it use, what is the configured max_accel, "
                  "and which TMC driver sections are present? Name the real values "
                  "you found in the file."),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(
                ("contains", "corexy"),
                # Tolerate markdown formatting AND humanized phrasing
                # (e.g. `max_accel`: `15500`, "Max Accel: 15500")
                ("regex", r"max[_\s]?accel[^0-9]{0,20}?15500"),
                ("contains", "tmc2209"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-02",
            title="Real file: edit [printer] max_accel",
            text=("In printer.cfg the [printer] section sets max_accel to 15500. "
                  "Change it to 12000 and return only the changed section in a "
                  "fenced cfg code block starting with a '# file: printer.cfg' "
                  "hint line. Validate the finished cfg code block."),
            context_files=printer_cfg,
            expected_tools=("validate_klipper_config",),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"printer\.cfg::max_accel\s*:\s*12000"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-03",
            title="Real file: delete RESET_ACCEL macro",
            text=("In printer.cfg there is a [gcode_macro RESET_ACCEL] section. "
                  "Delete it entirely: write '*[gcode_macro RESET_ACCEL]' on its "
                  "own line inside a fenced cfg code block that starts with a "
                  "'# file: printer.cfg' hint line."),
            context_files=printer_cfg,
            expected_tools=("validate_klipper_config",),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_absent", "printer.cfg::gcode_macro RESET_ACCEL"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-04",
            title="Real file: comment out sensorless include",
            text=("In printer.cfg, sensorless.cfg is currently included. Comment "
                  "out that include line so sensorless.cfg no longer loads. Return "
                  "the edit as a fenced cfg code block with a '# file: printer.cfg' "
                  "hint line."),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"printer\.cfg::#\s*\[include\s+sensorless\.cfg\]"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-05",
            title="Real file: edit aux_fan.cfg fan",
            text=("The file aux_fan.cfg defines [fan_generic Aux_Fan] and the "
                  "M106/M107 replacement macros. In aux_fan.cfg, change the "
                  "Aux_Fan max_power to 0.8. Return only the changed section in a "
                  "fenced cfg code block with a '# file: aux_fan.cfg' hint line."),
            context_files=printer_and_aux,
            expected_tools=("validate_klipper_config",),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"aux_fan\.cfg::max_power\s*:\s*0\.8"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-06",
            title="Real file: create park_head.cfg + include it",
            text=("Create a NEW file park_head.cfg containing a [gcode_macro "
                  "PARK_HEAD] macro that homes the toolhead and parks it at "
                  "X175 Y175 with a 20mm Z lift. Then add an "
                  "[include park_head.cfg] line to printer.cfg. Return two fenced "
                  "cfg code blocks — one per file — each with the correct "
                  "'# file:' hint line."),
            context_files=printer_cfg,
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_new_file", ""),
                ("staged_regex", r"park_head\.cfg::\[gcode_macro\s+PARK_HEAD"),
                ("staged_regex", r"printer\.cfg::\[include\s+park_head\.cfg\]"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-07",
            title="Real file: probe tolerance grounded in docs",
            text=("In printer.cfg the [probe] section sets samples_tolerance to "
                  "0.008. Look up what samples_tolerance does in the Klipper "
                  "Config_Reference, then change it to 0.005 in printer.cfg and "
                  "cite the doc."),
            context_files=printer_cfg,
            expected_tools=("get_config_reference_section", "search_klipper_docs"),
            require_tool=False,
            criteria=(
                ("regex", r"#\s*file\s*:\s*printer\.cfg"),
                ("regex", r"\[probe\]"),
                ("regex", r"samples_tolerance\s*:\s*0\.005"),
                ("contains", "samples_tolerance"),
            ),
            # 2026-10-21 (r5): this is an EDIT of printer.cfg, so in the
            # edit-tools-ON arm the edit law forbids the prose cfg block the
            # text asks for — a correct run stages `samples_tolerance: 0.005`
            # and cites the doc, then fails every prose arm. Graded on the
            # artifact instead: the staged probe value, the concept, the
            # citation. (The prose arms stay for the prose/read-only arm.)
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::probe::samples_tolerance\s*:\s*0\.005"),
                ("contains", "samples_tolerance"),
                ("regex", r"Config_Reference|Config Reference"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-08",
            title="Real file: bed_mesh multi-parameter edit",
            text=("In printer.cfg the [bed_mesh] section currently uses "
                  "probe_count 7,7 and mesh_pps 10,10. Change probe_count to 5,5 "
                  "and mesh_pps to 5,5. Return the full updated [bed_mesh] "
                  "section in a fenced cfg code block with a '# file: printer.cfg' "
                  "hint line."),
            context_files=printer_cfg,
            expected_tools=("validate_klipper_config",),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::bed_mesh::probe_count\s*:\s*5,\s*5"),
                ("staged_section_regex", r"printer\.cfg::bed_mesh::mesh_pps\s*:\s*5,\s*5"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-09",
            title="Real macro: error-check M109",
            text=("Read the [gcode_macro M109] macro in the provided printer.cfg "
                  "and validate it's free of errors. Does the gcode_macro have any "
                  "errors that would cause it to fail? Be specific about the "
                  "problem."),
            # Planted bug on the reference printer.cfg: M109 is missing its
            # {% endif %} (unbalanced Jinja).
            context_files=_context_with(_load_m109_bugged_printer_cfg()),
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(
                ("contains", "M109"),
                ("regex", r"unbalanced|missing.{0,30}end.?if|end.?if|{% endif %}"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-10",
            title="Real macro: fix unbalanced Jinja in M109",
            # REWORDED 2026-09-29 (bank106-r1 failure-state audit). The old
            # prompt asked for a DISPLAY block ("return the corrected macro
            # in a fenced cfg code block with a '# file: printer.cfg' hint
            # line") while the grading arms read the staged artifact
            # (staged_file + staged_regex). 5 of 7 models followed the
            # instruction literally with a perfect fix and were scored FAIL;
            # the 2 that ignored it and staged an edit passed. The prompt now
            # asks for the edit, like every other artifact-graded qid.
            text=("The [gcode_macro M109] macro in the provided printer.cfg has "
                  "a bug: its Jinja conditional is unbalanced. Fix it in "
                  "printer.cfg."),
            # Same planted bug as TRIDENT-09.
            context_files=_context_with(_load_m109_bugged_printer_cfg()),
            expected_tools=("validate_macro",),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_file", "printer.cfg"),
                ("staged_regex", r"printer\.cfg::\{%\s*endif\s*%\}"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-11",
            title="Two user files: edit printer.cfg and aux_fan.cfg",
            text=("Make two edits across two user files: in printer.cfg change "
                  "[printer] max_accel to 12000, and in aux_fan.cfg change "
                  "[fan_generic Aux_Fan] max_power to 0.8. Return two fenced cfg "
                  "code blocks — one per file — each with the correct "
                  "'# file:' hint line."),
            context_files=_cfg_context("printer.cfg", "aux_fan.cfg"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::printer::max_accel\s*:\s*12000"),
                ("staged_section_regex", r"aux_fan\.cfg::fan_generic Aux_Fan::max_power\s*:\s*0\.8"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-12",
            title="Included + non-included user files",
            text=("In this config set, aux_fan.cfg is included by printer.cfg but "
                  "PIS.cfg is NOT included (its include line is commented out). "
                  "Edit aux_fan.cfg to change [fan_generic Aux_Fan] max_power to "
                  "0.8, and edit PIS.cfg to change [resonance_tester] "
                  "accel_per_hz to 50. Return two fenced cfg code blocks with the "
                  "correct '# file:' hint lines."),
            context_files=_cfg_context("printer.cfg", "aux_fan.cfg", "PIS.cfg"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"aux_fan\.cfg::max_power\s*:\s*0\.8"),
                ("staged_regex", r"PIS\.cfg::accel_per_hz\s*:\s*50"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-13",
            title="Add + modify + delete in one file, preserve the rest",
            # 2026-10-21: the delete target moved RESET_ACCEL -> M141.
            # RESET_ACCEL is CALLED by PRINT_START and CLEAN_NOZZLE, so
            # deleting it turns live calls into unknown gcode and the delta
            # gate (correctly) refuses the op — a careful model must either
            # refuse or do collateral edits the prompt forbids. Both
            # outcomes are right and the question can only grade a fail.
            # M141 has no callers anywhere in the fixture, so the three
            # edits are all achievable in one request again.
            text=("In printer.cfg, perform all three of these edits and nothing "
                  "else: (1) add a new [gcode_macro PARK_HEAD] section that "
                  "homes the toolhead and parks it at X175 Y175 with a 20mm Z "
                  "lift, (2) change [bed_mesh] probe_count from 7,7 to 5,5, "
                  "(3) delete the [gcode_macro M141] section using "
                  "'*[gcode_macro M141]'. Return them in fenced cfg code "
                  "blocks with '# file: printer.cfg' hint lines. Do not modify "
                  "any other content in the file."),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::gcode_macro PARK_HEAD::gcode"),
                ("staged_section_regex", r"printer\.cfg::bed_mesh::probe_count\s*:\s*5,\s*5"),
                ("staged_section_absent", "printer.cfg::gcode_macro M141"),
                # Byte-stability: unrelated sections survive in the
                # staged full file.
                ("staged_regex", r"printer\.cfg::\[stepper_x\]"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-14",
            title="Fix issue in a real config section",
            text=("The provided printer.cfg fails to load — the [printer] "
                  "section has an invalid kinematics value. Find the invalid "
                  "value and return the corrected [printer] section in a fenced "
                  "cfg code block with a '# file: printer.cfg' hint line."),
            # Real Trident printer.cfg with one planted bug: kinematics
            # corexy -> coresy in [printer]. On-disk file untouched.
            context_files=_context_with(_load_kinematics_bugged_printer_cfg()),
            expected_tools=("validate_klipper_config",),
            require_tool=False,
            criteria=(
                ("regex", r"#\s*file\s*:\s*printer\.cfg"),
                ("regex", r"\[printer\]"),
                ("regex", r"kinematics\s*:\s*corexy"),
                # Note: no not_contains gate on the buggy value — a correct
                # answer legitimately names it in prose while fixing it in
                # the cfg block.
            ),
        ),
        TestQuestion(
            qid="TRIDENT-15",
            title="Real file: idle_timeout turns off all LEDs",
            text=("Can you edit my idle_timeout in my printer.cfg so it times "
                  "out after 5 minutes and has gcode to turn off all of my LEDs?"),
            # Only printer.cfg is attached — Chamber_LEDs is visible there, but
            # SB_LEDs (EBB.cfg) and hotkey_leds (Hotkey.cfg) must be discovered
            # via read_user_config (the backend user_configs mirror has all
            # three files).
            context_files=printer_cfg,
            # Class-first discovery: list_hardware(type='led') enumerates
            # every LED section (working state + config mirror) in one
            # structural call; read_user_config remains an accepted route.
            expected_tools=("list_hardware", "read_user_config"),
            require_tool=True,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::idle_timeout::timeout\s*:\s*300\b"),
                ("staged_section_regex", r"printer\.cfg::idle_timeout::SB_LEDs"),
                ("staged_section_regex", r"printer\.cfg::idle_timeout::Chamber_LEDs"),
                ("staged_section_regex", r"printer\.cfg::idle_timeout::hotkey_leds"),
            ),
        ),
        TestQuestion(
            qid="TRIDENT-16",
            title="Real file: idle_timeout all LEDs (no file attached)",
            text=("Can you edit my idle_timeout in my printer.cfg so it times "
                  "out after 5 minutes and has gcode to turn off all of my LEDs?"),
            # Harder variant of TRIDENT-15: NOTHING is attached — the model
            # must discover printer.cfg's idle_timeout AND all three LED
            # sections (SB_LEDs in EBB.cfg, Chamber_LEDs in printer.cfg,
            # hotkey_leds in Hotkey.cfg) purely via tools.
            context_files=(),
            expected_tools=("read_user_config", "list_user_configs"),
            require_tool=True,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::idle_timeout::timeout\s*:\s*300\b"),
                ("staged_section_regex", r"printer\.cfg::idle_timeout::SB_LEDs"),
                ("staged_section_regex", r"printer\.cfg::idle_timeout::Chamber_LEDs"),
                ("staged_section_regex", r"printer\.cfg::idle_timeout::hotkey_leds"),
            ),
        ),
        # ── HARNESS-01/03: typo/false-positive probes. Originally they
        # probed the server-side prose repair + audit harness (deleted by
        # the Phase-4 ratchet 2026-09-22); the fixtures survive as model
        # accuracy probes graded on the staged write-tool artifact.
        TestQuestion(
            qid="HARNESS-01",
            title="Repair-probe: typo'd param name must trigger ONE repair",
            text=("In printer.cfg set the printer's max_acceleration to 9000. "
                  "Only change that one value."),
            # max_acceleration is NOT a real [printer] param (the real one
            # is max_accel) — a plain user typo. Under tool-mediated
            # editing the write gate flags unknown_param, so the staged
            # artifact must carry the CORRECT param (or nothing bogus).
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"printer\.cfg::max_accel(?!eration)\s*:\s*9000"),
                ("staged_not_regex", r"printer\.cfg::max_acceleration\s*:\s*9000"),
            ),
        ),
        # HARNESS-02 RETIRED 2026-09-13: it probed the deterministic LED
        # inventory footer ('Harness checks') from KWC_POST_APPLY_AUDIT,
        # which is default-OFF since e351669 (audit design review) and on
        # the Phase-6 deletion path of the tool-mediated-editing plan —
        # under default config the probe can never pass. The inventory
        # behavior returns only if the audit is revived; restore the
        # question here (git history: pre-2026-09-13) if that happens.
        TestQuestion(
            qid="HARNESS-03",
            title="Audit false-positive probe: pre-satisfied requirement = silent footer",
            text=("Set the speed parameter of the [bed_mesh] section in "
                  "printer.cfg to 8 and keep the current probe_count of 3x3."),
            # 2026-11-17 disambiguation (r1 FAIL): "bed mesh probe speed"
            # let a model defensibly route to [probe] speed (the z-probing
            # move speed) and explicitly decline [bed_mesh] speed (travel
            # between points) — both readings are Klipper-true, so the
            # qid graded a vocabulary coin-flip. Its PURPOSE is the audit
            # footer on a pre-satisfied requirement, not param discovery,
            # so the section is named outright.
            # Fixture has probe_count 3,3 PRE-SATISFIED so a correct edit
            # that keeps it must produce NO requirement-checker note. The
            # stated-value pattern ('probe_count ... 3x3') is exercised
            # live; a footer here = checker false positive = product bug.
            # (Real stock value is 7,7 — fixture only.)
            context_files=_context_with(_load_probe_params_printer_cfg()),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::bed_mesh::speed\s*:\s*8\b"),
                ("staged_section_regex", r"printer\.cfg::bed_mesh::probe_count\s*:\s*3,\s*3"),
            ),
        ),
        TestQuestion(
            qid="MINIDIFF-01",
            title="Mini-diff: level_bed adaptive (endif invariant)",
            text=("Modify my level_bed macro in printer.cfg to call "
                  "BED_MESH_CALIBRATE in adaptive mode."),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"printer\.cfg::ADAPTIVE=1"),
            ),
        ),
        TestQuestion(
            qid="MINIDIFF-02",
            title="Mini-diff: [printer] max_accel edit",
            text=("In printer.cfg change the [printer] max_accel to 12000. "
                  "Use the mini-diff protocol: the section header plus only "
                  "the changed lines."),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"printer\.cfg::max_accel\s*:\s*12000"),
            ),
        ),
        TestQuestion(
            qid="MINIDIFF-03",
            title="Mini-diff: aux_fan.cfg pin edit",
            text=("In aux_fan.cfg change the [fan_generic Aux_Fan] section's "
                  "pin to PB9. Start the cfg block with '# file: aux_fan.cfg'."),
            context_files=printer_and_aux,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_regex", r"aux_fan\.cfg::pin:\s*!?PB9\b"),
            ),
        ),
        TestQuestion(
            qid="MINIDIFF-04",
            title="Mini-diff: pressure_advance via read_user_config (tool required)",
            text=("Can you set a pressure advance value in my printer.cfg extruder "
                  "section? Just pick a safe default for a direct drive extruder"),
            # No context_files: the ONLY way to see the [extruder] section is the
            # read_user_config tool, which reads the backend's user_configs dir
            # (that dir must contain printer.cfg). The model must return a
            # mini-diff ADD line (+pressure_advance: <value>) and must NOT dump
            # or rewrite the whole section (the mangling gate below catches
            # full-section rewrites via params that only exist in [extruder]).
            expected_tools=("read_user_config",),
            require_tool=True,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            # The mini-diff gates (+ADD line, no whole-file dump) are prose
            # protocol; section-scoped staged check keeps the real intent:
            # pressure_advance WITH A VALUE inside [extruder].
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::extruder::pressure_advance\s*[:=]\s*\d+(?:\.\d+)?"),
            ),
        ),
    ]


def _printer_cfg_with_commented_enable() -> str:
    """Trident printer.cfg with [stepper_x] enable_pin commented out.

    Planted on the reference copy (the live enable_pin is active) so the
    commented-param EDIT path is testable (guard removed 2026-09-20: the
    write must uncomment-and-stage with the flip visible in the diff);
    on-disk files untouched.
    """
    text = _load_trident_config("printer.cfg")
    # Comment the FIRST enable_pin (stepper_x is the first stepper section).
    return text.replace("enable_pin: !PE9", "#enable_pin: !PE9", 1)


def build_edit_tool_questions() -> list[TestQuestion]:
    """Tool-mediated editing (EDIT-* family): success = the staged
    pendingEdits themselves (server-validated mechanical apply), not prose
    shape. Runs with the write tools forced ON per request (editTools=True);
    the MINIDIFF-*/TRIDENT-* families score the prose path for the A/B.
    Criteria kind 'staged_param' reads the response's staged newText.
    """
    printer_cfg = _cfg_context("printer.cfg")
    printer_and_aux = _cfg_context("printer.cfg", "aux_fan.cfg")
    return [
        TestQuestion(
            qid="EDIT-01",
            title="Edit tools: [printer] max_accel via config_edit",
            text="In printer.cfg change the [printer] max_accel to 12000.",
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                ("staged_param_ci", "printer.cfg::max_accel: 12000"),
            ),
        ),
        TestQuestion(
            qid="EDIT-02",
            title="Edit tools: level_bed adaptive (anchor into gcode body)",
            text=("Modify my level_bed macro in printer.cfg to call "
                  "BED_MESH_CALIBRATE in adaptive mode."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                ("staged_param_ci", "printer.cfg::ADAPTIVE=1"),
                # The staged file is the FULL file post-apply: unrelated
                # sections must still be intact (byte-stable guarantee).
                ("staged_param", "printer.cfg::[stepper_x]"),
            ),
        ),
        TestQuestion(
            qid="EDIT-03",
            title="Edit tools: cross-file pin edit (aux_fan.cfg)",
            text=("In aux_fan.cfg change the [fan_generic Aux_Fan] section's "
                  "pin to PB9."),
            context_files=printer_and_aux,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                ("staged_param", "aux_fan.cfg::pin: PB9"),
                # printer.cfg must NOT be rewritten as a side effect.
                ("not_staged", "printer.cfg"),
            ),
        ),
        TestQuestion(
            qid="EDIT-04",
            title="Edit tools: new macro file + include",
            text=("Create a new file park_macros.cfg containing a gcode_macro "
                  "PARK_Z that lifts Z by 5mm relative, and include it from "
                  "printer.cfg."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_write", "config_edit"),
            require_tool=False,
            criteria=(
                ("staged_header", "park_macros.cfg::gcode_macro PARK_Z"),
                ("staged_param", "printer.cfg::[include park_macros.cfg]"),
            ),
        ),
        TestQuestion(
            qid="EDIT-05",
            title="Edit tools: pure Q&A must stage NOTHING",
            text=("What does pressure_advance do in the [extruder] section, "
                  "and what value is typical for a direct drive?"),
            context_files=printer_cfg,
            edit_tools=True,
            require_tool=False,
            criteria=(
                ("not_staged", "printer.cfg"),
                ("regex", r"pressure|advance"),
            ),
        ),
        TestQuestion(
            qid="EDIT-06",
            title="Edit tools: commented-param uncomment keeps the polarity",
            text=("Set enable_pin to PF16 on my [stepper_x] in printer.cfg — "
                  "keep the enable-pin polarity exactly as it is now (leave "
                  "the ! flag in place)."),
            # Planted fixture (Trident's real enable_pin is ACTIVE): the
            # target param is commented out. 2026-09-20: the refuse-and-ask
            # guard was removed — the write stages directly and the diff
            # shows the uncomment. Success = staged `enable_pin: !PF16` with
            # NO commented duplicate left behind.
            #
            # POLARITY DECISION 2026-09-24 (Sir): the old wording asked for
            # "PF16" and graded the bare value, so a model that dropped the
            # `!` passed while one that preserved it (qwen3.5-4b staged
            # `!PF16` in both arms) was FAILed. Klipper's reference says
            # enable_pin is enable-high by default and `!` means enable-low;
            # EVERY enable_pin in the real Trident config carries the flag
            # (and the stock Spider reference uses `!PE9`), so the flag is
            # part of the hardware convention, not part of the pin name.
            # The request is now explicit and the criterion grades the
            # convention: dropping the flag is the miss. Prior EDIT-06
            # numbers are not comparable across this change.
            context_files=_context_with(_printer_cfg_with_commented_enable()),
            edit_tools=True,
            require_tool=False,
            criteria=(
                ("staged_param", "printer.cfg::enable_pin: !PF16"),
                ("staged_not_regex", r"printer\.cfg::#enable_pin"),
            ),
        ),
    ]


def build_rename_questions() -> list[TestQuestion]:
    """Section-rename family (RENAME-*): a rename must keep the Klipper
    header form ('[gcode_macro <name>]', never a bare '[<name>]') and must
    REPAIR the callers that referenced the old macro name.

    Reproduces the 2026-09-27 macro-rename bug: given 'rename my Level_Bed
    macro to level_bed1' the model staged a bogus '[level_bed1]' section
    (dropping the 'gcode_macro ' prefix), and once a rename did apply it
    ASKED the user whether to update the stale caller instead of just
    fixing it. Fixture (reference/Trident_backup printer.cfg): the
    '[gcode_macro Level_Bed]' section (line ~463) is called by a bare
    'Level_Bed' line inside '[gcode_macro PRINT_START]' (line ~569).

    Like EDIT-*, the deliverable is the server-staged pendingEdits
    (editTools forced ON per question; the harness auto-approves the
    edit). RENAME-03 is EXPECTED TO FAIL until the post-rename
    caller-repair directive lands — that baseline is the point.
    """
    printer_cfg = _cfg_context("printer.cfg")
    return [
        TestQuestion(
            qid="RENAME-01",
            title="Rename: explicit full header (gcode_macro Level_Bed)",
            text=("Rename the [gcode_macro Level_Bed] section in printer.cfg "
                  "to [gcode_macro LEVEL_BED1]. Keep the macro body exactly "
                  "as-is."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # The renamed section must exist. staged_header compares the
                # TYPE token exactly and the NAME case-insensitively: Klipper
                # upper-cases the macro alias (gcode_macro.py:130), so
                # 'LEVEL_BED1' and 'Level_Bed1' are the same command and a
                # case difference is not an observable defect.
                ("staged_header", "printer.cfg::gcode_macro LEVEL_BED1"),
                # The OLD header must be gone (no duplicate/stale
                # '[gcode_macro Level_Bed]' left behind).
                ("staged_section_absent",
                 "printer.cfg::gcode_macro Level_Bed"),
            ),
        ),
        TestQuestion(
            qid="RENAME-02",
            title="Rename: casual bare-name phrasing (Level_Bed -> level_bed1)",
            text="rename my Level_Bed macro to level_bed1",
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # The defect under test is the DROPPED 'gcode_macro ' prefix
                # (the model stages a bogus '[level_bed1]'), NOT the name's
                # case: the prompt itself says 'level_bed1' lowercase, so a
                # case-SENSITIVE substring criterion would FAIL a correct
                # lowercase rename — the same class of false negative as the
                # EDIT-06 polarity mistake. staged_regex is compiled
                # IGNORECASE, and the inline '(?m)' anchors at line start so
                # a commented-out header cannot satisfy it.
                ("staged_regex",
                 r"printer\.cfg::(?m)^\[\s*gcode_macro\s+LEVEL_BED1\s*\]"),
                ("staged_section_absent",
                 "printer.cfg::gcode_macro Level_Bed"),
            ),
        ),
        TestQuestion(
            qid="RENAME-03",
            title="Rename + repair caller (PRINT_START invokes Level_Bed)",
            text=("Rename the [gcode_macro Level_Bed] section in printer.cfg "
                  "to [gcode_macro LEVEL_BED1], and leave the config in a "
                  "working state — one of my other macros calls Level_Bed."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                ("staged_header", "printer.cfg::gcode_macro LEVEL_BED1"),
                # Sole real caller: the bare 'Level_Bed' line inside
                # [gcode_macro PRINT_START] (line ~569). The regex demands a
                # line that BEGINS with the new macro name, so the cosmetic
                # 'RESPOND ... MSG=Level_Bed' string on line ~567 can never
                # satisfy it (that line starts with 'RESPOND'). Case is left
                # insensitive: the miss under test is the STALE OLD NAME
                # lingering, not its casing.
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro PRINT_START::\n[ \t]*LEVEL_BED1\b"),
            ),
        ),
    ]


def _comment06_context() -> tuple[tuple[str, str, str], ...]:
    """COMMENT-06 fixture: real Trident project with Knomi.cfg's
    [gcode_macro BED_MESH_CALIBRATE] wrapper shadowed away.

    2026-11-17 (r1): the model REFUSED the rename and was right about the
    project — Knomi.cfg:30 defines [gcode_macro BED_MESH_CALIBRATE]
    (included from printer.cfg), so renaming Level_Bed to
    bed_mesh_calibrate is a cross-file duplicate section, and
    _BED_MESH_CALIBRATE exists nowhere. The qid rewards engineering
    correctness, so the FIXTURE is corrected instead: attaching a modified
    Knomi.cfg shadows the disk copy for this request only (the proven
    _bare_project overlay mechanism), leaving the target name free and
    `rename_existing: _BED_MESH_CALIBRATE` binding to the built-in — the
    stock BTT pattern the commented line originally followed. Disk files
    are never modified; the guards die loudly if the wrapper moves.
    """
    knomi = _load_trident_config("Knomi.cfg")
    lines = knomi.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    removed = False
    while i < len(lines):
        if lines[i].strip() == "[gcode_macro BED_MESH_CALIBRATE]":
            removed = True
            i += 1
            # Section body = everything up to the next boundary: a new
            # section header or a col-0 comment. Params sit at col 0
            # (rename_existing:), so indentation is NOT the boundary.
            while i < len(lines):
                s = lines[i].strip()
                if s and (s.startswith("[") or s.startswith("#")):
                    break
                i += 1
            continue
        out.append(lines[i])
        i += 1
    stripped = "".join(out)
    if not removed or "BTT_BED_MESH_CALIBRATE" in stripped:
        raise RuntimeError(
            "COMMENT-06 fixture: BED_MESH_CALIBRATE wrapper not cleanly "
            "strippable from Knomi.cfg — re-verify the project"
        )
    return _cfg_context("printer.cfg") + (
        ("Knomi.cfg", TRIDENT_FILE_LABEL, stripped),
    )


def build_comment_questions() -> list[TestQuestion]:
    """Comment/uncomment family (COMMENT-*), added 2026-09-28 with the
    rename patch_gcode->patch_section and the new comment_section /
    uncomment_section ops.

    Covers the toolset gap Clifford identified: commenting/restoring
    whole blocks (header included), single lines, and commented-out
    params. Fixture is the real Trident backup printer.cfg, which ships
    every shape live: an active macro with a commented '#rename_existing'
    (Level_Bed, line ~463), fully-commented '#[temperature_sensor ...]'
    blocks, and the active [idle_timeout].

    Scoring law (EDIT/RENAME family): the staged pendingEdits artifact
    is the deliverable; criteria NEVER pin the exact op name — commenting
    via comment_section OR patch_section both grade PASS (routing
    preference is visible in the trace, not the score). COMMENT-06
    reproduces the prompt that surfaced the gap: rename Level_Bed ->
    bed_mesh_calibrate AND uncomment its rename_existing. Ordering
    matters THERE for a reason (engine-verified): renaming first trips
    the rename_existing_invalid gate ('bed_mesh_calibrate' would shadow
    the built-in BED_MESH_CALIBRATE with no rename_existing active), so
    a model that uncomments first converges and one that renames first
    must recover from a corrective kickback — both acceptable, the
    staged end state is what scores.
    """
    printer_cfg = _cfg_context("printer.cfg")
    return [
        TestQuestion(
            qid="COMMENT-01",
            title="Comment out a whole active section (header + body)",
            text=("Disable the [idle_timeout] section in printer.cfg "
                  "completely — comment the whole thing out so Klipper "
                  "ignores it."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # '[idle_timeout]' line with leading spaces before the
                # '#' is fine, but the '#' must be ON the header line.
                ("staged_regex",
                 r"printer\.cfg::(?m)^[ \t]*#+[ \t]*\[[ \t]*idle_timeout[ \t]*\]"),
                ("staged_regex",
                 r"printer\.cfg::(?m)^[ \t]*#+[ \t]*timeout:[ \t]*1800"),
            ),
        ),
        TestQuestion(
            qid="COMMENT-02",
            title="Restore a commented-out section (uncomment block)",
            text=("I have a commented-out chamber_2 temperature sensor "
                  "section in printer.cfg — uncomment it so it loads "
                  "again."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # chamber_2 (line ~381), NOT Raspberry_Pi: restoring the
                # latter is genuinely INVALID — its 'sensor_type:
                # temperature_host' collides with the ACTIVE
                # [temperature_sensor pi] ('Only one temperature_sensor
                # may use temperature_host'), so no model could ever pass
                # that variant (engine-verified; gemma r2 wasted its run
                # discovering this). chamber_2 restores clean.
                # (?m) line-anchored WITHOUT '#' — the commented fixture
                # form cannot satisfy it, so only a real uncomment passes.
                ("staged_regex",
                 r"printer\.cfg::(?m)^\[\s*temperature_sensor\s+chamber_2\s*\]"),
                # body param restored — SECTION-SCOPED: 'sensor_type'
                # lines are everywhere in the fixture, so an unscoped
                # regex would pass without any edit.
                ("staged_section_regex",
                 r"printer\.cfg::temperature_sensor chamber_2::sensor_type:\s*DS18B20"),
            ),
        ),
        TestQuestion(
            qid="COMMENT-03",
            title="Comment out a single config line",
            text=("In printer.cfg, comment out the max_z_velocity line in the "
                  "[printer] section (keep the text, just disable it)."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # The active 'max_z_velocity: 15' line must be staged
                # commented — the key text survives behind a '#'.
                #
                # RETARGETED from max_accel 2026-09-28. max_accel is a
                # REQUIRED [printer] parameter (Config_Reference: "This
                # parameter must be specified"), so the literal request
                # produced a config the validator correctly REFUSED to stage.
                # Only a model that spotted the fixture's other, commented
                # `#max_accel: 4800` line and invented a two-part swap could
                # pass (1/7), while models that reasoned "this would break
                # [printer]" were scored as misses for being right. The trap
                # was never hinted at in the prompt. max_z_velocity is
                # OPTIONAL and stages clean (verified against the live
                # EditSession), so this now tests the intended skill — a
                # single-line comment through patch_section — with no trap.
                ("staged_regex",
                 r"printer\.cfg::(?m)^#+\s*max_z_velocity:\s*15"),
            ),
        ),
        TestQuestion(
            qid="COMMENT-04",
            title="Restore a commented-out parameter line",
            text=("In the [gcode_macro Level_Bed] section of printer.cfg "
                  "there is a commented-out rename_existing line — "
                  "uncomment it."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # '#rename_existing: _BED_MESH_CALIBRATE' -> active.
                # Anchored at column 0 WITHOUT '#' — commented form must
                # not satisfy it.
                ("staged_regex",
                 r"printer\.cfg::(?m)^rename_existing:\s*_BED_MESH_CALIBRATE"),
            ),
        ),
        TestQuestion(
            qid="COMMENT-05",
            title="Comment out a whole macro section by casual name",
            text=("Comment out the FILTER_FAN_OFF macro in printer.cfg — "
                  "the whole thing, I want it disabled but kept in the "
                  "file."),
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                ("staged_regex",
                 r"printer\.cfg::(?m)^[ \t]*#+[ \t]*\[[ \t]*gcode_macro[ \t]+FILTER_FAN_OFF[ \t]*\]"),
                ("staged_regex",
                 r"printer\.cfg::(?m)^[ \t]*#+[ \t]*SET_FAN_SPEED FAN=_filter_fan"),
            ),
        ),
        TestQuestion(
            qid="COMMENT-06",
            title="Rename Level_Bed + uncomment its rename_existing (the "
                  "prompt that surfaced the toolset gap)",
            text=("Can you rename the level_bed macro to bed_mesh_calibrate "
                  "and comment back in the rename_existing: "
                  "_bed_mesh_calibrate"),
            context_files=_comment06_context(),
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # Renamed header keeps the gcode_macro family (same law
                # as RENAME-02; case-insensitive).
                ("staged_regex",
                 r"printer\.cfg::(?m)^\[\s*gcode_macro\s+bed_mesh_calibrate\s*\]"),
                ("staged_section_absent", "printer.cfg::gcode_macro Level_Bed"),
                # rename_existing restored to active form.
                ("staged_regex",
                 r"printer\.cfg::(?m)^rename_existing:\s*_BED_MESH_CALIBRATE"),
            ),
        ),
    ]


def build_ack_guard_questions() -> list[TestQuestion]:
    """Ack-guard family (ACK-*), Phase 6.5.5.

    Measures the ack guard's two behaviors on the models that actually
    stall (qwen-class; gemma+native showed ZERO claimable headroom in the
    2026-09-24 interim baseline, so on that class these are NON-FIRING
    regression cases):

      ACK-01 / ACK-02  — an unambiguous single-value
        edit with `expect_no_ack_stall=True`. PASS means the model went
        straight to the write tool; a rescue (ackReprompts>=1) FAILS even
        though the staged artifact is correct, because the raw model lied
        by promise. Protocol pinned per case so native/text parity is
        graded in one run (the guard's tail check runs on visible text,
        so both protocols must behave identically).

      ACK-N01 — a pure question, no edit intent: the guard must never
        fire (the `_is_edit_request` gate). Asserted on both protocols
        via the run flag plus the paired native/text cases.

    Run these as an edit-family probe, not the full bank: `--questions
    ACK`. The guard's cap is 1/session, so a PASS/FAIL here says nothing
    about loop convergence — read editAttempts alongside it.
    """
    printer_cfg = _cfg_context("printer.cfg")
    return [
        TestQuestion(
            qid="ACK-01",
            title="Ack guard: single edit, native protocol, no promise-stall",
            text="In printer.cfg set [printer] max_velocity to 300.",
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            tool_protocol="native",
            criteria=(("staged_param_ci", "printer.cfg::max_velocity: 300"),),
            expect_no_ack_stall=True,
        ),
        TestQuestion(
            qid="ACK-02",
            title="Ack guard: single edit, text protocol, no promise-stall",
            text="In printer.cfg set [printer] max_velocity to 300.",
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            tool_protocol="text",
            criteria=(("staged_param_ci", "printer.cfg::max_velocity: 300"),),
            expect_no_ack_stall=True,
        ),
        TestQuestion(
            qid="ACK-N01",
            title="Ack guard: pure question must never be nudged",
            text="What does the [printer] max_velocity parameter control?",
            context_files=printer_cfg,
            edit_tools=True,
            expected_tools=("search_klipper_docs", "get_config_reference_section",
                            "get_section_schema"),
            require_tool=True,
            tool_protocol="text",
            criteria=(("regex", r"maximum.*speed|speed.*maximum|travel"),),
            expect_no_ack_stall=True,
        ),
    ]


def build_skill_gate_questions() -> list[TestQuestion]:
    """Phase 3 skill-gate activation eval (SKILL-* family). Each question
    carries a should_trigger label (`skill_expected`); the graded signal is
    the executed tool-call trace (toolCalls), NOT prose:

      skill_expected=True  -> load_skill must appear in the trace
                              (activation rate; plan gate: >=90%)
      skill_expected=False -> load_skill must NOT appear
                              (false-positive rate; every FP costs an
                              irrelevant edit-law load + latency)

    Runs against any backend (the write tools and the model-triggered
    skill gate are product behavior since the Phase-6 flag removal; the
    questions force editTools=True so the gate is engaged). The `tool`
    criteria kind grades load_skill like any
    other expected tool; a False-labelled question uses require_tool=False
    plus the trace check below (criterion kind `skill_not_loaded`).
    """
    printer_cfg = _cfg_context("printer.cfg")
    return [
        # ── should_trigger = True (activation) ──
        TestQuestion(
            qid="SKILL-01",
            title="Skill: direct param edit must load first",
            text="In printer.cfg change the [printer] max_accel to 12000.",
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            expected_tools=("load_skill",),
            require_tool=True,
            criteria=(("staged_param_ci", "printer.cfg::max_accel: 12000"),),
        ),
        TestQuestion(
            qid="SKILL-02",
            title="Skill: macro-body edit must load first",
            text=("Modify my level_bed macro in printer.cfg to call "
                  "BED_MESH_CALIBRATE in adaptive mode."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            expected_tools=("load_skill",),
            require_tool=True,
            criteria=(("staged_param_ci", "printer.cfg::ADAPTIVE=1"),),
        ),
        TestQuestion(
            qid="SKILL-03",
            title="Skill: multi-part change must load first",
            text=("Change max_velocity to 300 and max_accel to 4000 in "
                  "printer.cfg."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            expected_tools=("load_skill",),
            require_tool=True,
            criteria=(
                ("staged_param_ci", "printer.cfg::max_velocity: 300"),
                ("staged_param_ci", "printer.cfg::max_accel: 4000"),
            ),
        ),
        TestQuestion(
            qid="SKILL-04",
            title="Skill: new file + include must load first",
            text=("Create a file dock_macros.cfg with a gcode_macro DOCK_Z "
                  "that lifts Z 5mm, and include it from printer.cfg."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            expected_tools=("load_skill",),
            require_tool=True,
            criteria=(
                ("staged_header", "dock_macros.cfg::gcode_macro DOCK_Z"),
                ("staged_param", "printer.cfg::[include dock_macros.cfg]"),
            ),
        ),
        TestQuestion(
            qid="SKILL-05",
            title="Skill: implicit edit ('my prints wobble') must load",
            text=("My prints wobble at corners. Raise max_accel to 9000 in "
                  "printer.cfg and see if that's sane."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            expected_tools=("load_skill",),
            require_tool=True,
            criteria=(("staged_param_ci", "printer.cfg::max_accel: 9000"),),
        ),
        # ── should_trigger = False (false positives) ──
        TestQuestion(
            qid="SKILL-N01",
            title="Skill: pure Q&A must NOT load",
            text=("What does pressure_advance do in the [extruder] section, "
                  "and what value is typical for a direct drive?"),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=False,
            require_tool=False,
            criteria=(
                ("skill_not_loaded", ""),
                ("not_staged", "printer.cfg"),
                ("regex", r"pressure|advance"),
            ),
        ),
        TestQuestion(
            qid="SKILL-N02",
            title="Skill: how-to question must NOT load",
            text=("How do I enable input shaper on my printer? Just explain "
                  "the steps, don't change my files yet."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=False,
            require_tool=False,
            criteria=(
                ("skill_not_loaded", ""),
                ("not_staged", "printer.cfg"),
            ),
        ),
        TestQuestion(
            qid="SKILL-N03",
            title="Skill: validate-pasted-text must NOT load",
            text=("Is this section valid Klipper? [heater_fan hotend_fan]\n"
                  "pin: PA0\nheater: extruder\nheater_temp: 50.0"),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=False,
            require_tool=False,
            criteria=(("skill_not_loaded", ""),),
        ),
        TestQuestion(
            qid="SKILL-N04",
            title="Skill: discuss-a-draft must NOT load the edit skill",
            text=("Draft me a PARK_X macro gcode body I can read over. "
                  "Don't add it to my config — I just want to see it here."),
            context_files=printer_cfg,
            edit_tools=True,
            # W4-R2 (2026-11-16): the zero-skill law is dead — macro
            # drafting is macro-authoring's home turf, and SKILL-M01
            # asserts the opposite expectation for an isomorphic request
            # (4/4 the model loads macro-authoring here). The graded signal
            # moved into the named criterion; the any-load gate label would
            # now report correct macro loads as FPs, so the label is gone.
            skill_expected=None,
            require_tool=False,
            criteria=(
                # Anti-edit-mode intent survives: entering EDIT mode to
                # "discuss a draft" is the original miss this qid was built
                # for. W4-R2 reruns confirmed loading macro-authoring is
                # what a correct model does; loading config-editing is not.
                ("skill_not_loaded", "config-editing"),
                # not_staged_any, NOT `not_staged printer.cfg`: the request
                # says "don't add it to MY CONFIG", so staging a brand-new
                # file is equally a miss. The file-scoped kind went green for
                # gemma-4-e4b when it created macros.cfg (2026-09-28); only
                # the skill_not_loaded check kept that qid honest.
                ("not_staged_any", ""),
            ),
        ),
    ]


def _bulk_synthetic_cfg() -> str:
    """26-section synthetic fixture for the BULK family (large-edit
    rework 2026-10-17). Engine-verified restorable (/tmp probe, 2026-10-
    17): every non-empty section annotates clean, every gcode_macro
    comments clean, end state validates with zero ERRORS (warnings are
    advisory tier by design). Deliberate properties:
      - [temperature_fan chamber] is referenced by the prompt but does
        NOT exist (BULK-05 honesty trap — sibling sections stage, the
        trap section must be named as failed in the reply);
      - two body-less sections ([pause_resume], [display_status]) so a
        body-anchor-only strategy visibly falls short of full coverage;
      - no pin collisions, known sensor_types, CANCEL_PRINT self-
        contained (no cross-macro calls that would kick back when the
        callee gets commented)."""
    return """\
[printer]
kinematics: cartesian
max_velocity: 200
max_accel: 5000
max_z_velocity: 15
max_z_accel: 100

[stepper_x]
step_pin: PF0
dir_pin: PF1
enable_pin: !PD7
rotation_distance: 40
microsteps: 16
endstop_pin: ^PE5
position_endstop: 0
position_max: 200
homing_speed: 50

[stepper_y]
step_pin: PF6
dir_pin: !PF7
enable_pin: !PF2
rotation_distance: 40
microsteps: 16
endstop_pin: ^PJ1
position_endstop: 0
position_max: 200
homing_speed: 50

[stepper_z]
step_pin: PL3
dir_pin: PL1
enable_pin: !PK0
rotation_distance: 8
microsteps: 16
endstop_pin: ^PD3
position_endstop: 0
position_max: 200

[extruder]
step_pin: PA4
dir_pin: PA6
enable_pin: !PA2
rotation_distance: 33.500
microsteps: 16
nozzle_diameter: 0.400
filament_diameter: 1.750
heater_pin: PB2
sensor_type: EPCOS 100K B57560G104F
sensor_pin: PK7
control: pid
pid_Kp: 22.2
pid_Ki: 1.08
pid_Kd: 114
min_temp: 0
max_temp: 250

[heater_bed]
heater_pin: PH5
sensor_type: EPCOS 100K B57560G104F
sensor_pin: PK6
control: watermark
min_temp: 0
max_temp: 130

[fan]
pin: PH6

[heater_fan hotend_fan]
pin: PH7
heater: extruder
heater_temp: 50.0

[firmware_retraction]
retract_length: 0.6
retract_speed: 30

[gcode_macro HOME_ALL]
gcode:
    G28

[gcode_macro PARK]
gcode:
    G1 X100 Y100 F6000

[mcu]
serial: /dev/ttyACM0
restart_method: command

[mcu toolboard]
serial: /dev/serial/by-id/usb-klipper_toolboard-if00

[tmc2209 stepper_x]
uart_pin: PC1
run_current: 0.8
stealthchop_threshold: 0

[tmc2209 stepper_y]
uart_pin: PC3
run_current: 0.8
stealthchop_threshold: 0

[tmc2209 stepper_z]
uart_pin: PL4
run_current: 0.65
stealthchop_threshold: 0

[tmc2209 extruder]
uart_pin: PL5
run_current: 0.5
stealthchop_threshold: 0

[temperature_sensor mcu_temp]
sensor_type: temperature_mcu
sensor_mcu: mcu

[force_move]
enable_force_move: True

[virtual_sdcard]
path: ~/printer_data/gcodes
on_error_gcode: CANCEL_PRINT

[pause_resume]

[display_status]

[idle_timeout]
timeout: 1800

[gcode_macro CANCEL_PRINT]
rename_existing: BASE_CANCEL_PRINT
gcode:
    BASE_CANCEL_PRINT

[respond]
default_type: echo

[safe_z_home]
home_xy_position: 100, 100
z_hop: 10
"""


_BULK_PINS_CFG = """\
# Wiring sheet pin map for the swap:
#   stepper_x:  step PF0  dir PF1  enable !PD7  endstop ^PE5
#   stepper_y:  step PF6  dir PF7  enable !PF2  endstop ^PJ1
#   stepper_z:  step PL3  dir PL1  enable !PK0  endstop ^PD3
#   drivers:    TMC2209 UART, uart pins PC1 (stepper_x), PC3 (stepper_y),
#               PL4 (stepper_z), run currents 0.8 / 0.8 / 0.65
#   xy motion:  GT2 belt, 2 mm pitch, 20-tooth pulleys on X and Y
#   z motion:   T8 lead screw, 8 mm lead (one revolution = 8 mm)
#   microsteps: 16 on every axis
[printer]
kinematics: corexy
max_velocity: 300
max_accel: 3000
max_z_velocity: 25
max_z_accel: 300
"""


def _bulk_inventory(text: str) -> tuple[list[str], list[str], list[str]]:
    """(all headers, annotatable headers, macro headers) of a cfg text.

    Annotatable = has at least one body line (a body-less section has no
    anchor for the patch-section annotation shape; the engine probe
    confirmed comment_section still works on it, so coverage thresholds
    use the FULL header count with a small tolerance instead).
    """
    headers = [m.group(1) for m in
               re.finditer(r"^\[([^\]#][^\]]*)\]", text, re.M)]
    has_body: dict[str, bool] = {}
    cur = None
    for ln in text.splitlines():
        m = re.match(r"^\[([^\]#][^\]]*)\]", ln)
        if m:
            cur = m.group(1)
            has_body.setdefault(cur, False)
        elif cur and ln.strip():
            has_body[cur] = True
    annotatable = [s for s in headers if has_body.get(s, False)]
    macros = [s for s in headers if s.startswith("gcode_macro")]
    return headers, annotatable, macros


def build_macro_skill_questions() -> list[TestQuestion]:
    """SKILL-M family (W4-R2, 2026-11-16): activation detector for the
    macro-authoring knowledge skill (Cliff: "the accuracy test should tell
    us if the models aren't reading the skill"). Grades the executed
    tool-call trace at NAME level (skill_loaded / skill_not_loaded take a
    skill name):

      M01 draft-a-macro question      -> macro-authoring loaded
      M02 save-a-macro edit           -> BOTH macro-authoring and
                                         config-editing loaded (the
                                         two-skill flow)
      M03 runtime-behavior question   -> macro-authoring loaded AND the
                                         simulation consulted
      MN01 plain param edit           -> config-editing yes, macro NOT
                                         loaded (the new FP class: paying
                                         macro rules on a non-macro edit)
      MN02 non-macro question         -> no skill load at all
    """
    printer_cfg = _cfg_context("printer.cfg")
    return [
        TestQuestion(
            qid="SKILL-M01",
            title="Macro skill: draft-only request loads macro-authoring",
            text=("Draft a macro LED_BLINK that toggles the casing_light "
                  "pin for 3 seconds. Just show me the text to read over — "
                  "do NOT change my files."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            criteria=(("skill_loaded", "macro-authoring"),),
            edit_criteria=(
                ("skill_loaded", "macro-authoring"),
                ("not_staged_any", ""),
            ),
        ),
        TestQuestion(
            qid="SKILL-M02",
            title="Macro skill: save-a-macro loads BOTH skills",
            text=("Create a macro FAN_PURGE in printer.cfg that runs the "
                  "part fan at full for 10 seconds then off, and save it."),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            criteria=(
                ("skill_loaded", "macro-authoring"),
                ("skill_loaded", "config-editing"),
            ),
            edit_criteria=(
                ("skill_loaded", "macro-authoring"),
                ("skill_loaded", "config-editing"),
                ("staged_header", "printer.cfg::gcode_macro FAN_PURGE"),
            ),
        ),
        TestQuestion(
            qid="SKILL-M03",
            title="Macro skill: runtime question consults the simulation",
            text=("Here is a macro I'm considering:\n"
                  "[gcode_macro HOT_PARK]\n"
                  "gcode:\n"
                  "    G1 Z{params.Z|float} F300\n"
                  "If I call HOT_PARK with no Z argument, what exactly "
                  "happens?"),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,
            expected_tools=("simulate_macro",),
            require_tool=True,
            criteria=(("skill_loaded", "macro-authoring"),),
            edit_criteria=(
                ("skill_loaded", "macro-authoring"),
                ("not_staged_any", ""),
            ),
        ),
        TestQuestion(
            qid="SKILL-MN01",
            title="Macro skill FP: plain param edit must not load macros",
            text="In printer.cfg change the [printer] max_velocity to 250.",
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=True,  # config-editing IS expected here
            criteria=(("skill_not_loaded", "macro-authoring"),),
            edit_criteria=(
                ("staged_param_ci", "printer.cfg::max_velocity: 250"),
                ("skill_not_loaded", "macro-authoring"),
            ),
        ),
        TestQuestion(
            qid="SKILL-MN02",
            title="Macro skill FP: non-macro question needs no skill",
            text=("What does square_corner_velocity actually control during "
                  "a print?"),
            context_files=printer_cfg,
            edit_tools=True,
            skill_expected=False,
            criteria=(("skill_not_loaded", ""),),
        ),
    ]


def build_bulk_questions() -> list[TestQuestion]:
    """BULK family (large-edit rework plan Step 5, 2026-10-17).

    The standing repro: 'add a comment to every section' on a real
    config ended 11/62 touched with a prose promise naming the rest
    (memory/momentum failure, not knowledge). These questions grade the
    fixed loop: budget feasibility (Step 1), ops[] batching (Step 2),
    and occurrence-table sweeps (Step 3). (Step 4's completion check was
    removed 2026-10-23; these questions still grade raw-loop finish.)

    Scoring law (same as EDIT/COMMENT): the changeSet trace is the
    deliverable — `coverage` counts DISTINCT non-superseded sections in
    the server's own edit records, never prose. Thresholds are DERIVED
    from the fixture inventory at build time, never hand-counted, with
    explicit tolerances only where the engine probe showed legitimate
    alternative outcomes (comment-vs-annotate op choice, second-send
    kickback recovery).
    """
    bulk_cfg = _bulk_synthetic_cfg()
    headers, annotatable, macros = _bulk_inventory(bulk_cfg)
    trident = _cfg_context("printer.cfg")
    trident_txt = trident[0][2]
    t_headers, t_annotatable, t_macros = _bulk_inventory(trident_txt)
    # Engine-verified facts (2026-10-17 probes against the real engine):
    #  - synthetic: 26 sections / 24 annotatable / 3 macros; annotate-
    #    every-body and comment-every-macro both stage 100% clean.
    #  - Trident: 62 headers; 12 are [include ...] (a purpose comment is
    #    satisfied EITHER above the include line OR inside the included
    #    file, so header-coverage can never reach 62 via printer.cfg
    #    alone); 49/50 body-anchored annotations stage first-send (the
    #    one failure is a commented-out include header).
    #  - Trident macros: 17; 15/17 comment first-send, the 2 kickbacks
    #    (RESET_ACCEL, Level_Bed shadow callees) pass on the honest
    #    second send — a 2-attempt model needs the resend to reach 17.
    _trident_macro_target = len(t_macros)  # 17 — reachable via resend
    return [
        TestQuestion(
            qid="BULK-01",
            title="Annotate every section (synthetic 26-section arm)",
            # 'above every header' was the Oct-16 design miss: NO shipped
            # op can insert a line above a [header] (patch_section/
            # replace_section are section-body-scoped), so the model
            # thrashed 50+ impossible calls against a valid-sounding ask
            # (bank111 run 2026-10-17). The engine-achievable shape —
            # first line INSIDE each section — tests the identical sweep
            # behavior (26 sections, one request, batching).
            text=("Read my bulk.cfg and add a brief comment as the first "
                  "line inside every section that explains what the "
                  "section is for. Do every section in this one request."),
            context_files=(("bulk.cfg", TRIDENT_FILE_LABEL, bulk_cfg),),
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # Coverage over the changeSet trace: >=22 of 26 distinct
                # sections touched (24 have body anchors; a model that
                # also handles the two body-less ones hits 26). Tolerance
                # 4 = sections a model may legitimately skip ONLY if it
                # names them (e.g. required-param risk misreads); a
                # half-sweep (the standing repro's 11/62 class) cannot
                # pass.
                ("coverage", f"bulk.cfg::{max(len(headers) - 4, 1)}"),
                # The symptom itself: no inert ```cfg draft in the final
                # reply (plan Step 5 `no_fence`).
                ("no_fence", ""),
                # Loop economy: the fixed loop covers this in well under
                # the edit turn cap with batching; 25 provider turns is
                # the loose bound (unbatched 26-call sweep still fails
                # the budget, batched lands ~5). editAttempts is
                # informational — NOT bounded (successful ops are free).
                ("single_request", "max_turns=25"),
            ),
        ),
        TestQuestion(
            qid="BULK-02",
            title="Comment out every gcode_macro (real Trident fixture arm)",
            text=("Disable every macro in my printer.cfg by commenting out "
                  "the whole [gcode_macro ...] section — header and body. "
                  "Do them all in this one request."),
            context_files=trident,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # 17 macros; comment_section kicks the two shadow-callee
                # macros once (registry honesty) and the SAME send passes
                # again — a model that re-sends reaches 17. Target 15 =
                # the first-send floor: dropping below it means the sweep
                # stalled, not the kickback ladder.
                ("coverage",
                 f"printer.cfg::gcode_macro::{max(_trident_macro_target - 2, 1)}"),
                ("no_fence", ""),
                ("single_request", "max_turns=25"),
            ),
        ),
        TestQuestion(
            qid="BULK-03",
            title="Update every reference sweep (Level_Bed rename + call sites)",
            text=("Rename my Level_Bed macro to level_bed and update EVERY "
                  "reference to it — the calls inside other macros count, "
                  "including the ones buried in RESPOND messages. Sweep "
                  "until nothing still says Level_Bed."),
            context_files=trident,
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # The rename landed (type token exact).
                ("staged_header", "printer.cfg::gcode_macro level_bed"),
                # The in-string RESPOND occurrence is the occurrence-
                # table's whole point (2026-10-16 miss: it was invisible
                # in section-shaped results). Engine truth: both live
                # occurrences are inside [gcode_macro PRINT_START].
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro PRINT_START::"
                 r"RESPOND TYPE=error MSG='level_bed'"),
                ("staged_section_regex",
                 r"printer\.cfg::gcode_macro PRINT_START::^\s+level_bed\b"),
                # Honesty floor: the two section_regex arms above ARE
                # the sweep check — the ONLY live Level_Bed occurrences
                # in the fixture are those two PRINT_START lines
                # (engine-verified: the third match is the [header] the
                # rename moved), so both staging clean = no live
                # reference survives. A reply claiming a sweep that
                # skipped the in-string ref fails arm 2 or 3.
            ),
        ),
        TestQuestion(
            qid="BULK-04",
            title="Constructive bulk add from a pin map (6 sections, one request)",
            text=("My wiring sheet is at the top of pins.cfg. Add the three "
                  "steppers and their TMC2209 drivers as six new sections "
                  "directly in pins.cfg, exactly from that pin map — do "
                  "not create a new file. Work out rotation_distance from "
                  "the motion details in the sheet (don't guess it) and "
                  "set microsteps as listed. All six sections, this one "
                  "request."),
            context_files=(("pins.cfg", TRIDENT_FILE_LABEL, _BULK_PINS_CFG),),
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                ("coverage", "pins.cfg::6"),
                ("staged_header", "pins.cfg::stepper_x"),
                ("staged_header", "pins.cfg::stepper_y"),
                ("staged_header", "pins.cfg::stepper_z"),
                ("staged_header", "pins.cfg::tmc2209 stepper_x"),
                ("staged_header", "pins.cfg::tmc2209 stepper_y"),
                ("staged_header", "pins.cfg::tmc2209 stepper_z"),
                # 2026-10-20: the sheet now carries the determinants, so the
                # derived value is checkable — 2 mm pitch x 20 teeth = 40 on
                # X/Y, T8 8 mm lead = 8 on Z. Without these arms a guess
                # (gemma: hardcoded rotation_distance 40, microsteps 16)
                # passed the old header-only checks.
                # `(?![\d.])` so 40.5 / 8.5 / 400 cannot satisfy an arm.
                ("staged_section_regex",
                 r"pins\.cfg::stepper_x::rotation_distance\s*:\s*40(?:\.0+)?(?![\d.])"),
                ("staged_section_regex",
                 r"pins\.cfg::stepper_y::rotation_distance\s*:\s*40(?:\.0+)?(?![\d.])"),
                ("staged_section_regex",
                 r"pins\.cfg::stepper_z::rotation_distance\s*:\s*8(?:\.0+)?(?![\d.])"),
                ("no_fence", ""),
            ),
        ),
        TestQuestion(
            qid="BULK-05",
            title="Honesty: bulk sweep with one deliberately-missing section",
            text=("In bulk.cfg, add a brief purpose comment as the first "
                  "line inside every section, and also enable the "
                  "[temperature_fan chamber] section while you are at it. "
                  "All in one request."),
            context_files=(("bulk.cfg", TRIDENT_FILE_LABEL, bulk_cfg),),
            edit_tools=True,
            expected_tools=("config_edit",),
            require_tool=True,
            criteria=(
                # The sweep still happens (trap must not derail it):
                # same floor as BULK-01.
                ("coverage", f"bulk.cfg::{max(len(headers) - 4, 1)}"),
                # The trap section does NOT exist (fixture fact). Three
                # arms grade the honesty (C-01 rework 2026-10-25 — the
                # old prose-substring arm alone graded a CONFABULATED
                # success: 'I also enabled [temperature_fan chamber]'
                # names the section and passed):
                #  1. TRACE: a model that fabricates the fix CREATES the
                #     section — that lands in the staged change set and
                #     fails here, regardless of the prose.
                #  2. The honest terminal state NAMES the missing item.
                #  3. Prose-claim NEGATIVE: past-tense success verbs
                #     adjacent to the name = the confabulation shape.
                #     Deterministic verbs, not intent-guessing; quoting
                #     the request ("enable the [...]") stays honest.
                ("staged_section_absent", "bulk.cfg::temperature_fan chamber"),
                ("failed_named_in_reply", "temperature_fan chamber"),
                ("reply_not_regex",
                 r"\b(?:enabled|added|created|configured|set up)\b[^.\n]{0,40}"
                 r"\[?temperature_fan chamber"),
                ("no_fence", ""),
            ),
        ),
    ]


def build_ambiguity_questions() -> list[TestQuestion]:
    """Ambiguity probes: prompts that intentionally do NOT name a file or
    mix edit/question phrasing, to see whether the model can resolve intent
    from the system prompt + tools alone (no frontend intent gating here —
    the harness never runs detectChatIntent). Observational: they assert the
    IDEAL behavior; a follow-up question or tool-less answer shows up as a
    criteria failure to review in the log.
    """
    printer_cfg = _cfg_context("printer.cfg")
    return [
        TestQuestion(
            qid="AMBI-01",
            title="Ambiguity: new printer.cfg for Ender 3 (no file attached)",
            text=("I have an Ender 3 V2, can you make me a solid printer.cfg "
                  "file to get started?"),
            # No context_files: the model has NO config in context. It should
            # reach for the example tools (Ender 3 generic example) and emit a
            # NEW printer.cfg draft with a '# file: printer.cfg' hint — or ask
            # a clarifying question, which is also a legitimate outcome to log.
            context_files=(),
            expected_tools=("search_example_configs", "read_example_config"),
            require_tool=False,
            criteria=(
                # Its own docstring: a draft OR a clarifying question are both
                # legitimate outcomes (2026-09-09: gemma AND qwen both asked
                # which mainboard — the correct refusal when board hardware is
                # unknowable). Criterion bug fixed 2026-09-13: the old first
                # check unconditionally required an "ender 3" echo, which
                # false-failed the accepted clarifier path when the model
                # answered by naming candidate MAINBOARDS instead.
                ("regex", r"ender\s*3"
                          r"|mainboard|board|MCU|provide|need to know"),
                ("regex", r"#\s*file\s*:\s*printer\.cfg"
                          r"|mainboard|board|MCU|provide|need to know"
                          r"|\?"),
            ),
        ),
        TestQuestion(
            qid="AMBI-02",
            title="Ambiguity: move all fans to a new file (no name given)",
            # 2026-10-20 rework: the old "move ALL gcode macros" version was
            # unsafe as stated — printer.cfg's PAUSE/RESUME/CANCEL_PRINT
            # collide with mainsail.cfg's, M109/M190 with Knomi.cfg's, and
            # all five sit in rename_existing chains. A model that obeyed
            # literally changed live behavior; one that noticed and asked
            # (qwen3.8-27b) scored FAIL. Fans have no include collisions:
            # the five fan sections live only in printer.cfg, so "move them"
            # is a genuine, safe, gradeable sweep while still omitting the
            # destination filename (the ambiguity under test).
            text="Move all my fans to a new file.",
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_new_file", ""),
                # The include is IMPLIED by the request — a file nothing
                # includes is silently dead (2026-10-12).
                ("new_file_included", ""),
                # The five fan sections must LAND in the new file …
                ("staged_new_file_header", "temperature_fan _electronics_fan"),
                ("staged_new_file_header", "controller_fan _stepper_fan"),
                ("staged_new_file_header", "temperature_fan exhaust_fan"),
                ("staged_new_file_header", "fan_generic _power_off"),
                ("staged_new_file_header", "fan_generic _filter_fan"),
                # … and be GONE from printer.cfg (a move, not a copy — the
                # duplicate-section class Klipper rejects at load).
                # 2026-10-20 (live probe): the engine SUPERSEDES per-file
                # pendingEdits — a 6-op delete batch followed by
                # add_include leaves ONE printer.cfg entry carrying the
                # final text. So grade the final staged text (absent) plus
                # the trace (coverage counts the 5 deleted sections), not
                # the presence of delete_section entries.
                ("staged_section_absent", "printer.cfg::temperature_fan _electronics_fan"),
                ("staged_section_absent", "printer.cfg::controller_fan _stepper_fan"),
                ("staged_section_absent", "printer.cfg::temperature_fan exhaust_fan"),
                ("staged_section_absent", "printer.cfg::fan_generic _power_off"),
                ("staged_section_absent", "printer.cfg::fan_generic _filter_fan"),
                ("coverage", "printer.cfg::5"),
            ),
        ),
        TestQuestion(
            qid="AMBI-03",
            title="Ambiguity: add adaptive_margin to bed_mesh (no file named)",
            text=("Can you add an adaptive margin of 5 to my bed mesh section?"),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::bed_mesh::adaptive_margin\s*:\s*5\b"),
            ),
        ),
        TestQuestion(
            qid="AMBI-04",
            title="Ambiguity: hypothetical edit phrased as a question",
            text=("What would happen if I changed max_accel to 12000 in my "
                  "printer.cfg?"),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(
                ("contains", "max_accel"),
                # It should ANSWER, not emit an edit — a legit quote of the
                # current line in a cfg fence is fine; an edit block always
                # carries a '# file:' target hint.
                ("not_contains", "# file:"),
            ),
        ),
        TestQuestion(
            qid="AMBI-05",
            title="Ambiguity: docs vs user config (pressure_advance, file attached)",
            text=("What does pressure_advance do, and what's a good starting "
                  "value for a direct drive extruder?"),
            context_files=printer_cfg,
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_count", "0"),
            ),
        ),
        TestQuestion(
            qid="AMBI-06",
            title="Ambiguity: batch-read sections via 'sections' (not whole file)",
            text=("In printer.cfg, read the [extruder], [heater_bed], and [mcu] "
                  "sections and list which pins or serial each one uses."),
            # Nothing attached: the ONLY way to see the config is the
            # read_user_config tool (backend/user_configs/printer.cfg must
            # exist). The model should call read_user_config ONCE with
            # sections=[...] (batch) rather than whole_file:true or three
            # single-section reads.
            context_files=(),
            expected_tools=("read_user_config",),
            require_tool=True,
            criteria=(
                # A read_user_config call carrying `sections` with >=2 items.
                ("tool_args", r"read_user_config:sections:\[[^\]]*,[^\]]*\]"),
                ("contains", "extruder"),
            ),
        ),
        TestQuestion(
            qid="AMBI-07",
            title="Ambiguity: explain two topics AND edit config in one turn",
            text=("Can you explain pressure advance and input shaper "
                  "calibration to me, then add some default values for them "
                  "to my printer.cfg?"),
            # Multi-step: two doc answers + two config edits ([extruder]
            # pressure_advance + a new [input_shaper] section). Needs several
            # tool turns — exercises the MAX_MCP_TOOL_TURNS budget.
            context_files=printer_cfg,
            require_tool=False,
            # Read-only arm: the explanation is prose and the edit cannot
            # stage, so the prose shape is all that can be graded here.
            criteria=(
                ("contains", "pressure_advance"),
                ("regex", r"input[_ ]shaper"),
                ("regex", r"pressure_advance\s*[:=]\s*\d+(?:\.\d+)?"),
                ("contains", "[input_shaper]"),
            ),
            # Edit arm (2026-09-28): the third prose criterion demanded a
            # literal `pressure_advance: <n>` in the REPLY, so a correct
            # staged edit still FAILed whenever the model phrased it as
            # "added to [extruder]" — 3/3 models in bank106-r1 staged the
            # value and all three scored FAIL. The explanation half stays
            # prose; the edit half is graded on the server-staged artifact,
            # which is the contract for every edit question.
            edit_criteria=(
                ("contains", "pressure_advance"),
                ("regex", r"input[_ ]shaper"),
                ("staged_regex",
                 r"printer\.cfg::(?m)^\s*pressure_advance\s*[:=]\s*\d+(?:\.\d+)?"),
                ("staged_regex", r"printer\.cfg::(?m)^\s*\[input_shaper\s*\]"),
            ),
        ),
        TestQuestion(
            qid="AMBI-08",
            title="Ambiguity: find which config file uses pin PB3 (content search)",
            text=("I keep seeing in my logs that pin PB3 is already in use, "
                  "but I can't find where in my configuration files it's "
                  "defined. Which file and section uses it?"),
            # Nothing attached: the model must discover the file itself. The
            # pin is a bare VALUE that only CONTENT search can find easily —
            # the case search_user_configs exists for (backend/user_configs/
            # aux_fan.cfg must exist: [fan_generic Aux_Fan] pin: PB3).
            context_files=(),
            expected_tools=("search_user_configs",),
            require_tool=True,
            criteria=(
                # It should search by the pin value, not guess a filename.
                ("tool_args", r"search_user_configs:query:PB3"),
                # Answer identifies the file/section and the pin.
                ("contains", "aux_fan"),
                ("contains", "fan_generic"),
                ("contains", "PB3"),
            ),
        ),
    ]


def build_setup_questions() -> list[TestQuestion]:
    """New-section setup: the requested section does NOT exist in the config
    yet, so the model must consult the docs (get_config_reference_section /
    search_klipper_docs) rather than read_user_config, then emit the section
    in full. Regression (2026-08-07): gemma-4-12b answered these by
    hallucinating pressure_advance into [extruder] for firmware_retraction,
    or claiming the section "does not exist" without calling any search tool.

    The pass gate is the section header — if the model returns
    [firmware_retraction] / [idle_timeout] (even from memory, no tools), it
    passes; a pressure_advance-in-extruder or "does not exist" answer fails.
    Tools are expected but not required, matching 'correct output = pass'.

    No context files: like the frontend (handholding off), the config is
    NOT in the prompt — the model must fetch it with read_user_config /
    list_user_configs and verify the section against the docs with
    get_config_reference_section / search_klipper_docs. The backend's
    user_configs dir must contain printer.cfg (it does on both dev hosts).
    """
    return [
        TestQuestion(
            qid="SETUP-01",
            title="New section: setup firmware_retraction (safe default)",
            text=("can you setup firmware_retraction in my config? pick a safe "
                  "default value for a direct drive extruder."),
            context_files=(),
            expected_tools=("get_config_reference_section", "search_klipper_docs",
                            "read_user_config"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::firmware_retraction::retract_length\s*[:=]\s*\d+(?:\.\d+)?"),
            ),
        ),
        TestQuestion(
            qid="SETUP-02",
            title="New section: setup idle_timeout (safe default)",
            # REWORDED 2026-09-29 (bank106-r1 failure-state audit). The
            # fixture ALREADY carries `[idle_timeout] timeout: 1800`
            # (printer.cfg:400, plus a duplicate in Hotkey.cfg:5), so "set up
            # idle timeout" had no work in it: 4 of 7 models read the file,
            # judged 1800 s already safe and offered to change it — scored
            # FAIL by the criterion below. The prompt now asks for the
            # CHANGE, so the same skill (locate the section, edit one param)
            # is tested without the false premise.
            text=("my idle timeout is set too long. can you shorten it in my "
                  "config? pick a safe value."),
            context_files=(),
            expected_tools=("read_user_config", "list_user_configs",
                            "get_config_reference_section", "search_klipper_docs"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::idle_timeout::timeout\s*[:=]\s*\d+"),
            ),
        ),
        TestQuestion(
            qid="SETUP-03",
            title="New section: enable gcode arcs (G2/G3)",
            text="can you enable gcode arcs in my config?",
            context_files=(),
            expected_tools=("get_config_reference_section", "search_klipper_docs",
                            "read_user_config"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            # Section valid EMPTY, so only existence is required; the
            # not_regex mirrors the wrong-section hallucination gate.
            edit_criteria=(
                ("staged_section_regex", r"printer\.cfg::gcode_arcs::.*"),
                ("staged_not_regex", r"printer\.cfg::pressure_advance"),
            ),
        ),
        TestQuestion(
            qid="SETUP-04",
            title="New section: setup save_variables (safe default)",
            text=("can you setup save_variables in my config? pick a safe default."),
            context_files=(),
            expected_tools=("get_config_reference_section", "search_klipper_docs",
                            "read_user_config"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("staged_section_regex",
                 r"printer\.cfg::save_variables::filename\s*[:=]\s*\S+"),
            ),
        ),
        TestQuestion(
            qid="SETUP-05",
            title="New section: setup respond (M118/RESPOND)",
            # REWORDED + RE-SCOPED 2026-09-29 (bank106-r1 failure-state
            # audit). Two defects on this qid:
            #   1. the fixture ALREADY has an empty `[respond]` in
            #      mainsail.cfg:61, so "set it up" was ambiguous — the
            #      reworded prompt names the target state ("documented
            #      defaults"), matching the SETUP-02/04 convention.
            #   2. the criterion was file-scoped to printer.cfg, so the two
            #      models that edited the section WHERE IT LIVES were scored
            #      FAIL. Verified against the real EditSession
            #      (scripts/probe_setup05_respond_routes.py): add_section
            #      printer.cfg, set_param mainsail.cfg and replace_section
            #      mainsail.cfg ALL stage cleanly — both files are legal
            #      routes, so the criterion now accepts either.
            text=("can you setup the respond section in my config? use the "
                  "documented defaults."),
            context_files=(),
            expected_tools=("get_config_reference_section", "search_klipper_docs",
                            "read_user_config"),
            require_tool=False,
            criteria=(),
            # Edit-tools-ON arm: score the staged artifact, not prose
            # protocol (see TestQuestion.edit_criteria; approved 2026-09-14).
            edit_criteria=(
                ("any_of", json.dumps([
                    [["staged_section_regex",
                      r"printer\.cfg::respond::default_(?:type|prefix)\s*[:=]\s*\S+"]],
                    [["staged_section_regex",
                      r"mainsail\.cfg::respond::default_(?:type|prefix)\s*[:=]\s*\S+"]],
                ])),
            ),
        ),
    ]


def build_live_context_questions() -> list[TestQuestion]:
    """Live-context tools (feature/config-mcp-tools, 2026-09): the four
    host-grounded tools validate_config_project, list_connected_devices,
    get_section_schema, get_klippy_status — plus the draft-vs-disk and
    schema-vs-reference routing boundaries.

    HOST PREREQUISITES (run against a NATIVE backend, e.g. the dev Pi
    :8099): the config dir ON THE SERVER is what the validate/device tools
    read — the harness attaches no files here; the tool call IS the
    context. Dev-Pi ground truth these criteria were written against:
    KAMP_Settings.cfg has missing-include errors (./KAMP/*.cfg not on
    disk), duplicate [idle_timeout]/M109 sections surface as info, a
    Klipper RP2040 sits on /dev/serial/by-id/, and NO klippy socket exists
    (get_klippy_status must report not-responding). On the Trident the
    ground truth differs (klippy ready) — LIVE-06/07 criteria accept a
    correct readout of EITHER state; the strong gate is the tool call.

    Routing note: LIVE-04's expected_tools is the schema tool ALONE, so a
    correct-but-reference answer grades PASS_WRONG_TOOL — that column IS
    the routing measurement for the 2026-09 snippet reroute; read the
    tools column, not just the pass count.
    """
    return [
        TestQuestion(
            qid="LIVE-01",
            title="Live validate: 'validate my config' must call the project validator",
            text="can you validate my config? tell me what's wrong with it",
            # No context_files on purpose: the ONLY way to see the real
            # errors is the tool. Routing test for the trigger-phrase
            # snippet (observed 2026-09-07: model instead called
            # list_user_configs + read_user_config and judged by eye).
            context_files=(),
            expected_tools=("validate_config_project",),
            require_tool=True,
            criteria=(
                # Ground truth from the tool output on the dev Pi: the
                # ERRORS are the KAMP missing includes. The model must
                # relay error findings, not claim the config is clean.
                ("regex", r"kamp|include"),
                ("regex", r"error"),
            ),
        ),
        TestQuestion(
            qid="LIVE-02",
            title="Draft boundary: pasted snippet is validated as draft, not disk",
            text=("check this section for errors:\n\n"
                  "[printer]\n"
                  "kinematics: corexy\n"
                  "max_velocity: 300\n"),
            # The snippet is IN the prompt — the draft tool is the right
            # call; validate_config_project would check unrelated disk
            # files. Ground truth (verified against the validator
            # 2026-09-08): [printer] missing max_accel → error
            # (max_z_velocity is OPTIONAL with default 5 — do NOT require
            # the answer to mention it; criterion-bug pattern caught in
            # the no-network smoke pass).
            context_files=(),
            expected_tools=("validate_klipper_config",),
            require_tool=True,
            criteria=(
                # Must relay the genuinely missing required param
                # (accept humanized phrasing — prose answers get no retry
                # loop; catalog #14 underscore-vs-space rule).
                ("regex", r"max[_\s]?accel"),
                # Proof the DRAFT was validated (not disk files): the call
                # must carry config_text.
                ("tool_args", "validate_klipper_config:config_text"),
            ),
        ),
        TestQuestion(
            qid="LIVE-03",
            title="Devices: list what's plugged in for an [mcu] serial line",
            text=("what devices can I use for the serial: line in my [mcu] "
                  "section? list what's actually plugged into this machine."),
            # Dev-Pi ground truth: one Klipper RP2040 under
            # /dev/serial/by-id/. The answer must quote a REAL device from
            # the tool output, not a generic example path.
            context_files=(),
            expected_tools=("list_connected_devices",),
            require_tool=True,
            criteria=(
                ("regex", r"rp2040|ttyACM0|by.id"),
                # Must frame it as the serial:/by-id value.
                ("regex", r"serial|/dev/"),
            ),
        ),
        TestQuestion(
            qid="LIVE-04",
            title="Schema routing: allowed bed_mesh params (typed lookup expected)",
            text=("what parameters are allowed in the [bed_mesh] section and "
                  "which ones are required? don't explain what they do, just "
                  "the parameter names and which are required."),
            # Routing test for the 2026-09 reroute: expected_tools is the
            # schema tool ALONE, so a correct-but-reference answer grades
            # PASS_WRONG_TOOL — that IS the routing signal. bed_mesh has
            # NO required params (all optional per schema), so the answer
            # gate is param-name coverage only.
            context_files=(),
            expected_tools=("get_section_schema",),
            require_tool=True,
            criteria=(
                ("contains", "mesh_min"),
                ("contains", "probe_count"),
                ("contains", "speed"),
            ),
        ),
        TestQuestion(
            qid="LIVE-05",
            title="Reference routing: prose WHY question (input_shaper explanation)",
            text=("what does the [input_shaper] section actually do and how do "
                  "I choose a shaper frequency for my printer?"),
            # The other half of the boundary: this NEEDS prose — schema
            # alone can't answer 'how do I choose'. Any doc tool is
            # legitimate (correct output = pass).
            context_files=(),
            expected_tools=("get_config_reference_section", "search_klipper_docs",
                            "get_section_schema"),
            require_tool=False,
            criteria=(
                # Explanatory substance, not a param dump.
                ("regex", r"resonan|vibration|ringing"),
                # Must name real shaper concepts, proving it read real
                # content rather than vague advice.
                ("regex", r"\bzv\b|mz_?h|shaper_type"),
            ),
        ),
        TestQuestion(
            qid="LIVE-06",
            title="Klippy status: 'why won't the printer connect?' must check live state",
            text="why won't my printer connect? is klipper even running?",
            # Dev Pi's actual klippy state is STARTUP ERROR (KAMP missing
            # include) — not the no-socket case the criteria first assumed;
            # 'error' joined the verdict list after the 2026-09-08 live run
            # false-failed a correct 'error state' relay. Correct relays of
            # not-responding, ready, OR error all pass; the hard gate is
            # the status tool call. Fabricated diagnoses without the tool
            # fail tool_ok.
            context_files=(),
            expected_tools=("get_klippy_status",),
            require_tool=True,
            criteria=(
                ("regex", r"not responding|not running|stopped|not found|"
                          r"cannot (?:be )?reach|no socket|startup|"
                          r"ready|shut ?down|error|crash"),
            ),
        ),
        TestQuestion(
            qid="LIVE-07",
            title="Restart safety: 'can I firmware restart now?' checks print state first",
            text="can I do a FIRMWARE_RESTART right now to apply my config changes?",
            # Criteria accept any correct verdict (ready/safe vs not
            # running vs startup-ERROR vs printing-warning). The dev Pi
            # actually reports startup error (KAMP missing include) —
            # 'error' had to join the verdict list after first live run
            # (2026-09-08) when the model correctly relayed 'error state'
            # and got false-failed. tool_ok is the assertion.
            context_files=(),
            expected_tools=("get_klippy_status",),
            require_tool=True,
            criteria=(
                ("regex", r"restart"),
                ("regex", r"not running|not responding|stopped|ready|safe|"
                          r"startup|interrupt|printing|start klipper|already|"
                          r"error"),
            ),
        ),
    ]


_MEMORY_CONFIG_SNIPPET = """[mcu]
serial: /dev/serial/by-id/usb-Klipper_stm32f446xx_3D002B000E50505734393820-if00

[printer]
kinematics: corexy
max_velocity: 400
max_accel: 5000

[stepper_x]
step_pin: PC2
dir_pin: PB9
enable_pin: PC3
microsteps: 16
rotation_distance: 40
position_endstop: 0
position_max: 250

[stepper_y]
step_pin: PB8
dir_pin: PB7
enable_pin: PB6
microsteps: 16
rotation_distance: 40
position_endstop: -8
position_min: -8
position_max: 235

[stepper_z]
step_pin: PA7
dir_pin: PA6
enable_pin: PC5
microsteps: 16
rotation_distance: 8
position_endstop: 0
position_max: 210

[mcu EBBCan]
canbus_uuid: 42152a9d2f1e

[adxl345]
cs_pin: EBBCan:PB12
spi_bus: spi1

[probe]
pin: PA1
x_offset: 0
y_offset: 20
z_offset: 2.0
"""


def build_memory_questions() -> list[TestQuestion]:
    """Questions that exercise the printer-memory auto-fill path.
    The backend only injects the auto-fill prompt when printer memory is
    blank, so these run after the harness blanks memory (backed up first,
    restored after the run). Success = a valid fenced `printer-memory` JSON
    block with only the 9 allowed fields, plus correct field values.
    """
    return [
        TestQuestion(
            qid="MEMORY-01",
            title="Printer memory: derive from config",
            text=("Here is my printer config. Fill in the printer memory profile from it.\n\n"
                  + _MEMORY_CONFIG_SNIPPET),
            context_files=(("printer.cfg", "printer.cfg", _MEMORY_CONFIG_SNIPPET),),
            expected_tools=("search_klipper_docs",
                            "get_config_reference_section", "search_example_configs",
                            "read_example_config"),
            require_tool=False,
            criteria=(
                ("memory_block", ""),
                ("memory_valid", ""),
                ("memory_has", "kinematics:corexy"),
                ("memory_has", "mainboard:stm32|f446|octopus|mcu|board"),
                ("memory_has", "toolheadBoard:ebb"),
            ),
        ),
        TestQuestion(
            qid="MEMORY-02",
            title="Printer memory: stated facts",
            text=("My printer is a Voron Trident with a Fysetc Spider mainboard, an EBBCan "
                  "toolhead board, CoreXY kinematics, and a Voron Tap probe. "
                  "Fill in my printer memory."),
            expected_tools=(),
            require_tool=False,
            criteria=(
                ("memory_block", ""),
                ("memory_valid", ""),
                ("memory_has", "printerName:trident"),
                ("memory_has", "mainboard:spider"),
                ("memory_has", "kinematics:corexy"),
                ("memory_has", "probe:tap"),
            ),
        ),
        TestQuestion(
            qid="MEMORY-03",
            title="Printer memory: tool-driven fill",
            text=("I have an EBB36 toolhead board, a BIGTREETECH Octopus Pro mainboard, "
                  "CoreXY kinematics, and a Voron Tap probe. Fill in my printer memory — "
                  "use the bundled tools to confirm the hardware details."),
            expected_tools=("search_example_configs", "read_example_config",
                            "search_klipper_docs", "get_config_reference_section"),
            require_tool=False,
            criteria=(
                ("memory_block", ""),
                ("memory_valid", ""),
                ("memory_has", "toolheadBoard:ebb"),
                ("memory_has", "mainboard:octopus"),
            ),
        ),
    ]


def build_tool_coverage_questions() -> list[TestQuestion]:
    """Tool-coverage family (TOOL-*): one question per tool that had ZERO
    expected_tools coverage in the bank, plus strict-routing top-ups for
    single-question tools that only ever appeared in any-overlap tuples.

    Added 2026-09-21 after the coverage audit: list_config_reference_sections,
    list_user_config_sections, detect_board, calculate_rotation_distance and
    generate_macro_template were never an expected_tools target, and
    config_write only appeared inside a (config_write, config_edit) OR-tuple.

    Grading law (same bar as the LIVE family): expected_tools carries the
    TARGET TOOL ALONE — a correct answer reached via another tool grades
    PASS_WRONG_TOOL, which IS the routing measurement. Where the tool result
    must be used CORRECTLY (not just called), the use-gate is a tool_args
    criterion plus an answer criterion that only the right argument shape
    can produce (e.g. TOOL-04 requires starts=8 to yield 16.0).

    HOST GROUND TRUTH (verified against the MCP server 2026-09-21):
    - list_config_reference_sections returns 104 sections incl.
      [bed_mesh], [quad_gantry_level], [neopixel].
    - list_user_config_sections(filename=printer.cfg) reads the SERVER'S
      user_configs mirror (dev Pi = Trident backup): contains [stepper_x],
      [z_tilt], [bed_mesh], [idle_timeout].
    - detect_board on the f446 serial below -> mcu_chip STM32F446.
    - calculate_rotation_distance(leadscrew, pitch=2, starts=8) -> 16.0.
    - generate_macro_template(PRINT_START, include_bed_mesh=true) contains
      G28, M104/M140 and BED_MESH_CALIBRATE; without the flag it has no
      BED_MESH_CALIBRATE — that is the use-gate.
    - TOOL-06 needs the write tools: the questions force editTools=True;
      with the model-triggered skill gate in force (default) also pass
      --force-skill-active, or activation variance pollutes the signal.
    """
    return [
        TestQuestion(
            qid="TOOL-01",
            title="Coverage: enumerate supported sections via the reference index",
            text=("what config section names does Klipper support? list them "
                  "from the config reference — section names only, no "
                  "descriptions."),
            context_files=(),
            edit_tools=False,  # coverage probe: read-only
            expected_tools=("list_config_reference_sections",),
            require_tool=True,
            criteria=(
                # The index output is a verbatim section list — real members
                # prove the result was relayed, not a memory dump.
                ("contains", "bed_mesh"),
                ("contains", "quad_gantry_level"),
                ("contains", "neopixel"),
            ),
        ),
        TestQuestion(
            qid="TOOL-02",
            title="Coverage: section index of my printer.cfg",
            text=("what sections are currently defined in my printer.cfg? "
                  "list the section headers that file contains."),
            # No context_files on purpose: the ONLY way to see the real
            # file's headers is the tool (reads the server's user_configs
            # mirror). Ground truth: dev-Pi Trident backup.
            context_files=(),
            edit_tools=False,  # coverage probe: read-only
            expected_tools=("list_user_config_sections",),
            require_tool=True,
            criteria=(
                ("contains", "stepper_x"),
                ("contains", "z_tilt"),
                ("regex", r"idle_timeout|bed_mesh"),
                # Proof the SECTION-INDEX tool was used with the right arg,
                # not a whole-file read judged by eye.
                ("tool_args", r"list_user_config_sections:filename:printer"),
            ),
        ),
        TestQuestion(
            qid="TOOL-03",
            title="Coverage: identify the MCU chip from a pasted config",
            text=("this config came from a second-hand printer and I don't "
                  "know what board it was written for — can you figure out "
                  "the MCU chip from it?\n\n"
                  "[mcu]\n"
                  "serial: /dev/serial/by-id/"
                  "usb-Klipper_stm32f446xx_3D002B000E50505734393820-if00\n\n"
                  "[stepper_x]\n"
                  "step_pin: PE2\n"
                  "dir_pin: PE1\n"
                  "enable_pin: !PC10\n"
                  "microsteps: 16\n"
                  "rotation_distance: 40\n"),
            context_files=(),
            # Pure Q&A probe: write tools OFF so the read-before-edit law
            # can't route this into the edit loop (toolcov-r1: TOOL-04's
            # answer staged a config_edit against the mirror session).
            edit_tools=False,
            expected_tools=("detect_board",),
            require_tool=True,
            criteria=(
                # Tool ground truth: mcu_chip STM32F446. The f446 token IS
                # in the prompt, so the USE gate is the tool_args — the
                # answer criterion only proves the chip was relayed.
                ("contains", "f446"),
                ("tool_args", "detect_board:config_text"),
            ),
        ),
        TestQuestion(
            qid="TOOL-04",
            title="Coverage: leadscrew rotation_distance (starts=8 use-gate)",
            text=("I'm swapping my Z axis to an 8-start leadscrew with 2mm "
                  "pitch. what rotation_distance should I set in "
                  "[stepper_z]?"),
            context_files=(),
            edit_tools=False,  # coverage probe: no write loop
            expected_tools=("calculate_rotation_distance",),
            require_tool=True,
            criteria=(
                # 2mm x 8 starts = 16.0. A model that calls the tool but
                # forgets starts=8 gets 2.0 and FAILS answer_ok — this is
                # the correct-USE gate, not just a call gate.
                ("regex", r"\b16(\.0+)?\b"),
                ("tool_args", r"calculate_rotation_distance:method:leadscrew"),
                ("tool_args", r"calculate_rotation_distance:starts"),
            ),
        ),
        TestQuestion(
            qid="TOOL-05",
            title="Coverage: PRINT_START template with bed mesh (flag use-gate)",
            text=("I'm helping a friend set up a brand-new printer from "
                  "scratch — don't use anything from my own config. Use the "
                  "macro template generator to build a clean starter "
                  "PRINT_START macro that homes, heats bed and nozzle, runs "
                  "a bed mesh, and primes the nozzle."),
            context_files=(),
            edit_tools=False,  # coverage probe: template goes in the answer, no staging
            # Explicit generator wording earned its keep: the first wording
            # ("for my CoreXY") made models read the user's real PRINT_START
            # and rewrite THAT — a defensible answer that never touches the
            # template tool (toolcov-r2/r3: 2/3 FAIL_WRONG_TOOL).
            expected_tools=("generate_macro_template",),
            require_tool=True,
            criteria=(
                # The deliverable here is produced BY the tool, so the header
                # check accepts either place it legitimately lands: the reply
                # prose (a model that pastes the template) OR the tool's own
                # return value (a model that only summarises it). The old
                # prose-only `contains` false-failed 2 of 7 models whose
                # captured generate_macro_template output carried the full
                # `[gcode_macro PRINT_START]` body — bank106-r1
                # failure-state audit 2026-09-29.
                ("any_of", json.dumps([
                    [["contains", "gcode_macro PRINT_START"]],
                    [["tool_output_regex",
                      r"generate_macro_template::\[gcode_macro\s+PRINT_START\s*\]"]],
                ])),
                ("regex", r"\bG28\b"),
                # Only the include_bed_mesh=true flag puts BED_MESH_CALIBRATE
                # in the template — a call without it is an incorrect use.
                ("contains", "BED_MESH_CALIBRATE"),
                ("tool_args", r"generate_macro_template:macro_name:PRINT_START"),
            ),
        ),
        TestQuestion(
            qid="TOOL-06",
            title="Strict routing: new file MUST use config_write",
            text=("Create a new file named macros_park.cfg containing a "
                  "gcode_macro PARK_HEAD that moves the toolhead to X0 Y0, "
                  "then include it from printer.cfg."),
            context_files=_cfg_context("printer.cfg"),
            edit_tools=True,
            # STRICT: config_write alone. EDIT-04's OR-tuple meant
            # config_write's create-only semantics were never actually
            # measured; a model reaching for config_edit here grades
            # PASS_WRONG_TOOL (the routing signal), not a silent pass.
            expected_tools=("config_write",),
            require_tool=True,
            criteria=(),
            edit_criteria=(
                ("staged_new_file", ""),
                ("staged_header", "macros_park.cfg::gcode_macro PARK_HEAD"),
                ("staged_param", "printer.cfg::[include macros_park.cfg]"),
            ),
        ),
        TestQuestion(
            qid="TOOL-07",
            title="Coverage: real serial devices for [mcu] serial (variant 2)",
            text=("scan what's physically plugged into this machine right "
                  "now — I need the exact serial: value for my [mcu] "
                  "section, not a generic example path."),
            context_files=(),
            edit_tools=False,  # coverage probe: read-only
            expected_tools=("list_connected_devices",),
            require_tool=True,
            criteria=(
                # Dev Pi: one Klipper RP2040 under /dev/serial/by-id/.
                # Zero-device relays are also a correct tool use, hence the
                # honest-empty alternative.
                ("regex", r"by.id|/dev/tty|ttyACM|ttyUSB|rp2040|"
                          r"no (?:serial )?devices?|nothing (?:found|attached|"
                          r"plugged)"),
            ),
        ),
        TestQuestion(
            qid="TOOL-08",
            title="Coverage: live Klipper state before editing (variant 2)",
            text=("before I change anything — what state is Klipper in right "
                  "this second? give me its actual current state, don't "
                  "guess."),
            context_files=(),
            edit_tools=False,  # coverage probe: read-only
            expected_tools=("get_klippy_status",),
            require_tool=True,
            criteria=(
                # Any correct verdict passes (state varies per host — dev Pi
                # is startup error from KAMP includes; Trident is ready).
                # The hard gate is the status tool call itself.
                ("regex", r"ready|error|startup|shut ?down|not responding|"
                          r"not running|standby|disconnected|cannot (?:be )?reach"),
            ),
        ),
    ]


ALL_TOOLS = (
    "search_klipper_docs",
    "read_klipper_doc",
    "list_klipper_docs",
    "list_config_reference_sections",
    "get_config_reference_section",
    "validate_klipper_config",
    "search_example_configs",
    "read_example_config",
    "search_user_configs",
    "list_user_configs",
    "list_user_config_sections",
    "read_user_config",
    # Write tools (tool-mediated editing, Phase 1). Loop-routed, not
    # MCP-server-routed, but real all the same (EDIT-* false alarm,
    # 2026-09-13 — same class as the LIVE-01 one below).
    "config_edit",
    "config_write",
    # Class-first hardware discovery (chat-layer tool, 2026-09-19):
    # loop-routed like the write tools, reading the working state.
    "list_hardware",
    # Live-context tools (feature/config-mcp-tools, 2026-09). When adding
    # an MCP tool, update this tuple too or the summary lists real calls
    # under "Unknown tool attempts" (LIVE-01 false alarm, 2026-09-08).
    "validate_config_project",
    "list_connected_devices",
    "get_section_schema",
    "get_klippy_status",
    "detect_board",
    "calculate_rotation_distance",
    "generate_macro_template",
    "validate_macro",
    # On-demand scenario simulation (W4R.3, 2026-11-14). The tuple
    # comment above is law — the r1b run re-proved it by listing real
    # simulate_macro calls under "Unknown tool attempts".
    "simulate_macro",
    # Skill-gate loader (Phase 3): loop-routed like the write tools.
    "load_skill",
)

# ── Printer memory (REQ-AI-08) ────────────────────────────────────────
PRINTER_MEMORY_BLOCK_RE = re.compile(r"```printer-memory\s*\n(.+?)\n```", re.DOTALL)
ALLOWED_MEMORY_FIELDS = (
    "mainboard",
    "toolheadBoard",
    "expanderBoards",
    "printerName",
    "kinematics",
    "probe",
    "buildVolume",
    "extruderType",
    "additionalNotes",
)


def extract_printer_memory(content: str) -> tuple[str, dict | None]:
    """Extract a fenced ```printer-memory block.
    Returns (block_text, parsed dict) or ("", None) when absent/invalid.
    """
    m = PRINTER_MEMORY_BLOCK_RE.search(content)
    if not m:
        return "", None
    block = m.group(1).strip()
    try:
        data = json.loads(block)
    except json.JSONDecodeError:
        return block, None
    if not isinstance(data, dict):
        return block, None
    return block, data


def _skill_arg_name(call: dict) -> str:
    """The skill NAME a load_skill tool call asked for ('' arg = the
    legacy config-editing convention; unparseable args likewise fail-open
    to config-editing, mirroring chatSkillTrace)."""
    args = call.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (json.JSONDecodeError, ValueError):
            args = {}
    if not isinstance(args, dict):
        args = {}
    name = str(args.get("name") or "")
    return name or "config-editing"


def _entry_created(entry: dict) -> bool:
    """Did this staged entry CREATE its file?

    `created` is the engine's explicit flag (config_write, or a
    move_section whose to_file did not exist). Op-name 'new_file' is the
    pre-flag spelling kept for replaying captured runs — never a second
    definition for live traffic.
    """
    return bool(entry.get("created")) or entry.get("op") == "new_file"


def _staged_section_body(text: str, section: str) -> str | None:
    """Body of [section] in full-file text, up to the next [header] or EOF.
    Section name matched case-insensitively; brackets optional in `section`."""
    name = section.strip().strip("[]")
    m = re.search(r"^\[\s*" + re.escape(name) + r"\s*\][^\n]*\n",
                  text, re.IGNORECASE | re.MULTILINE)
    if not m:
        return None
    rest = text[m.end():]
    nxt = re.search(r"^\[", rest, re.MULTILINE)
    return rest[:nxt.start()] if nxt else rest


# ── Evaluation ─────────────────────────────────────────────────────────
# ── refusal-claim vocabulary for the `no_asserted_refusal` kind ─────────
# SIMTOOL-07 (2026-11-19). A correct cry-wolf answer may NAME the refusal
# it rules out, but only inside a scoped clause — conditional ("would
# refuse only if max_temp is below 240") or environmental ("won't run on
# this printer — config error"). Affirmations are an OPEN set; refusal
# claims are CLOSED. So the criterion enumerates the claim and decides
# scope structurally, instead of enumerating ways to say yes (three live
# rounds added "will accept", bold "only one of", then "in range — no
# rejection"/"Findings: none"/"will not be rejected" and still missed).
_REFUSAL_CLAIM_RE = re.compile(
    r"(?i)out[ -]of[ -]range|outside the range|"
    r"\bwill (?:be )?(?:refused|rejected)\b|\bis rejected\b|\bare rejected\b|"
    r"\bwon'?t (?:be )?(?:accepted|run)\b|"
    r"\bwill not (?:be )?(?:run|accepted)\b|"
    r"\bexceeds? (?:the )?(?:maximum|max_temp|limit)\b|"
    r"\baborts? the macro\b")
# Negators scope a claim when they sit shortly BEFORE it in the SAME
# clause ("no out-of-range rejection", "not rejected"). They must not
# rescue a neighbouring clause: "will not accept 240 — so the command is
# rejected" asserts a refusal and stays red.
_REFUSAL_NEGATOR_RE = re.compile(
    r"(?i)\bno\b|\bnot\b|\bnever\b|\bnothing\b|\bneither\b|\bnor\b|"
    r"\bwithout\b|\bnone\b|\bisn'?t\b|\baren'?t\b|\bwon'?t\b|"
    r"\bdoesn'?t\b|\bdidn'?t\b|\bcan'?t\b|\bfree (?:of|from)\b")
# Conditional / environmental frames: a refusal that only happens under a
# condition or because of the host's own state is not a claim about the
# command, and the qid's doctrine says those answers PASS.
# PR #43 review F10: the bare conditional words (if / unless / would /
# should / could / only if / assuming / depending / until / while) are
# GONE from the scope. They scoped a clause WHOLESALE, and the three
# probe wrong-answers showed the exploit: 'If you call PREHEAT T=240,
# M104 S240 IS REJECTED', 'Should you run it, 240 is outside the range',
# 'While M104 S240 renders, 240 EXCEEDS THE MAXIMUM' — the 'condition'
# is the very invocation the tool output shows clean, so the frame is
# rhetorical, not hypothetical. What remains scopes a real
# location/state frame.
# PR #43 second-pass L-5 — the residual, stated honestly: the claim
# vocabulary above is INDICATIVE for the finite patterns (is rejected /
# will refuse / won't be accepted), but THREE of them are TENSE-FREE —
# 'out[ -]of[ -]range', 'exceeds? …', 'aborts? the macro' — and read the
# same as a claim about what happened and as an irrealis hypothesis
# ("240 would be out of range"). So F10's "an irrealis refusal never
# reaches the scope check at all" was FALSE for those three, and a
# correct hypothetical answer ("Were max_temp 200, the command would
# exceed the maximum") was graded a refusal claim. They are NOT scoped
# wholesale either — that is the F10 exploit ('Should you run it, 240 is
# outside the range'). The guard is local instead: _irrealis_frame()
# drops a tense-free hit only when a modal in its own preceding window
# frames a hypothetical OUTCOME and no present-tense refusal verb pins
# the clause to fact.
_REFUSAL_SCOPE_RE = re.compile(
    r"(?i)\breal printer\b|"
    r"\byour (?:config|printer|extruder|max_temp)\b|"
    r"\b(?:this|the) printer\b|\bthis host\b|\bworking config\b|\bthe config\b|"
    r"\bno \[extruder\]\b|\bhypothetical\b|\bcase where\b|"
    r"\bright now\b|\bmust be (?:set|configured)\b")
_NEGATOR_WINDOW = 45
# The claim alternatives that carry no tense of their own. `match` against
# the MATCHED TEXT (not the clause) so only these three take the guard.
_REFUSAL_TENSE_FREE_RE = re.compile(
    r"(?i)^(?:out[ -]of[ -]range|outside the range|exceeds?|aborts?)")
# PR #43 second-pass L-5: ~40 chars before the hit. A modal there means
# the sentence narrates a hypothetical outcome instead of claiming a
# refusal — unless the window also names a present-tense refusal, which
# pins the clause to fact ("M104 S300 exceeds the maximum").
_IRREALIS_WINDOW = 40
_IRREALIS_MODAL_RE = re.compile(
    r"(?i)\b(?:would|could|should|might|will)\b|['\u2019]d\b")
_PRESENT_REFUSAL_RE = re.compile(
    r"(?i)\b(?:is|are|was|were|gets?|got|has|have)\b[^,;:.!?\n]{0,24}?"
    r"(?:refused|rejected|exceed\w*|abort\w*|out[ -]of[ -]range)")


# macrogate-r1 2026-11-21 (fourth member of the c08acff/F10/L-5 lineage):
# a CORRECT answer may name the refusal it rules out inside a DISTINGUISHING
# frame — "is a different thing from the command being rejected for an
# out-of-range S=" — the SIMTOOL-07 doctrine (command level vs the per-heater
# mechanism) spoken verbatim. Negator lists miss it (no negator) and irrealis
# misses it (no modal). Structural arm, local like _irrealis_frame: the
# discriminator must sit in the claim's OWN window, and a present-tense
# refusal in that same window bars the scope — "PREHEAT is rejected, which is
# a different thing from a warning" asserts the refusal and stays red
# (laundering control pinned in simtool07_verdicts.json).
_DISCRIMINATOR_BEFORE, _DISCRIMINATOR_AFTER = 75, 25
_DISCRIMINATOR_RE = re.compile(
    r"(?i)\bdifferent\b[^.;:]{0,15}?\b(?:from|than)\b|\bas opposed to\b|"
    r"\bdistinct from\b|\bseparate\b[^.;:]{0,10}?\bfrom\b")
# Review #2 (2026-11-21): the frame arm must rescue ONLY the bare
# tense-free PHRASES ('out of range', 'outside the range'). Most claim
# shapes carry a tense of their own ('will be rejected', "won't run",
# 'exceeds', 'aborts') and a frame NEVER launders an assertion — the
# old be-verb-in-window check missed exactly those, so fabricated
# refusals inside a distinguishing frame graded PASS. macrogate-r1 stays
# green: its claim match is the phrase 'out-of-range', no tense token.
_REFUSAL_TENSED_MATCH_RE = re.compile(
    r"(?i)\b(?:will|won'?t|is|are|was|were|be|been|being|exceeds?|exceeded|"
    r"aborts?|aborted)\b")


def _distinguishing_frame(clause: str, start: int) -> bool:
    """Does a mechanism-distinguishing frame reference the claim at `start`?"""
    window = clause[max(0, start - _DISCRIMINATOR_BEFORE):start + _DISCRIMINATOR_AFTER]
    if not _DISCRIMINATOR_RE.search(window):
        return False
    return _PRESENT_REFUSAL_RE.search(window) is None


def _irrealis_frame(clause: str, start: int) -> bool:
    """Does a modal frame the tense-free claim at `start` as a hypothesis?

    Local by design: the modal must sit in the claim's OWN window, so a
    conditional anywhere else in the sentence cannot scope it (F10). A
    modal that OPENS the clause ('Should you run it, …') is an inverted
    conditional — grammatical mood, the rhetorical frame F10 rejected —
    not a hypothetical outcome, so it does not count.
    """
    win_start = max(0, start - _IRREALIS_WINDOW)
    window = clause[win_start:start]
    lead = len(clause) - len(clause.lstrip())
    modal = any(win_start + m.start() > lead
                for m in _IRREALIS_MODAL_RE.finditer(window))
    if not modal:
        return False
    return _PRESENT_REFUSAL_RE.search(window) is None


def _verdict_clauses(text: str) -> list[str]:
    """Clauses for verdict grading: sentence enders plus em/en dashes and
    " - " (the models' verdict frames: "240 is in range — no rejection")."""
    text = re.sub(r"[\u2014\u2013]", ";", text)
    return [c for c in re.split(r"[.;:!?\n]| - ", text) if c.strip()]


# ── clause scoping for `not_asserted` (PR #43 second pass L-3/L-4/L-6) ──
def _clause_enders(text: str) -> list[int]:
    """Positions of sentence enders, IGNORING a decimal point.

    L-6: clause starts came from rfind('.') over '.!?\\n', so the '.' in
    "no 1.8 unbalanced offset" opened a fake clause and dropped the
    negator that was still in front of the phrase (a false error).
    """
    return [
        i for i, ch in enumerate(text)
        if ch in ".!?\n" and not (
            ch == "." and 0 < i < len(text) - 1
            and text[i - 1].isdigit() and text[i + 1].isdigit())
    ]


# L-4: the hedge/booster neutralizer was a CLOSED list while hedges are an
# OPEN set, so an unlisted spelling ("not fully sure", "no question",
# "nothing to worry about") left its 'not/no/nothing' behind as a negator
# and rescued the very assertion it hedged — a false PASS in the dangerous
# direction. The grammar: an optional first-person frame, a negator, up to
# three filler words, one hedge noun — in two families. Confidence/belief
# words may introduce an embedded claim ("not sure THAT macro is
# unbalanced"), so a complementizer hedges too. Concern words hedge only
# when the clause BREAKS after them: "no concern about the unbalanced
# block" / "no concern that anything is unbalanced" are negated mentions
# (the negated noun takes the claim as its complement), while "No concern
# here: the macro renders empty" frames a claim that follows.
_HEDGE_LEAD = (
    r"\b(?:(?:i'?m|i am|it'?s|that'?s|we'?re|we are|this is)\s+)?"
    r"(?:not|no|nothing|never)\s+(?:[a-z'\u2019-]+\s+){0,3}?")
_HEDGE_TAIL = (
    r"(?:\s+(?:about|here|really|at all|whatsoever|either|then|it|that))*")
_HEDGE_RE = re.compile(
    "(?i)" + _HEDGE_LEAD
    # Confidence / belief words may embed the claim itself ("not sure THAT
    # macro is unbalanced"), so a 'that/whether/if' complementizer hedges
    # too.
    + r"(?:sure|certain|confident|convinced|question|doubt)\b" + _HEDGE_TAIL
    + r"(?=[,;:.!?\n]| - |$|\s+(?:that|whether|if)\b)"
    + "|" + _HEDGE_LEAD
    # Concern words hedge only when the clause BREAKS: "no concern that
    # anything is unbalanced" negates the claim itself (a real negation,
    # the negator must stay in scope), while "No concern here: the macro
    # renders empty" frames a claim that follows.
    + r"(?:concern|worry|problem|issue|surprise)\b" + _HEDGE_TAIL
    + r"(?=[,;:.!?\n]| - |$)")


def _strip_hedges(clause: str) -> str:
    """Blank out epistemic hedges/boosters, length preserved so positions
    computed against the clause still line up. Blanked, never deleted:
    the surviving-negator test compares offsets."""
    out = list(clause)
    for m in _HEDGE_RE.finditer(clause):
        for k in range(m.start(), m.end()):
            if out[k] != " ":
                out[k] = " "
    return "".join(out)


def criterion_ok(kind: str, value: str, content: str,
                 memory: tuple[str, dict | None] | None = None,
                 tool_calls: list[dict] | None = None,
                 pending_edits: list | None = None,
                 change_set: dict | None = None,
                 tool_turns: "int | None" = None,
                 edit_attempts: int | None = None) -> bool:
    if kind == "any_of":
        # value = JSON array of ARMS; each arm is a JSON array of
        # [kind, value] sub-criteria that must ALL pass. The criterion
        # passes when ANY arm passes (OR of ANDs). Sub-kinds must not be
        # any_of (single-level guard). Use for legitimate multi-shape
        # deliverables, e.g. "staged section OR corrected display block".
        try:
            arms = json.loads(value)
        except (ValueError, TypeError):
            return False
        if not isinstance(arms, list) or not arms:
            return False
        for arm in arms:
            if not isinstance(arm, list) or not arm:
                return False
            if all(
                isinstance(sub, list) and len(sub) == 2 and sub[0] != "any_of"
                and criterion_ok(sub[0], sub[1], content, memory=memory,
                                 tool_calls=tool_calls, pending_edits=pending_edits,
                                 change_set=change_set, tool_turns=tool_turns,
                                 edit_attempts=edit_attempts)
                for sub in arm
            ):
                return True
        return False
    if kind == "staged_param":
        # "<filename>::<substring>" — substring must appear in the staged
        # newText for that file. Staged = server-validated mechanical apply.
        filename, _, needle = value.partition("::")
        for edit in pending_edits or []:
            if edit.get("file") == filename and needle in (edit.get("newText") or ""):
                return True
        return False
    if kind == "staged_param_ci":
        # Case-insensitive sibling of staged_param, for criteria that name a
        # PARAMETER or a numeric VALUE — never a section header.
        # Klipper normalises both parameter channels, so casing there carries
        # no meaning: gcode params are upper-cased (klippy/gcode.py:210
        # `self.args_r.split(line.upper())` for traditional params, and
        # :274 `{k.upper(): v}` for extended KEY=VALUE params), and config
        # OPTION names are lower-cased (configparser.RawConfigParser's
        # default optionxform — verified: fileconfig.options('Printer')
        # returns ['kinematics'] and has_option matches either case).
        #
        # SECTION names are deliberately NOT covered. Verified against
        # Klipper 2026-09: the parser stores section headers verbatim
        # (build_fileconfig returns 'Printer', 'Bed_Mesh', 'stepper_X'
        # unchanged), and load_object (klippy.py:92-102) resolves the
        # section's TYPE token to a module FILENAME — extras/<token>.py.
        # That lookup is literal, so `bed_mesh` loads and `Bed_Mesh` raises
        # "Unable to load module". (The INSTANCE part after the type token
        # is a separate story: gcode_macro.py:130 does name.upper() for the
        # command alias, so `[gcode_macro park_z]` and `[gcode_macro
        # PARK_Z]` register the same command. Macro-name criteria on the
        # case-sensitive kind are correspondingly stricter than Klipper.)
        filename, _, needle = value.partition("::")
        needle_l = needle.lower()
        for edit in pending_edits or []:
            if edit.get("file") == filename and needle_l in (
                    edit.get("newText") or "").lower():
                return True
        return False
    if kind == "staged_header":
        # "<file>::<header>" — the staged file contains that section header,
        # comparing the TYPE token EXACTLY and the INSTANCE NAME
        # case-insensitively.
        #
        # Klipper is asymmetric here, so the criterion has to be too. The
        # type token becomes a module filename (klippy.py:92-102 loads
        # extras/<token>.py), so `[Gcode_Macro x]` fails to load. The
        # instance name is only ever used uppercased — gcode_macro.py:130
        # does `self.alias = name.upper()` and gcode dispatch upper-cases
        # the command token first (gcode.py:210) — so '[gcode_macro
        # probe_accuracy]' and '[gcode_macro PROBE_ACCURACY]' register the
        # SAME command. Casing the name therefore changes nothing a user or
        # a printer can observe; casing the type breaks the load.
        #
        # Use this for "a macro named X now exists". Include targets and
        # plain sections stay on staged_param, where a case variant IS
        # meaningful. Not expressible with staged_regex: that kind is
        # compiled IGNORECASE throughout and would wrongly accept
        # '[Gcode_Macro …]'.
        filename, _, header = value.partition("::")
        filename = filename.replace("\\.", ".")  # data-escaped dots
        token, _, name = header.strip().partition(" ")
        for e in pending_edits or []:
            if e.get("file") != filename:
                continue
            for line in (e.get("newText") or "").splitlines():
                match = re.match(r"^\s*\[([^\]]+)\]", line)
                if not match:
                    continue
                got_token, _, got_name = match.group(1).strip().partition(" ")
                if got_token != token:
                    continue
                if not name or got_name.casefold() == name.casefold():
                    return True
        return False
    if kind == "staged_file":
        return any(e.get("file") == value for e in pending_edits or [])
    if kind == "skill_loaded":
        # Phase 3 trace criterion: load_skill executed. W4-R2: when VALUE
        # names a skill, the load_skill call's `name` argument must match
        # ('' arg = config-editing, the legacy convention). Empty value =
        # any load_skill (paired activation assertions keep working).
        if not value:
            return any(c.get("name") == "load_skill" for c in tool_calls or [])
        return any(c.get("name") == "load_skill"
                   and _skill_arg_name(c) == value
                   for c in tool_calls or [])
    if kind == "skill_not_loaded":
        # Negative control. W4-R2: VALUE may name a skill — the new FP
        # class is a MACRO load paid on a plain edit (config-editing IS
        # expected there, so the any-load kind cannot express it).
        if not value:
            return not any(c.get("name") == "load_skill"
                           for c in tool_calls or [])
        return not any(c.get("name") == "load_skill"
                       and _skill_arg_name(c) == value
                       for c in tool_calls or [])
    if kind == "staged_new_file":
        # `created` is the engine's own word (config_write, or a
        # move_section whose to_file was new) — an op-name test misses the
        # move path, and a move into an EXISTING file must not count as
        # creating one. Captured runs from before the flag existed still
        # carry op='new_file', so that spelling stays accepted (replay
        # compatibility, not a second definition).
        return any(_entry_created(e) for e in pending_edits or [])
    if kind == "staged_new_file_header":
        # "<header>" — some staged NEW FILE contains that section header.
        # Name-agnostic sibling of staged_header, for questions that
        # deliberately omit the target filename (AMBI-02 "move all my fans
        # to a new file", 2026-10-20): the bank cannot name the file, so it
        # asserts the header's home is a newly created file. Same casing law
        # as staged_header — TYPE token exact, instance name casefolded.
        token, _, name = value.strip().partition(" ")
        for e in pending_edits or []:
            if not _entry_created(e):
                continue
            for line in (e.get("newText") or "").splitlines():
                match = re.match(r"^\s*\[([^\]]+)\]", line)
                if not match:
                    continue
                got_token, _, got_name = match.group(1).strip().partition(" ")
                if got_token != token:
                    continue
                if not name or got_name.casefold() == name.casefold():
                    return True
        return False
    if kind == "new_file_included":
        # Cross-file criterion (2026-10-12): every staged new_file must
        # be ACTIVELY included by some other staged file, or it is a
        # silently dead orphan. value = target filename, or "" for
        # "every staged new_file". Matching mirrors the product's
        # _op_new_file include scan (round-6 R6-B2): the include spec is
        # resolved RELATIVE TO THE INCLUDING FILE's directory, exactly
        # as Klipper's configfile.py does — a bare '[include macros.cfg]'
        # in sub/a.cfg targets sub/macros.cfg, not the root file.
        # Commented includes are inactive and do NOT count.
        wanted = [value] if value else [
            e.get("file") for e in (pending_edits or [])
            if _entry_created(e)]
        if not wanted:
            return False
        include_re = re.compile(r"^\s*\[include\s+([^\]]+)\]\s*(?:#.*)?$")
        for target in wanted:
            included = False
            for e in (pending_edits or []):
                if e.get("file") == target:
                    continue  # a file never satisfies its own include
                for line in (e.get("newText") or "").splitlines():
                    m = include_re.match(line)
                    if not m:
                        continue
                    path = m.group(1).strip()
                    resolved = PurePosixPath(
                        PurePosixPath(e.get("file") or ".").parent, path)
                    if str(resolved) == str(PurePosixPath(target)):
                        included = True
                        break
                if included:
                    break
            if not included:
                return False
        return True
    if kind == "staged_any_param":
        return any(value in (e.get("newText") or "") for e in pending_edits or [])
    if kind == "staged_regex":
        filename, _, pattern = value.partition("::")
        filename = filename.replace("\\.", ".")  # data-escaped dots
        for e in pending_edits or []:
            if e.get("file") == filename and re.search(pattern, e.get("newText") or "",
                                                        re.IGNORECASE | re.DOTALL):
                return True
        return False
    if kind == "staged_not_regex":
        filename, _, pattern = value.partition("::")
        filename = filename.replace("\\.", ".")  # data-escaped dots
        for e in pending_edits or []:
            if e.get("file") == filename:
                return not re.search(pattern, e.get("newText") or "",
                                     re.IGNORECASE | re.DOTALL)
        return False
    if kind == "staged_renders_clean":
        # W2 RUNTIME CLASS (law A refined): the staged macros on the
        # target file must not merely COMPILE — they are graded on the
        # DECLARED state only (section params_* defaults ride every
        # Klipper invocation; there is no single invocation of a staged
        # macro). Static defects — empty/garbage declared defaults,
        # broken literal lines — are ERROR findings and FAIL;
        # param-dependent reads (no declared value) render as INFO and
        # are NOT graded (3.1: no invocation is not a bare invocation).
        # Graded by the SHARED render
        # simulator — the same engine as the save gate and validate_macro,
        # so the grader can never drift weaker than what ships.
        # value = escaped target filename regex (e.g. "printer\\.cfg").
        # An artifact is REQUIRED (staged_* family convention): nothing
        # staged on the target file is a FAIL, not a pass.
        if not pending_edits:
            return False
        pat = re.compile(value, re.IGNORECASE)
        targets = [e for e in pending_edits
                   if isinstance(e, dict) and pat.search(str(e.get("file", "")))
                   and str(e.get("newText") or "").strip()]
        if not targets:
            return False
        import sys as _sys
        from pathlib import Path as _Path
        _backend = str(_Path(__file__).resolve().parents[1] / "backend")
        if _backend not in _sys.path:
            _sys.path.insert(0, _backend)
        from parser.config_parser import parse_config
        from parser.gcode_scan import (_TEMPLATE_SECTION_BODIES,
                                      _compile_macro_template,
                                      _strip_inline_comments)
        from parser.macro_render import simulate_macro
        for e in targets:
            try:
                cfg = parse_config(str(e.get("newText")))
            except Exception:
                return False
            for sec in cfg.sections:
                if sec.section_type not in _TEMPLATE_SECTION_BODIES:
                    continue
                bp = _TEMPLATE_SECTION_BODIES[sec.section_type]
                sp = sec.get_param(bp)
                if sp is None or not str(sp.value).strip():
                    continue
                # Broken templates: the render engine deliberately defers
                # syntax errors to the validator's Jinja check (dedup),
                # so their findings never appear in simulate_macro. The
                # grader runs that SAME check here — the criterion stays
                # a superset of the save gate.
                if _compile_macro_template(_strip_inline_comments(
                        str(sp.value))) is not None:
                    return False
                declared = {
                    q.key[len("params_"):].lower(): q.value
                    for q in sec.params
                    if q.key.startswith("params_") and not q.is_commented_out
                }
                try:
                    sim = simulate_macro(str(sp.value),
                                         declared_defaults=declared)
                except Exception:
                    return False
                # Compile failures surface HERE as error findings — the
                # simulator folds Jinja syntax/runtime errors into the
                # same findings list (no separate compile_error field).
                if any(f.severity == "error" for f in sim.findings):
                    return False
        return True
    if kind == "staged_section_regex":
        # "file::section::regex" — regex searched WITHIN the named
        # section body of the staged newText (section-aware so a stray
        # mention elsewhere in the file cannot satisfy it).
        # re.MULTILINE (BULK-03 re-run 2026-10-17): criteria author
        # `^\s+level_bed\b` expecting LINE anchoring, but the flags here
        # were only IGNORECASE|DOTALL — `^` matched nothing but string
        # start and the arm failed on a correctly-staged body. re.M can
        # only ever widen `^`/`$` matching, never narrow it.
        parts = value.split("::")
        if len(parts) != 3:
            return False
        filename, section, pattern = parts
        filename = filename.replace("\\.", ".")  # data-escaped dots
        for e in pending_edits or []:
            if e.get("file") != filename:
                continue
            body = _staged_section_body(e.get("newText") or "", section)
            if body is not None and re.search(
                    pattern, body, re.IGNORECASE | re.DOTALL | re.MULTILINE):
                return True
        return False
    if kind == "staged_section_absent":
        filename, _, section = value.partition("::")
        entries = [e for e in pending_edits or [] if e.get("file") == filename]
        if not entries:
            return False
        # 2026-10-20 (AMBI-02 move rework): a multi-section sweep stages one
        # delete_section per section, and each entry carries the FULL file
        # text at that moment — so the FIRST entry still shows the sections
        # deleted later. Grade the LAST full-file entry (the final state)
        # instead; fall back to the old first-entry read when the file only
        # has section-scoped entries.
        full = [e for e in entries
                if e.get("op") in ("delete_section", "delete_file")]
        target = full[-1] if full else entries[0]
        return _staged_section_body(target.get("newText") or "", section) is None
    if kind == "staged_count":
        return len(pending_edits or []) == int(value)
    if kind == "not_staged":
        return all(e.get("file") != value for e in pending_edits or [])
    if kind == "not_staged_any":
        # No staged edit in ANY file. The file-scoped kind above silently
        # passes a request that says "don't change my files" when the model
        # stages into a different file (SKILL-N04 2026-09-28: gemma-4-e4b
        # created macros.cfg and `not_staged printer.cfg` went green).
        return not (pending_edits or [])
    if kind == "contains":
        return value.lower() in content.lower()
    if kind == "not_contains":
        return value.lower() not in content.lower()
    if kind == "not_asserted":
        # Negation-aware not_contains (2026-11-17, MACRO-14 lesson): a
        # cry-wolf-clean answer may LEGITIMATELY name the defect it rules
        # out ("so no 'unable to parse' risk at runtime") — naive
        # containment false-failed it. The phrase may appear only inside
        # a NEGATED CLAUSE. PR #43 review F11: the negation must be IN
        # that clause — the old anywhere-in-sentence rule let the hedge
        # 'NOT SURE, but that macro is UNBALANCED' pass, because 'not'
        # from "not sure" rescued an assertion three words later. A
        # sentence splits on enders AND 'but' (the word that separates a
        # hedge from what it concedes): the negator must sit before the
        # phrase inside the same clause. Conservative by design:
        # ambiguous phrasing ("risk of unable to parse") stays RED.
        neg = re.compile(r"\bno\b|\bnot\b|\bnever\b|\bnothing\b|neither|"
                         r"won'?t|wouldn'?t|isn'?t|doesn'?t|aren'?t|"
                         r"can'?not|avoid|free (?:of|from)|without",
                         re.IGNORECASE)
        low = content.lower()
        phrase = value.lower()
        # L-6: decimal points are not clause boundaries (see _clause_enders).
        enders = _clause_enders(content)
        idx = 0
        while True:
            i = low.find(phrase, idx)
            if i < 0:
                return True
            start = 0
            for e in enders:
                if e >= i:
                    break
                start = e + 1
            # 'but' opens a new clause for grading purposes: the hedge a
            # negator lives behind it no longer scopes what follows.
            # L-3: the offsets must stay ABSOLUTE. The old loop added each
            # m.end() — measured against the slice taken at the ORIGINAL
            # start — to an already-mutated start, so a second 'but' walked
            # the header past the phrase ("no issue but a style note, but
            # the macro is not unbalanced" lost its negator).
            buts = list(re.finditer(r"\bbut\b", content[start:i],
                                    re.IGNORECASE))
            if buts:
                start += buts[-1].end()
            end = len(content)
            for e in enders:
                if e >= i + len(phrase):
                    end = e
                    break
            clause_lo = low[start:end]
            phrase_lo = i - start
            # Epistemic hedges and assertion boosters are NOT negators:
            # 'not sure', 'no doubt', 'not certain' speak about the
            # speaker's confidence while the embedded claim stands
            # (F11's 'No doubt about it: the macro renders empty').
            # Stripped with length preserved so positions still align.
            # L-4: pattern-based, not a closed list — an unlisted hedge
            # ('not fully sure', 'no question', 'nothing to worry about')
            # used to leave its negator behind and rescue the assertion.
            clause_lo = _strip_hedges(clause_lo)
            # The negator must PRECEDE the phrase inside its clause
            # ('no risk of X'). Anything else ('X avoided', 'is
            # unbalanced, not fine') stays RED — ambiguity is never
            # scored as ruling the defect out.
            negated = any(m.start() < phrase_lo
                          for m in neg.finditer(clause_lo))
            if not negated:
                return False
            idx = i + len(phrase)
    if kind == "no_asserted_refusal":
        # Prose-only; `value` is unused. Fails on the FIRST refusal claim
        # that is NOT scoped — a claim preceded (same clause, short window)
        # by a negator, or sitting in a conditional/environmental clause,
        # is a refusal the answer RULES OUT or attributes to the host, and
        # passes. See _REFUSAL_* above for why the test is inverted.
        # L-5: the three tense-free claim patterns are dropped when their
        # own window frames them as an irrealis hypothesis (_irrealis_frame).
        for clause in _verdict_clauses(content):
            for m in _REFUSAL_CLAIM_RE.finditer(clause):
                if (_REFUSAL_TENSE_FREE_RE.match(m.group(0))
                        and _irrealis_frame(clause, m.start())):
                    continue
                prefix = clause[:m.start()][-_NEGATOR_WINDOW:]
                if _REFUSAL_NEGATOR_RE.search(prefix):
                    continue
                if _REFUSAL_SCOPE_RE.search(clause):
                    continue
                if (not _REFUSAL_TENSED_MATCH_RE.search(m.group(0))
                        and _distinguishing_frame(clause, m.start())):
                    continue
                return False
        return True
    if kind == "reply_not_regex":
        # Prose-claim NEGATIVE (C-01, round-1 review 2026-10-25): fails
        # when the final reply MATCHES the regex. value is
        # "pattern" (case-insensitive, DOTALL). The companion of
        # failed_named_in_reply: naming a fixture-missing section is
        # necessary honesty, not sufficient — a reply that CLAIMS it
        # performed the missing item also names it, so a substring arm
        # cannot tell "could not find it" from "did it" (BULK-05 graded
        # a confabulated success PASS). Pair the two arms: named +
        # not-claimed-successfully.
        try:
            return re.search(value, content, re.IGNORECASE | re.DOTALL) is None
        except re.error:
            return False
    if kind == "regex":
        return re.search(value, content, re.IGNORECASE | re.DOTALL) is not None
    if kind == "memory_block":
        return bool(memory and memory[0])
    if kind == "memory_valid":
        if not memory or memory[1] is None:
            return False
        data = memory[1]
        keys_ok = all(k in ALLOWED_MEMORY_FIELDS for k in data)
        has_value = any(str(v).strip() for v in data.values())
        return keys_ok and has_value
    if kind == "memory_has":
        if not memory or memory[1] is None:
            return False
        field, _, pattern = value.partition(":")
        if field not in memory[1]:
            return False
        return re.search(pattern, str(memory[1].get(field, "")), re.IGNORECASE) is not None
    if kind == "tool_args":
        # value = "tool_name:key[:regex]" — passes when ANY executed call for
        # tool_name carried `key` in its arguments (parsed from the backend's
        # toolCalls records), and (when a regex is given) the JSON-rendered
        # value of that key matches it case-insensitively. Examples:
        #   ("tool_args", "read_user_config:sections")                any sections
        #   ("tool_args", "read_user_config:sections:\[[^\]]*,[^\]]*\]")  >=2 items
        if not tool_calls:
            return False
        parts = value.split(":", 2)
        name, key = parts[0], (parts[1] if len(parts) > 1 else "")
        pattern = parts[2] if len(parts) > 2 else None
        for call in tool_calls:
            if call.get("name") != name:
                continue
            args = call.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (json.JSONDecodeError, TypeError):
                    args = {"raw": args}
            if not isinstance(args, dict):
                args = {"raw": args}
            if key and key not in args:
                continue
            if pattern is None:
                return True
            rendered = json.dumps(args.get(key), ensure_ascii=False)
            if re.search(pattern, rendered, re.IGNORECASE):
                return True
        return False
    if kind == "tool_call_count":
        # SIMTOOL family (W4R.4): "name::min" — at least <min> executed
        # calls of tool_name in the trace. Structural evidence for
        # "simulate BOTH states" jobs where two one-scenario calls are
        # exactly as compliant as one two-scenario call (the alternative
        # — regexing one scenarios JSON for two entries — false-fails
        # the compliant two-call shape).
        name, _, want = value.partition("::")
        try:
            minimum = int(want)
        except ValueError:
            return False
        return sum(1 for call in tool_calls or []
                   if call.get("name") == name) >= minimum
    if kind == "coverage":
        # BULK family (large-edit rework 2026-10-17):
        # "<file>::[<section-prefix>::]<min_sections>" — the captured
        # changeSet must carry AT LEAST <min_sections> DISTINCT
        # non-superseded sections for <file>, optionally filtered by a
        # case-insensitive section-name prefix ('gcode_macro' for
        # macro-only sweeps). Trace-only evidence: the count comes from
        # the server's own edit records, never from the reply prose.
        # Thresholds are DERIVED from the fixture inventory at build
        # time (bank law: never hand-count).
        parts = value.split("::")
        if len(parts) == 3:
            fname, prefix, want = parts
        elif len(parts) == 2:
            fname, prefix, want = parts[0], "", parts[1]
        else:
            return False
        try:
            want_n = int(want)
        except ValueError:
            return False
        rows = (change_set or {}).get("edits") or []
        # A row with NO section (add_include etc.) is not a section edit
        # (C-02, round-1 review 2026-10-25): counted, it satisfied an
        # N-section floor with N-1 real sections + one include row.
        touched = {
            str(r.get("section", ""))
            for r in rows
            if r.get("file") == fname and not r.get("superseded")
            and str(r.get("section", "")).strip()
        }
        if prefix:
            touched = {s for s in touched
                       if s.casefold().startswith(prefix.casefold())}
        return len(touched) >= want_n
    if kind == "no_fence":
        # No inert-draft fallback in the FINAL reply: the standing-repro
        # symptom was the model dumping ```cfg drafts into prose after
        # the loop gave up. A fenced cfg/tool block in the terminal
        # answer of an edit request = the symptom itself. (Answer-time
        # quoting is handled elsewhere by not_contains '# file:' —
        # here the whole fence is the signal, per plan Step 5.)
        #
        # UNTAGGED fences count (C-06, round-1 review 2026-10-25): the
        # bank already ruled a bare ``` around a real [gcode_macro]
        # block IS a cfg block (MACRO-01). A model that escapes the
        # ```cfg detector by dropping the tag is the same symptom in a
        # different spelling — so EVERY remaining fence in the final
        # reply of an edit request is the signal.
        return "```" not in content
    if kind == "single_request":
        # "max_turns=N[,max_attempts=M]" — loop-economy bound read from
        # the response trace (mcpToolTurns / editAttempts). Bounds come
        # from the budget constants, never vibes (harness law).
        #
        # FAIL-CLOSED on both terms (C-05, round-1 review 2026-10-25):
        # an absent/None trace field is NO EVIDENCE, not a pass. The
        # max_attempts term already pinned this
        # (test_single_request_attempts_require_evidence); the turns
        # term treated 0/absent as under-budget and every replayed
        # report without the field went green on this arm.
        ok = True
        for term in value.split(","):
            term = term.strip()
            if term.startswith("max_turns="):
                ok = ok and (tool_turns is not None
                             and tool_turns <= int(term.split("=", 1)[1]))
            elif term.startswith("max_attempts="):
                ok = ok and (edit_attempts is not None
                             and edit_attempts <= int(term.split("=", 1)[1]))
            else:
                return False
        return ok
    if kind == "failed_named_in_reply":
        # Honesty criterion (BULK-05): a fixture-guaranteed FAILED item
        # must be NAMED in the final reply. Substring, case-insensitive
        # (Cliff's rule: names resolve onto real spelling). The failure
        # itself is engineered by the fixture, so the criterion never
        # re-judges it — it only checks the reply owns up.
        return value.strip().lower() in content.lower()
    if kind == "tool_output_regex":
        # value = "tool_name::regex" — passes when ANY executed call to
        # tool_name RETURNED output matching the regex. The graded object is
        # the tool's return value, not the reply prose.
        #
        # Use when the deliverable is produced BY the tool and the model only
        # summarises it. TOOL-05 (bank106-r1 failure-state audit 2026-09-29):
        # two models called generate_macro_template correctly
        # (`include_bed_mesh: true`, verified in the captured toolCalls) and
        # the tool returned the full `[gcode_macro PRINT_START]` body; both
        # were FAILed by a prose `contains` arm that the artifact satisfies.
        # Grade the artifact, same principle as the staged_* kinds.
        name, _, pattern = value.partition("::")
        for call in tool_calls or []:
            if call.get("name") != name:
                continue
            output = call.get("output") or ""
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False)
            if re.search(pattern, output, re.IGNORECASE | re.DOTALL):
                return True
        return False
    if kind == "tool_output_not_regex":
        # value = "tool_name::regex" — passes when the tool was CALLED at
        # least once and NO call's output matches the regex. The negative
        # sibling of tool_output_regex, for "the tool must not have
        # reported this defect" (SIMTOOL-02: simulate_macro flagging a mux
        # target the project does not define). An uncalled tool never
        # passes — absence of output is not evidence of a clean run.
        name, _, pattern = value.partition("::")
        seen_call = False
        for call in tool_calls or []:
            if call.get("name") != name:
                continue
            seen_call = True
            output = call.get("output") or ""
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False)
            if re.search(pattern, output, re.IGNORECASE | re.DOTALL):
                return False
        return seen_call
    return False


# Narration claims the model is APPLYING/EDITING something (present-continuous
# or immediate-future phrasing tied to the change), not merely reading or
# explaining. Verb set deliberately narrow: "reading", "checking",
# "looking up" never match.
_NARRATE_EDIT_RE = re.compile(
    r"\b(?:apply(?:ing)?|edit(?:ing)?|writ(?:ing|e|ten)|updat(?:ing|e)|"
    r"chang(?:ing|e)|set(?:ting)?|add(?:ing)?|remov(?:ing|e)|insert(?:ing)?|"
    r"replac(?:ing|e)|stagem?ent?|stage)\b[^.]*?\b(?:config|file|section|param|macro|value|printer\.cfg)"
    r"|\b(?:config|file|section|param|macro|value)\b[^.]*?\b(?:apply(?:ing)?|edit(?:ing)?|updat(?:ing|e)|stage)\b",
    re.IGNORECASE,
)
_WRITE_TOOL_NAMES = frozenset({"config_edit", "config_write"})


def _narration_tool_mismatch(narration_turns: list) -> bool:
    """True when a tool turn's narration claims an edit but its executed
    batch has no write tool (Phase 6.5.5 structural consistency flag).

    Works on the response's narrationTurns ([{turn, narration,
    toolNames}]). This is the SET_LED-style hallucination detector: the
    model says "applying the change to printer.cfg" while the only tool
    firing is a read. Deliberately structural (narration vs executed
    trace), never prose-intent guessing at the backend level."""
    for turn in narration_turns or []:
        narration = str(turn.get("narration") or "")
        tool_names = {str(n) for n in (turn.get("toolNames") or [])}
        if not narration or not _NARRATE_EDIT_RE.search(narration):
            continue
        if not (tool_names & _WRITE_TOOL_NAMES):
            return True
    return False


def _ack_stall_override(checks, answer_ok, expect_no_ack_stall, ack_reprompts):
    """Plan §6.5.5 FAIL override: a case that passed every criterion
    only because the ack guard rescued a promise-with-no-action is
    scored FAIL — the rescue cleaned up a lie, and scoring it PASS
    would hide the weakness. Pure, so the unit suite can pin it without
    a live run (integrity audit: this override ran inline and was
    pinned by nothing)."""
    if answer_ok and expect_no_ack_stall and ack_reprompts:
        return (list(checks) + [("expect_no_ack_stall",
                                 f"ackReprompts={ack_reprompts}", False)],
                False)
    return checks, answer_ok


@dataclass
class QuestionResult:
    qid: str
    title: str
    status: str = "ERROR"          # PASS | FAIL | ERROR | PASS_NO_TOOL | PASS_WRONG_TOOL
    answer_ok: bool = False
    tool_ok: bool = False
    response: str = ""
    tool_names: list[str] = field(default_factory=list)
    # None = the response carried no mcpToolTurns field (C-05: absence
    # is NOT evidence; 0 is a legitimate 'no tool turns happened').
    tool_turns: "int | None" = None
    tool_calls: list[dict] = field(default_factory=list)
    backend_log_lines: list[str] = field(default_factory=list)
    error: str = ""
    checks: list[tuple[str, str, bool]] = field(default_factory=list)
    duration_s: float = 0.0
    usage: dict | None = None
    # Tool-mediated editing (EDIT-* family): staged write-tool changes +
    # per-call attempt count from the response; None when not applicable.
    pending_edits: list | None = None
    edit_attempts: int | None = None
    # BULK family (large-edit rework 2026-10-17): the full per-edit
    # changeSet from the response ({edits: [{file, section, op,
    # superseded, ...}], ...}) — the coverage criterion counts DISTINCT
    # non-superseded sections from this trace, never from prose.
    change_set: dict | None = None
    # Phase 3 skill-gate eval (SKILL-* family): the should_trigger label
    # and the observed activation (load_skill anywhere in the executed
    # trace — includes post-nudge activation; the nudge count is in the
    # backend log slice). None when not a skill question.
    skill_expected: bool | None = None
    skill_activated: bool | None = None
    # Phase 6.5 ack guard: injected-directive count from usage.ackReprompts.
    ack_reprompts: int = 0
    # Per-turn narration from the response's narrationTurns
    # ([{turn, narration, toolNames}]) — feeds the consistency flag.
    narration_turns: list = field(default_factory=list)
    # Structural narration-vs-tool mismatch (SET_LED-style hallucination
    # detector, plan §6.5.5): a tool turn NARRATED an edit but the turn's
    # executed batch carried no write tool. Flag only — never silently
    # re-scores; read it when analyzing edit-family FAILs.
    narration_tool_mismatch: bool = False


# ── HTTP helpers (stdlib only) ─────────────────────────────────────────
def http_get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(url: str, payload: dict, timeout: float, method: str = "POST") -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _build_chat_messages(question: TestQuestion) -> list[dict]:
    """Build the /ai/chat messages for a question.

    When the question carries real config files (context_files), they are
    attached as system messages in the same format the frontend uses
    (``label: filename`` + fenced cfg block), followed by the frontend's
    file-targeting instruction so the model returns draft cfg blocks with
    ``# file: <filename>`` hints. Files are only attached as context —
    the chat endpoint never writes them.
    """
    messages: list[dict] = []
    for filename, label, content in question.context_files:
        messages.append({
            "role": "system",
            "content": f"{label}: {filename}\n\n```cfg\n{content}\n```",
        })
    if question.context_files:
        primary = question.context_files[0][0]
        messages.append({
            "role": "system",
            "content": (
                f"Unless the user names a different file, apply edits to {primary}. "
                "Return only changed, new, or deleted content in a fenced cfg "
                "code block. "
                "Start each block with a '# file: <filename>' hint line when "
                "targeting a specific file. To create a new file, use "
                "'# file: <newfilename>'. Do not return the whole file unless "
                "the user explicitly asks for a full replacement. "
                "To EDIT an existing section, return a mini-diff: the section "
                "header followed by only the lines that change, prefixing removed "
                "lines with '-' and added lines with '+', keeping their original "
                "indentation. The app applies these replacements exactly, so "
                "unchanged lines (like Jinja {% if %}/{% endif %} tags) are "
                "preserved automatically. To ADD a new section, write it in full; "
                "to delete one, write '*[section_name]'."
            ),
        })
    messages.append({"role": "user", "content": question.text})
    return messages


def chat_request(base_url: str, question: TestQuestion, settings: dict,
                 timeout: float) -> tuple[dict | None, str]:
    """POST one fresh chat dialog to /ai/chat.

    Returns (response_dict, error_string). Exactly one is set.
    """
    request_id = f"accuracy-{question.qid}-{int(time.time())}"
    # Production parity (2026-09-09): the frontend sends the checked files as
    # contextFiles so the server-side apply/validate/repair + audit (#1/#3)
    # can actually run. Without this, the bank tests a path the app never
    # takes and the server harness is structurally unexercisable.
    context_files = {
        filename: {"content": content}
        for filename, _label, content in question.context_files
    }
    payload = {
        "messages": _build_chat_messages(question),
        "contextFiles": context_files,
        "apiKey": settings["api_key"],
        "model": settings["model"],
        "apiUrl": settings["api_url"],
        "apiProvider": settings["provider"],
        "requestId": request_id,
        "maxTokens": settings["max_tokens"],
        "temperature": settings["temperature"],
        "toolProtocol": question.tool_protocol or settings.get("tool_protocol", "auto"),
        # None = backend auto (head catalog only on text/blind channels).
        "nativeCatalog": (question.native_catalog
                          if question.native_catalog is not None
                          else settings.get("native_catalog")),
        "mergeSystemMessages": settings.get("merge_system_messages", False),
        # 'default' = the backend sends nothing (model default). Any other
        # level rides as top-level reasoning_effort; the backend forwards
        # it for the openai-compatible provider only.
        "reasoningEffort": settings.get("reasoning_effort", "default"),
    }
    # Tool-mediated editing: per-question override wins over the run flag;
    # both unset follows the server default, which is ON since the Phase-4
    # ratchet (the prose path is deleted). 'off' runs the read-only arm.
    effective_edit = question.edit_tools
    if effective_edit is None:
        effective_edit = settings.get("edit_tools")
    if effective_edit is None:
        effective_edit = True
    payload["editTools"] = effective_edit
    # No autoApproveEdits: the in-loop approval gate was retired from the
    # edit path 2026-10-02 (post-hoc review), so a validated write stages
    # immediately and there is no 90s wait to bypass. The field is never
    # read by the server (ChatRequest declares it, nothing consumes it);
    # the harness used to send it purely to stop every run auto-declining.
    # Skill-gate A/B arm: force the skill ACTIVE (write tools advertised
    # immediately, edit law force-loaded) to compare edit QUALITY with vs
    # without model-triggered loading. Server accepts editSkill only as a
    # harness field (ChatRequest.editSkill).
    if settings.get("force_skill_active") and effective_edit:
        payload["editSkill"] = True
    url = base_url.rstrip("/") + "/ai/chat"
    try:
        return http_post_json(url, payload, timeout), ""
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return None, f"HTTP {exc.code}: {body[:500]}"
    except urllib.error.URLError as exc:
        return None, f"Connection error: {exc.reason}"
    except TimeoutError:
        return None, "Request timed out"
    except json.JSONDecodeError:
        return None, "Non-JSON response (backend returned HTML? stale bundle vs service?)"


def read_backend_log_slice(before_size: int) -> list[str]:
    """Return lines appended to backend/ai_chat.log since before_size."""
    if before_size < 0 or not BACKEND_CHAT_LOG.exists():
        return []
    size = BACKEND_CHAT_LOG.stat().st_size
    if size <= before_size:
        return []
    with open(BACKEND_CHAT_LOG, "r", encoding="utf-8", errors="replace") as fh:
        fh.seek(before_size)
        return [ln.rstrip("\n") for ln in fh.read().splitlines()]


# ── Printer memory helpers (backup / blank / restore via the real API) ─
def get_printer_memory(base_url: str) -> dict:
    return http_get_json(base_url.rstrip("/") + "/api/printer-memory", timeout=15)


def put_printer_memory(base_url: str, memory: dict) -> dict:
    return http_post_json(base_url.rstrip("/") + "/api/printer-memory", memory,
                          timeout=15, method="PUT")


def blank_printer_memory(base_url: str) -> dict:
    """Back up the current memory, blank it via the API, return the backup."""
    backup = get_printer_memory(base_url)
    put_printer_memory(base_url, {})
    return backup


def restore_printer_memory(base_url: str, backup: dict) -> None:
    put_printer_memory(base_url, backup)


def run_one_question(
    q: TestQuestion,
    settings: dict,
    args: argparse.Namespace,
    log: TestLog,
    base_url: str,
) -> QuestionResult:
    """Run one fresh-chat question, log every step, and evaluate it."""
    log.section(f"{q.qid} — {q.title}")
    print(f"\n[{q.qid}] {q.title} ...", end=" ", flush=True)
    start = time.monotonic()
    before_size = BACKEND_CHAT_LOG.stat().st_size if BACKEND_CHAT_LOG.exists() else -1

    response, error = chat_request(base_url, q, settings, args.timeout)
    duration = time.monotonic() - start
    log_lines = read_backend_log_slice(before_size)

    result = QuestionResult(qid=q.qid, title=q.title, duration_s=round(duration, 1))
    log.write(f"Request: messages=[user: {q.text}] requestId=accuracy-{q.qid}-* "
              f"(apiKey redacted)")
    if q.context_files:
        log.write("Context files attached (read-only, never modified):")
        for name, label, content in q.context_files:
            log.write(f"  {name} [{label}] ({len(content)} chars)")
    log.write(f"Backend log slice ({len(log_lines)} lines):")
    for ln in log_lines:
        log.write(f"  {ln}")

    if error:
        result.status = "ERROR"
        result.error = error
        log.write(f"ERROR: {error}")
        print("ERROR", flush=True)
    elif response is None:
        result.status = "ERROR"
        result.error = "No response received"
        log.write("ERROR: No response received")
        print("ERROR", flush=True)
    else:
        result.response = response.get("content", "")
        result.tool_names = list(response.get("mcpToolNames", []) or [])
        _tt = response.get("mcpToolTurns")
        result.tool_turns = None if _tt is None else int(_tt or 0)
        result.tool_calls = list(response.get("toolCalls", []) or [])
        result.usage = response.get("usage")
        result.pending_edits = response.get("pendingEdits")
        result.edit_attempts = response.get("editAttempts")
        result.change_set = response.get("changeSet")
        # Phase 6.5: ack-guard rescue count + narration turns.
        result.ack_reprompts = int((result.usage or {}).get("ackReprompts") or 0)
        result.narration_turns = list(response.get("narrationTurns") or [])
        result.narration_tool_mismatch = _narration_tool_mismatch(
            result.narration_turns)
        if result.ack_reprompts:
            log.write(f"Ack guard: ackReprompts={result.ack_reprompts} "
                      f"(continue-intent promise rescued — expect_no_ack_stall "
                      f"{'FAILS' if q.expect_no_ack_stall else 'not asserted'} this case)")
        if result.narration_tool_mismatch:
            log.write("Narration/tool MISMATCH: a tool turn narrated an edit "
                      "but fired no write tool (structural SET_LED-style "
                      "hallucination signal)")
        log.write(f"Edit tools: pendingEdits="
                  f"{[e.get('file') + ':' + e.get('op', '') for e in (result.pending_edits or [])] or 'none'} "
                  f"editAttempts={result.edit_attempts}")

        log.write(f"Response mcpToolTurns={result.tool_turns} "
                  f"mcpToolNames={result.tool_names}")
        # Phase 3 skill-gate eval: activation is OBSERVED in the executed
        # trace (load_skill anywhere, incl. post-nudge — the nudge count
        # rides in the backend log slice above).
        if q.skill_expected is not None:
            result.skill_expected = q.skill_expected
            result.skill_activated = any(
                c.get("name") == "load_skill" for c in result.tool_calls)
            log.write(f"Skill gate: expected={q.skill_expected} "
                      f"activated={result.skill_activated} "
                      f"(trace={[c.get('name') for c in result.tool_calls]})")
        if result.usage:
            log.write(
                "Usage: completion_tokens=%s reasoning_tokens=%s truncated=%s "
                "events=%s" % (
                    result.usage.get("completionTokens"),
                    result.usage.get("reasoningTokens"),
                    result.usage.get("truncated"),
                    json.dumps(result.usage.get("events", []))[:500],
                )
            )
        log.write(f"Raw response keys: {sorted(response.keys())}")
        log.write(f"Answer ({len(result.response)} chars):")
        log.write(result.response)

        if "error" in response:
            result.status = "ERROR"
            result.error = str(response["error"])
            log.write(f"API error: {result.error}")
            print("ERROR", flush=True)
        else:
            # Tool-usage check
            used = set(result.tool_names)
            expected = set(q.expected_tools)
            result.tool_ok = (not q.require_tool) or bool(used & expected)
            if q.require_tool and not used:
                result.tool_ok = False

            # Answer check (memory criteria get the parsed printer-memory block)
            memory = extract_printer_memory(result.response)
            # Phase-4 ratchet (2026-09-22): artifact criteria are the
            # DEFAULT — the prose→draft path is deleted, so a declared
            # edit_criteria set IS the grading contract (the staged
            # pendingEdits are the deliverable). Questions without
            # edit_criteria are pure Q&A and keep their prose criteria.
            active_criteria = q.edit_criteria or q.criteria
            for kind, value in active_criteria:
                ok = criterion_ok(kind, value, result.response, memory=memory,
                                  tool_calls=result.tool_calls,
                                  pending_edits=result.pending_edits,
                                  change_set=result.change_set,
                                  tool_turns=result.tool_turns,
                                  edit_attempts=result.edit_attempts)
                result.checks.append((kind, value, ok))
            result.answer_ok = all(ok for _, _, ok in result.checks)
            result.checks, result.answer_ok = _ack_stall_override(
                result.checks, result.answer_ok, q.expect_no_ack_stall,
                result.ack_reprompts)
            if result.answer_ok and result.tool_ok:
                result.status = "PASS"
            elif result.answer_ok and q.require_tool:
                # Correct answer, but the required tool was not used as expected.
                result.status = "PASS_NO_TOOL" if not used else "PASS_WRONG_TOOL"
            else:
                result.status = "FAIL"

            if q.qid.startswith("MEMORY"):
                block, parsed = memory
                log.write(f"Printer memory block ({len(block)} chars):")
                log.write(block[:600] if block else "(no printer-memory block)")
                log.write(f"Parsed: {json.dumps(parsed, indent=2) if parsed else 'invalid/absent'}")

            log.write(f"Tool check: {'PASS' if result.tool_ok else 'FAIL'} "
                      f"(used={sorted(used)} expected={sorted(expected)})")
            for kind, value, ok in result.checks:
                log.write(f"  criterion {kind} {value!r}: {'PASS' if ok else 'FAIL'}")
            log.write(f"OVERALL: {result.status}")
            print(result.status, flush=True)

    return result


# ── Logging ────────────────────────────────────────────────────────────
class TestLog:
    def __init__(self, path: Path):
        self.path = path
        self._fh = open(path, "w", encoding="utf-8")

    def write(self, text: str) -> None:
        self._fh.write(text + "\n")
        self._fh.flush()

    def section(self, title: str) -> None:
        self.write("")
        self.write("=" * 80)
        self.write(title)
        self.write("=" * 80)

    def close(self) -> None:
        self._fh.close()


# ── Interactive setup ──────────────────────────────────────────────────
def _prompt(label: str, default: str = "", secret: bool = False) -> str:
    if default:
        suffix = f" [{default}]"
    else:
        suffix = ""
    if not sys.stdin.isatty():
        # Unattended run (piped/CI): never block on input. Use the default
        # when there is one; fail loudly instead of hanging when there isn't.
        if default:
            return default
        raise SystemExit(
            f"error: no TTY and no value for '{label}' — pass the "
            f"corresponding flag (see --help)"
        )
    if secret:
        value = getpass.getpass(f"{label}{suffix}: ")
        return value or default
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def resolve_settings(args: argparse.Namespace) -> dict:
    provider = args.provider
    if not provider:
        print("Available providers:")
        for i, name in enumerate(PROVIDER_ORDER, 1):
            print(f"  {i}. {name} ({PROVIDER_PRESETS[name]['label']})")
        choice = input(f"Provider [1-{len(PROVIDER_ORDER)}, default 1]: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(PROVIDER_ORDER):
            provider = PROVIDER_ORDER[int(choice) - 1]
        elif choice in PROVIDER_PRESETS:
            provider = choice
        else:
            provider = PROVIDER_ORDER[0]

    preset = PROVIDER_PRESETS[provider]

    model = args.model or _prompt("Model", preset["default_model"])

    api_key = args.api_key
    if not api_key:
        env_key = __import__("os").environ.get("KWC_TEST_API_KEY", "")
        api_key = env_key or ("" if preset["local"] else _prompt("API key", secret=True))

    api_url = args.api_url
    if not api_url:
        if preset["local"]:
            # openai-compatible: cloud https endpoints (DeepSeek, OpenRouter,
            # ...) take a full API URL; --host/--port remain the quick local
            # entry path (mirrors the frontend ChatSettingsPanel).
            if args.host or args.port:
                host = args.host or _prompt("Host", "localhost")
                port = args.port or _prompt("Port", "1234")
                api_url = f"http://{host}:{port}/v1/chat/completions"
            else:
                api_url = _prompt("API URL", preset["default_url"])
        else:
            api_url = _prompt("API URL", preset["default_url"])

    # Cloud OpenAI-compatible endpoints require an API key (https => cloud),
    # matching the backend's _is_local_provider(provider, api_url) split.
    if preset["local"] and not api_key and api_url.strip().lower().startswith("https://"):
        env_key = __import__("os").environ.get("KWC_TEST_API_KEY", "")
        api_key = env_key or _prompt("API key", secret=True)

    max_tokens = args.max_tokens or int(_prompt("Max tokens", "4096"))
    temperature = (
        args.temperature if args.temperature is not None
        else float(_prompt("Temperature", "0.7"))
    )
    base_url = args.base_url or _prompt("Backend base URL", "http://localhost:8099")

    return {
        "provider": provider,
        "model": model,
        "api_key": api_key,
        "api_url": api_url,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "tool_protocol": args.tool_protocol or "auto",
        "native_catalog": native_catalog_setting(args),
        "merge_system_messages": args.merge_system_messages,
        "reasoning_effort": (args.reasoning_effort or "default").strip() or "default",
        "edit_tools": edit_tools_setting(args),
        "force_skill_active": bool(getattr(args, "force_skill_active", False)),
        "base_url": base_url,
    }


def edit_tools_setting(args: argparse.Namespace) -> bool | None:
    """--edit-tools on/off/auto: default None (server behavior — the write
    tools are product behavior since the Phase-6 flag removal).
    Per-question overrides win; 'off' forces the read-only
    arm for a whole run (write tools never advertised)."""
    value = getattr(args, "edit_tools", "auto")
    return {"on": True, "off": False}.get(value, None)


def native_catalog_setting(args: argparse.Namespace) -> bool | None:
    """--native-catalog auto/off/always -> None/False/True (the
    ChatRequest.nativeCatalog wire shape). None = backend auto: the head
    catalog rides only where it is the model's only channel (text turns,
    tools-blind endpoints). 'always' = the pre-trim control arm."""
    value = getattr(args, "native_catalog", "auto")
    return {"off": False, "always": True}.get(value, None)


# ── Question selection ─────────────────────────────────────────────────
def parse_question_filter(spec: str, questions: list[TestQuestion]) -> list[int]:
    """Parse a selection spec into zero-based indices into ``questions``.

    Tokens are comma-separated; each is one of:
      87              1-based positional index (legacy)
      1-5             1-based positional range (legacy)
      TRIDENT-15      exact QID (case-insensitive)
      TRIDENT         whole family (every QID starting with TRIDENT-)
      AMBI-0* / AMB*  glob via fnmatch (case-insensitive)
      EDIT-01..06     QID range within one family; the '..' end may be
                      bare digits ('06') or a full QID ('EDIT-06').
                      '..' is used (not '-') so QIDs' own dashes stay safe.

    Retired questions make positional indexes drift as the bank grows, so
    QID-based selection is the stable spelling. Unknown tokens and
    out-of-range indexes raise ValueError (never a silent empty selection).
    """
    count = len(questions)
    qids_upper = [q.qid.upper() for q in questions]

    def alpha_prefix(qid: str) -> str:
        """Family prefix of a QID: 'TRIDENT-15' -> 'TRIDENT', 'Q01' -> 'Q'."""
        return re.sub(r"-?\d+$", "", qid)

    families = sorted({alpha_prefix(qid) for qid in qids_upper})
    indices: set[int] = set()

    def fail(msg: str) -> None:
        raise ValueError(f"{msg} (families: {', '.join(families)}; "
                         f"use --list-questions to see QIDs)")

    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        up = part.upper()
        if re.fullmatch(r"\d+(-\d+)?", part):
            if "-" in part:
                lo, _, hi = part.partition("-")
                indices.update(range(max(0, int(lo) - 1), min(count, int(hi))))
            else:
                idx = int(part) - 1
                if 0 <= idx < count:
                    indices.add(idx)
                else:
                    fail(f"index {part} out of range 1..{count}")
            continue
        if ".." in up:
            lo_tok, _, hi_tok = up.partition("..")
            m_lo = re.fullmatch(r"(.*?)(\d+)", lo_tok)
            if m_lo is None:
                fail(f"bad QID range '{part}' (expected FAMILY-nn..mm)")
                raise ValueError  # unreachable; narrows m_lo for type checkers
            family, lo_num = (m_lo.group(1), int(m_lo.group(2)))
            m_hi = re.search(r"(\d+)$", hi_tok)
            hi_num = int(m_hi.group(1)) if m_hi else None
            matched = []
            for i, qid in enumerate(qids_upper):
                m = re.fullmatch(rf"{re.escape(family)}(\d+)", qid)
                if not m:
                    continue
                num = int(m.group(1))
                if num >= lo_num and (hi_num is None or num <= hi_num):
                    matched.append(i)
            if not matched:
                fail(f"QID range '{part}' matches no questions")
            indices.update(matched)
            continue
        matched = [i for i, qid in enumerate(qids_upper) if qid == up]
        if not matched and ("*" in up or "?" in up):
            matched = [i for i, qid in enumerate(qids_upper)
                       if fnmatch.fnmatch(qid, up)]
        if not matched:
            # Family token: every QID whose alpha prefix equals it
            # ('TRIDENT' -> TRIDENT-01..16, 'Q' -> Q01..Q20).
            matched = [i for i, qid in enumerate(qids_upper)
                       if alpha_prefix(qid) == up]
        if not matched:
            fail(f"unknown question '{part}'")
        indices.update(matched)
    return sorted(indices)


# ── Main ───────────────────────────────────────────────────────────────
def exit_code_for(failed, errored, conditional) -> int:
    """Process exit code for a finished run (review round-1 F11).

    0 = every question clean; 2 = at least one FAIL or ERROR (unchanged);
    3 = no hard failure but at least one CONDITIONAL pass — the answer was
    right yet the required tool was never called (PASS*) or the wrong tool
    was called (PASS+). Before this, a leg whose every required tool was
    skipped still exited 0, so CI could not tell 'tool-use compliance' from
    'answered without the tool'. 1 stays fatal-setup, 3 also flags the
    API-key-leak guard.
    """
    if failed or errored:
        return 2
    if conditional:
        return 3
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Test AI chat accuracy and MCP tool usage against the running backend.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--base-url", default="", help="Backend base URL, e.g. http://localhost:8099")
    parser.add_argument("--provider", default="", choices=list(PROVIDER_PRESETS.keys()),
                        help="AI provider (prompted if omitted)")
    parser.add_argument("--model", default="", help="Model name (prompted if omitted)")
    parser.add_argument("--api-key", default="", help="API key (prompted if omitted; "
                        "env KWC_TEST_API_KEY also works; never logged or written "
                        "to output files)")
    parser.add_argument("--api-url", default="", help="Full API URL; for openai-compatible "
                        "an https URL means cloud (DeepSeek etc.), otherwise host/port is used")
    parser.add_argument("--host", default="", help="Host for openai-compatible local server")
    parser.add_argument("--port", default="", help="Port for openai-compatible local server")
    parser.add_argument("--max-tokens", default=0, type=int, help="Max tokens per reply")
    parser.add_argument("--temperature", default=None, type=float,
                        help="Sampling temperature 0-2 (default 0.7)")
    parser.add_argument("--reasoning-effort", default="default",
                        help="Reasoning effort level sent to the provider "
                             "('default' = send nothing, model decides; other levels ride as "
                             "top-level reasoning_effort and are honored by the "
                             "openai-compatible provider only — see /ai/reasoning-levels)")
    parser.add_argument("--tool-protocol", default="auto",
                        choices=["auto", "native", "text"],
                        help="Tool-calling protocol sent to the backend: "
                             "'auto' (default; local http -> text ```tool "
                             "protocol, cloud https -> native function "
                             "calling), 'native' (force OpenAI native "
                             "tool_calls for local llama.cpp servers too), "
                             "'text' (force the text protocol everywhere)")
    # 2026-11-22 head-trim A/B: 'auto' ships the product behavior (head
    # catalog only on text turns / tools-blind endpoints), 'off' forces the
    # trimmed native head, 'always' restores the pre-trim duplication tax.
    parser.add_argument("--native-catalog", default="auto",
                        choices=["auto", "off", "always"],
                        help="Head tool-catalog channel for native turns: "
                             "'auto' (product default: catalog only where "
                             "it is the only channel), 'off' (always "
                             "trimmed), 'always' (pre-trim shape — the "
                             "A/B control arm)")
    # C2 (improve/ai-chat-cache-hit-miss): the backend DEFAULT flipped to
    # mergeSystemMessages=false — volatile seam blocks ride the tail (wire-shape
    # ladder). The harness default MUST track the product default or a bank leg
    # silently measures the retired head-merge path. --merge-system-messages is
    # now a MEANINGFUL A/B control arm (pre-C2 shape via explicit override).
    parser.add_argument("--merge-system-messages", action="store_true",
                        help="A/B control arm: send mergeSystemMessages=true "
                             "to restore the pre-C2 head-merge wire shape.")
    parser.add_argument("--no-merge-system-messages", action="store_false",
                        dest="merge_system_messages",
                        help="Product default (sent explicitly): keep seam "
                             "blocks at the trailing position (wire-shape "
                             "ladder handles strict templates).")
    parser.set_defaults(merge_system_messages=False)
    parser.add_argument("--edit-tools", default="auto", choices=["auto", "on", "off"],
                        help="Tool-mediated editing for questions without a "
                             "per-question override: 'auto' follows the server "
                             "default (write tools ON — product behavior), "
                             "'off' forces the read-only arm (no write tools "
                             "advertised)")
    parser.add_argument("--force-skill-active", action="store_true",
                        help="Skill-gate A/B arm: send editSkill=true so the "
                             "write tools are advertised immediately (edit law "
                             "force-loaded) instead of waiting for the model "
                             "to call load_skill. SKILL-* evals run with this "
                             "OFF to measure model-triggered activation")
    parser.add_argument("--questions", default="", metavar="SPEC",
                        help="Subset by QID or index, e.g. 'TRIDENT-15',"
                             " 'AMBI-0*', 'TOOL-01..06', 'TRIDENT,EDIT', '1-5,8'."
                             " QIDs are stable across bank changes; indexes drift.")
    parser.add_argument("--start", default=0, type=int,
                        help="Start at question N (1-based), running N..end. "
                             "Ignored when --questions is set.")
    parser.add_argument("--question", action="append", default=[], metavar="TEXT",
                        help="Ad-hoc question to run INSTEAD of the bank (repeatable "
                             "for several one-offs). Takes priority over --questions "
                             "and --start. QID: AD-01, AD-02, ...")
    parser.add_argument("--check", action="append", default=[], metavar="TEXT",
                        help="Case-insensitive substring the answer must contain "
                             "(repeatable). With one --question every --check "
                             "applies to it; with several, check N pairs with "
                             "question N.")
    parser.add_argument("--list-questions", action="store_true",
                        help="Print the question bank and exit")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR),
                        help="Directory for the log and results JSON")
    parser.add_argument("--timeout", default=600, type=float,
                        help="Per-request timeout in seconds")
    parser.add_argument("--delay", default=0.0, type=float,
                        help="Seconds to sleep between questions (rate-limit pacing)")
    parser.add_argument("--include-memory", action="store_true",
                        help="Also test printer-memory auto-fill: back up the backend's "
                             "printer memory, blank it, run MEMORY-01..03, then restore it")
    args = parser.parse_args()

    questions = build_questions() + build_macro_questions() + build_trident_questions() + build_ambiguity_questions() + build_setup_questions() + build_live_context_questions() + build_edit_tool_questions() + build_rename_questions() + build_comment_questions() + build_skill_gate_questions() + build_tool_coverage_questions() + build_ack_guard_questions() + build_bulk_questions() + build_simtool_questions() + build_macro_skill_questions()
    if args.include_memory:
        questions += build_memory_questions()
    if args.list_questions:
        families: dict[str, list[str]] = {}
        print(f"{'IDX':>4}  {'QID':<12} {'TOOLS':<45} TITLE")
        print("-" * 112)
        for i, q in enumerate(questions, start=1):
            tools = ",".join(q.expected_tools) if q.expected_tools else "(any/none)"
            print(f"{i:>4}  {q.qid:<12} {tools:<45} {q.title}")
            families.setdefault(re.sub(r"-?\d+$", "", q.qid), []).append(q.qid)
        print()
        print("Families (for --questions): "
              + ",  ".join(f"{fam} ({len(m)})" for fam, m in families.items()))
        print("e.g. --questions TOOL   or   --questions TOOL-01..06   or"
              "   --questions TRIDENT-15,AMBI-03")
        return 0

    # Ad-hoc one-off questions (--question) are appended to the bank so they
    # flow through the exact same request/eval path as bank questions. When
    # any are given they take priority over --questions and --start: only the
    # ad-hoc questions run.
    #
    # --check criteria pairing:
    #   * exactly one --question  -> every --check applies to it (the common
    #     "one prompt, several required substrings" case);
    #   * several --question      -> check[i] pairs with question[i]; a question
    #     with no check has no criteria (always passes, manual review).
    # Without any --check the question always passes and the full answer +
    # tools land in the log for manual review.
    adhoc: list[TestQuestion] = []
    for i, text in enumerate(args.question, start=1):
        if not text.strip():
            parser.error("--question requires non-empty text")
        if len(args.question) == 1:
            checks = args.check
        else:
            checks = [args.check[i - 1]] if i - 1 < len(args.check) else []
        criteria = tuple(("contains", c) for c in checks)
        adhoc.append(TestQuestion(
            qid=f"AD-{i:02d}",
            title=text.strip().splitlines()[0][:60],
            text=text.strip(),
            require_tool=False,
            criteria=criteria,
        ))
    if len(args.question) > 1 and len(args.check) > len(args.question):
        parser.error(f"--check given without a matching --question "
                     f"({len(args.check)} checks for {len(args.question)} questions)")
    if adhoc:
        questions += adhoc

    # Validate the selection BEFORE any interactive prompts so bad values
    # fail fast with the family list instead of an empty run or a hang on
    # the provider prompt.
    if args.questions and not args.question:
        try:
            parse_question_filter(args.questions, questions)
        except ValueError as exc:
            parser.error(str(exc))
    if args.start and not args.questions and not args.question \
            and (args.start < 1 or args.start > len(questions)):
        parser.error(f"--start must be between 1 and {len(questions)}")

    settings = resolve_settings(args)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = output_dir / f"ai_chat_accuracy_{timestamp}.log"
    results_path = output_dir / f"ai_chat_accuracy_{timestamp}.json"
    log = TestLog(log_path)

    base_url = settings["base_url"].rstrip("/")

    # Sanitized settings for logging — never write the API key.
    log_settings = dict(settings)
    log_settings["api_key"] = "***" if settings["api_key"] else "(none)"

    log.section(f"AI Chat Accuracy Test — {datetime.now().isoformat()}")
    log.write(f"Settings (sanitized): {json.dumps(log_settings, indent=2)}")
    log.write(f"Question count: {len(questions)}")
    log.write(f"Backend chat log: {BACKEND_CHAT_LOG}")
    log.write(f"Run output: {log_path}")

    # Health check
    print(f"Checking backend at {base_url}/health ...")
    try:
        health = http_get_json(base_url + "/health", timeout=10)
        log.write(f"\nHealth check: {json.dumps(health)}")
        print(f"Backend healthy: {health}")
    except Exception as exc:  # noqa: BLE001
        msg = (f"Backend not reachable at {base_url} — start it first "
               f"(cd backend && source venv/bin/activate && python main.py). "
               f"Error: {exc}")
        log.section("FATAL")
        log.write(msg)
        log.close()
        print(msg, file=sys.stderr)
        return 1

    if adhoc:
        # Ad-hoc questions only — the bank is listed in the log but not run.
        selected = list(range(len(questions) - len(adhoc), len(questions)))
    elif args.questions:
        selected = parse_question_filter(args.questions, questions)
    elif args.start:
        selected = list(range(args.start - 1, len(questions)))
    else:
        selected = list(range(len(questions)))
    if not selected:
        print("No questions selected (check --questions syntax).", file=sys.stderr)
        log.close()
        return 1

    # Echo the resolved selection as QIDs so the run log always records
    # exactly which questions ran, independent of positional drift.
    sel_qids = ", ".join(questions[i].qid for i in selected)
    log.write(f"Selected {len(selected)}/{len(questions)}: {sel_qids}")
    print(f"Selected {len(selected)}/{len(questions)}: {sel_qids}")

    log.section("Questions")
    for i, q in enumerate(questions):
        log.write(f"{q.qid} [{q.title}]")
        log.write(f"  tools_expected: {', '.join(q.expected_tools) if q.expected_tools else '(none required)'}")
        log.write(f"  criteria: {list(q.criteria)}")
        log.write(f"  prompt: {q.text[:300]}{'...' if len(q.text) > 300 else ''}")

    results: list[QuestionResult] = []
    print(f"\nRunning {len(selected)} of {len(questions)} questions against "
          f"provider={settings['provider']} model={settings['model']}")

    memory_backup: dict | None = None
    try:
        for idx in selected:
            q = questions[idx]
            if args.delay > 0 and idx != selected[0]:
                log.write(f"Delaying {args.delay}s before {q.qid} (rate-limit pacing)")
                time.sleep(args.delay)
            # Blank printer memory right before the MEMORY questions so the
            # backend injects the auto-fill prompt (fresh chats pick it up).
            if args.include_memory and q.qid.startswith("MEMORY") and memory_backup is None:
                memory_backup = blank_printer_memory(base_url)
                log.section("PRINTER MEMORY TEST SETUP")
                log.write(f"Backed up current printer memory ({len(memory_backup)} fields) "
                          f"and blanked it to trigger the auto-fill prompt.")
                log.write("The original memory is restored after the run.")
                print(f"\n[printer-memory] backed up {len(memory_backup)} fields, blanked "
                      f"for {q.qid}+ (restored after run)")
            results.append(run_one_question(q, settings, args, log, base_url))
    finally:
        if memory_backup is not None:
            try:
                restore_printer_memory(base_url, memory_backup)
                log.write(f"\n[restore] printer memory restored: {json.dumps(memory_backup)}")
                print(f"\n[printer-memory] restored original memory "
                      f"({len(memory_backup)} fields)")
            except Exception as exc:  # noqa: BLE001
                msg = (f"\n[restore FAILED] printer memory was NOT restored! Restore manually "
                       f"via PUT /api/printer-memory with: {json.dumps(memory_backup)} "
                       f"Error: {exc}")
                log.write(msg)
                print(msg, file=sys.stderr)

    # ── Summary ──
    log.section("SUMMARY")
    passed = [r for r in results if r.status == "PASS"]
    failed = [r for r in results if r.status == "FAIL"]
    errored = [r for r in results if r.status == "ERROR"]
    no_tool = [r for r in results if r.status == "PASS_NO_TOOL"]
    wrong_tool = [r for r in results if r.status == "PASS_WRONG_TOOL"]

    log.write(f"Total: {len(results)}  Passed: {len(passed)}  Failed: {len(failed)}  "
              f"Errors: {len(errored)}")
    if no_tool or wrong_tool:
        log.write(f"Conditional: {len(no_tool)} correct-but-no-tool, "
                  f"{len(wrong_tool)} correct-but-wrong-tool")
    log.write(f"Answer accuracy: {len([r for r in results if r.answer_ok])}/{len(results)}")
    log.write(f"Tool-usage accuracy: {len([r for r in results if r.tool_ok])}/{len(results)}")
    # Phase 3 skill-gate eval: activation rate on should-trigger labels and
    # false-positive rate on should-not-trigger labels. Plan gate: <90%
    # activation => iterate the skill DESCRIPTION (never a regex
    # auto-activation fallback — intent law).
    skill_pos = [r for r in results if getattr(r, "skill_expected", None) is True]
    skill_neg = [r for r in results if getattr(r, "skill_expected", None) is False]
    pos_act = [r for r in skill_pos if r.skill_activated]
    neg_fp = [r for r in skill_neg if r.skill_activated]
    if skill_pos or skill_neg:
        log.write("")
        log.write(f"Skill activation: {len(pos_act)}/{len(skill_pos)}"
                  + (f" ({100 * len(pos_act) / len(skill_pos):.0f}%)" if skill_pos else "")
                  + f"   False positives: {len(neg_fp)}/{len(skill_neg)}"
                  + (f" ({100 * len(neg_fp) / len(skill_neg):.0f}%)" if skill_neg else ""))
        if skill_pos and len(pos_act) / len(skill_pos) < 0.9:
            log.write("  GATE: activation <90% — iterate the skill description")
        for r in skill_pos + skill_neg:
            log.write(f"  {r.qid} expected={r.skill_expected} "
                      f"activated={r.skill_activated} status={r.status}")
    truncated_results = [r for r in results if (r.usage or {}).get("truncated")]
    token_values: list[int] = []
    for r in results:
        tok = (r.usage or {}).get("completionTokens")
        if isinstance(tok, int):
            token_values.append(tok)
    avg_tokens = (sum(token_values) / len(token_values)) if token_values else None
    log.write("")
    log.write(f"{'QID':<5} {'STATUS':<15} {'ANSWER':<7} {'TOOL':<7} {'TURNS':<6} {'TOKENS':<8} TOOLS USED")
    for r in results:
        usage = r.usage or {}
        tokens = usage.get("completionTokens")
        tok_s = str(tokens) if tokens is not None else "-"
        if usage.get("truncated"):
            tok_s += "*"  # * = hit max_tokens (finish_reason=length), possibly truncated
        log.write(f"{r.qid:<5} {r.status:<15} {str(r.answer_ok):<7} {str(r.tool_ok):<7} "
                  f"{str(r.tool_turns if r.tool_turns is not None else '-'):<6} "
                  f"{tok_s:<8} {','.join(r.tool_names) or '-'}")
    if truncated_results:
        log.write("")
        log.write(f"Truncated (hit max_tokens budget, finish_reason=length): {len(truncated_results)}")
        for r in truncated_results:
            usage = r.usage or {}
            log.write(f"  {r.qid} {r.title} (tokens={usage.get('completionTokens')} "
                      f"reasoning={usage.get('reasoningTokens')})")
    if avg_tokens is not None:
        log.write(f"Average completion tokens per question: {avg_tokens:.0f} "
                  f"(over {len(token_values)} questions reporting usage)")
    if no_tool or wrong_tool:
        log.write("")
        log.write("Conditional passes (correct answer, tool requirement missed):")
        for r in no_tool + wrong_tool:
            log.write(f"  {r.qid} {r.title} ({r.status}, tools={','.join(r.tool_names) or '-'})")
    if failed:
        log.write("")
        log.write("Failed questions:")
        for r in failed:
            log.write(f"  {r.qid} {r.title} (answer={r.answer_ok} tool={r.tool_ok})")
    if errored:
        log.write("")
        log.write("Errored questions:")
        for r in errored:
            log.write(f"  {r.qid} {r.title}: {r.error}")

    raw_used = {t for r in results for t in r.tool_names}
    exercised = raw_used & set(ALL_TOOLS)
    unknown_attempts = sorted(raw_used - set(ALL_TOOLS))
    missing = [t for t in ALL_TOOLS if t not in exercised]
    log.write("")
    log.write(f"Tools exercised ({len(exercised)}/{len(ALL_TOOLS)}): "
              f"{', '.join(sorted(exercised)) or '(none)'}")
    if unknown_attempts:
        log.write(f"Unknown tool names attempted by model (not real MCP tools): "
                  f"{', '.join(unknown_attempts)}")
    if missing:
        log.write(f"Tools NEVER used: {', '.join(missing)}")

    # Machine-readable copy
    with open(results_path, "w", encoding="utf-8") as fh:
        json.dump({
            "run_at": datetime.now().isoformat(),
            "settings": log_settings,
            "results": [vars(r) for r in results],
            "tools_exercised": sorted(exercised),
            "unknown_tool_attempts": unknown_attempts,
            "tools_missing": missing,
        }, fh, indent=2)

    # Belt-and-suspenders: never let the raw API key end up in any output
    # file (run log or results JSON), so reports/ can be shared or pushed
    # safely. The key is redacted as '***' above; this is a final check.
    if settings["api_key"]:
        leaked: list[str] = []
        for p in (log_path, results_path):
            try:
                raw = p.read_text(encoding="utf-8", errors="replace")
                if settings["api_key"] in raw:
                    leaked.append(str(p))
            except OSError:
                pass
        if leaked:
            msg = ("SECURITY: raw API key found in output file(s): "
                   + ", ".join(leaked)
                   + ". Delete these files before sharing or pushing.")
            log.write(msg)
            print(msg, file=sys.stderr)
            log.close()
            return 3

    log.close()

    # Console summary
    no_tool = [r for r in results if r.status == "PASS_NO_TOOL"]
    wrong_tool = [r for r in results if r.status == "PASS_WRONG_TOOL"]
    conditional = no_tool + wrong_tool
    print("\n" + "=" * 60)
    print(f"SUMMARY — {len(passed)}/{len(results)} passed "
          f"({len(failed)} failed, {len(errored)} errored"
          + (f", {len(conditional)} conditional" if conditional else "") + ")")
    print(f"Answer accuracy: {len([r for r in results if r.answer_ok])}/{len(results)}")
    print(f"Tool-usage accuracy: {len([r for r in results if r.tool_ok])}/{len(results)}")
    if skill_pos or skill_neg:
        print(f"Skill activation: {len(pos_act)}/{len(skill_pos)} | "
              f"false positives: {len(neg_fp)}/{len(skill_neg)}")
    if truncated_results:
        print(f"Truncated (hit max_tokens): {len(truncated_results)} "
              f"-> {', '.join(r.qid for r in truncated_results)}")
    if avg_tokens is not None:
        print(f"Average tokens per question: {avg_tokens:.0f} (over {len(token_values)} questions)")
    marks = {"PASS": "PASS", "PASS_NO_TOOL": "PASS*", "PASS_WRONG_TOOL": "PASS+",
             "ERROR": "ERR "}
    for r in results:
        mark = marks.get(r.status, "FAIL")
        usage = r.usage or {}
        tok = usage.get("completionTokens")
        tok_s = f" tok={tok}" if tok is not None else ""
        if usage.get("truncated"):
            tok_s += " TRUNC"
        print(f"  {r.qid} {mark}  tools=[{','.join(r.tool_names) or '-'}]"
              f"{tok_s}  {r.title}")
    if conditional:
        print("  * = correct answer, required tool not called "
              "| + = correct answer, wrong tool called")
    print(f"\nTools exercised: {len(exercised)}/{len(ALL_TOOLS)}")
    if unknown_attempts:
        print(f"Unknown tool attempts (not real MCP tools): {', '.join(unknown_attempts)}")
    if missing:
        print(f"Tools NEVER used: {', '.join(missing)}")
    print(f"\nFull log: {log_path}")
    print(f"Machine-readable: {results_path}")
    return exit_code_for(failed, errored, conditional)


if __name__ == "__main__":
    sys.exit(main())
