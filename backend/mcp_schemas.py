"""MCP tool schema definitions — the payload of McpServer._list_tools().

Pure data: one JSON-Schema dict per tool, in the order advertised to clients.
Split out of mcp_server.py (LF-B2) so the server module keeps the engine,
dispatch and handlers while the 800-line schema literal lives here.
"""
from __future__ import annotations

from typing import Any


def tool_schemas(max_read_chars: int) -> list[dict[str, Any]]:
    return [
        {
            "name": "search_klipper_docs",
            "description": (
                "Search all bundled Klipper documentation by query. "
                "Returns up to 10 ranked results with source filename, score, and snippet. "
                "Hits inside Config_Reference.md include the enclosing config section "
                "(e.g. '## Config_Reference.md [extruder]') so you can jump straight to "
                "get_config_reference_section; preamble matches are marked '(top of file)'."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query — keywords, section names, or natural language",
                    },
                    "limit": {
                        "type": "number",
                        "description": "Max results (default 10)",
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "read_klipper_doc",
            "description": (
                "Read the full content of a Klipper documentation file by filename "
                "(with or without .md extension). Supports pagination via offset/limit."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Document filename (e.g. 'Config_Reference.md', 'Bed_Mesh', 'G-Codes.md')",
                    },
                    "offset": {
                        "type": "number",
                        "description": "Character offset to start reading from (default 0)",
                        "default": 0,
                    },
                    "limit": {
                        "type": "number",
                        "description": "Max characters to return (default 16000)",
                        "default": max_read_chars,
                    },
                },
                "required": ["filename"],
            },
        },
        {
            "name": "list_klipper_docs",
            "description": "List all available Klipper documentation files with their headings and metadata.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "list_config_reference_sections",
            "description": (
                "List every config section supported by Klipper (from "
                "Config_Reference.md), e.g. '[printer]', '[bed_mesh]', "
                "'[gcode_arcs]'. Use this BEFORE adding or editing a "
                "section to discover the exact section name, then fetch "
                "it with get_config_reference_section(section_name=...). "
                "No arguments."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "get_config_reference_section",
            "description": (
                "Extract a specific configuration section from Config_Reference.md by section name. "
                "Returns the full section text with all parameters, defaults, and aliases. "
                "Example section names: 'bed_mesh', 'extruder', 'stepper_x', 'probe', 'heater_fan'. "
                "Pass 'list_sections': true to get ONLY the section headers (lean index of "
                "what the reference supports) before picking one. "
                "To fetch SEVERAL sections in one call, pass 'sections' as a list "
                "(e.g. sections=['extruder', 'input_shaper'])."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "section_name": {
                        "type": "string",
                        "description": "Klipper config section name (e.g. 'bed_mesh', 'extruder', 'stepper_x')",
                    },
                    "list_sections": {
                        "type": "boolean",
                        "description": (
                            "When true, return only the section headers of "
                            "Config_Reference.md (e.g. '[printer]', '[bed_mesh]') "
                            "instead of content — lean context to pick which "
                            "section to read."
                        ),
                    },
                    "sections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of config section names to fetch in "
                            "one call (e.g. ['extruder', 'input_shaper'])."
                        ),
                    },
                },
            },
        },
        {
            "name": "validate_klipper_config",
            "description": (
                "Validate a config text BLOCK YOU WROTE in this "
                "conversation (a draft section or snippet). Parse and "
                "validate a Klipper config block. Returns structured "
                "results: parsed sections with their parameters, any "
                "errors or warnings, and the raw config text. To check "
                "the user's ACTUAL saved config files instead, use "
                "validate_config_project — this tool only validates the "
                "text you pass it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "config_text": {
                        "type": "string",
                        "description": "Klipper config text (one or more sections with parameters)",
                    },
                    "filename": {
                        "type": "string",
                        "description": "Config filename hint (default: 'printer.cfg')",
                        "default": "printer.cfg",
                    },
                },
                "required": ["config_text"],
            },
        },
        {
            "name": "search_example_configs",
            "description": (
                "Search bundled example Klipper configurations by board, printer, or feature keyword. "
                "Returns matching filenames with their category and a preview snippet. "
                "Use read_example_config to get the full file content."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (e.g. 'voron', 'ender3', 'skr mini', 'bltouch', 'adxl345')",
                    },
                    "limit": {
                        "type": "number",
                        "description": "Max results (default 10)",
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "read_example_config",
            "description": (
                "Read the full content of a bundled example Klipper config file by filename "
                "(with or without .cfg extension). "
                "Use search_example_configs first to find the exact filename."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Config filename (e.g. 'generic-bigtreetech-skr-mini-e3-v3.0.cfg', 'printer-voron-2.4-octopus.cfg')",
                    },
                },
                "required": ["filename"],
            },
        },
        {
            "name": "search_user_configs",
            "description": (
                "Search the user's local configuration files (in the 'user_configs' directory). "
                "Returns matching filenames with a preview snippet. "
                "Hits inside a section are annotated with the enclosing Klipper section "
                "(e.g. '## printer.cfg [extruder]') so you can jump straight to "
                "read_user_config with section=; preamble matches (includes, header "
                "comments) are marked '(top of file)'. "
                "Each hit also carries a REFERENCES checklist: every word-bounded "
                "occurrence of the query in that file with section + line number "
                "(e.g. \"[gcode_macro PRINT_START] x1 (L10): Level_Bed\") — rename or "
                "'every reference' jobs MUST edit from this list and re-search until "
                "every count reads 0; the count is a done-check. For several names at "
                "once use keywords=['level_bed', 'old_probe_home'] (ONE call, per-name "
                "counts)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (e.g. 'voron', 'skr', 'bed_mesh')",
                    },
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Several exact names to sweep in ONE call "
                            "(e.g. ['level_bed', 'old_probe_home']); each "
                            "name gets its own per-file reference count. "
                            "Takes the place of query for multi-name jobs."
                        ),
                    },
                    "limit": {
                        "type": "number",
                        "description": "Max results (default 10)",
                        "default": 10,
                    },
                },
            },
        },
        {
            "name": "list_user_configs",
            "description": (
                "List all user configuration files available to the assistant, "
                "from both the printer host's native config path and imported user configs "
                "(including subfolders). Use this to discover which files exist "
                "before reading one — e.g. when the user names a macro or section "
                "without saying which file it is in."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "list_user_config_sections",
            "description": (
                "List the section headers inside one user config file "
                "(filename='printer.cfg' required), e.g. '[printer]', "
                "'[extruder]', '[gcode_macro PRINT_START]'. Use this to see "
                "what a file already contains before editing or answering — "
                "then read a section with read_user_config(section=...). "
                "Mirrors list_config_reference_sections but for the user's files."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": (
                            "Config filename (e.g. 'printer.cfg' or "
                            "'configs/my_config.cfg')"
                        ),
                    },
                },
                "required": ["filename"],
            },
        },
        {
            "name": "read_user_config",
            "description": (
                "Read a user configuration file from the 'user_configs' directory. "
                "Use search_user_configs first to find the exact filename. "
                "Pass 'list_sections': true to get ONLY the section headers (lean "
                "context); then read the sections you need with 'section' (single, "
                "e.g. section='extruder') or 'sections' (batch, e.g. "
                "sections=['extruder', '[gcode_macro FIX_ME]']) to fetch several in "
                "ONE call — prefer batching when you need multiple sections. Pass "
                "'files' (e.g. files=['printer.cfg', 'aux_fan.cfg']) to read "
                "SEVERAL WHOLE files in one call. Pass 'whole_file': true to get one "
                "entire file (use only when you really need the whole overview). Do "
                "NOT read config for from-scratch macro creation unless you need a "
                "specific value. Call this FIRST whenever the user names a config "
                "file to edit or inspect — do not ask the user to provide the content."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Config filename (e.g. 'my_printer.cfg')",
                    },
                    "list_sections": {
                        "type": "boolean",
                        "description": (
                            "When true, return only the section headers of the "
                            "file (e.g. '[printer]', '[bed_mesh]') instead of "
                            "content — lean context to pick which section to read."
                        ),
                    },
                    "section": {
                        "type": "string",
                        "description": (
                            "Optional section header to read only that section "
                            "(e.g. 'extruder' or '[gcode_macro FIX_ME]') instead "
                            "of the whole file (partial context)."
                        ),
                    },
                    "sections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of section headers to read in one call "
                            "(e.g. ['extruder', '[bed_mesh]']). Prefer this over "
                            "repeated single-section reads when you need several."
                        ),
                    },
                    "whole_file": {
                        "type": "boolean",
                        "description": (
                            "When true, return the entire file content. Use only "
                            "when you really need the whole overview; prefer "
                            "section/sections for targeted reads."
                        ),
                    },
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of config filenames to read in one "
                            "call, each returned as a whole file (e.g. "
                            "['printer.cfg', 'aux_fan.cfg'])."
                        ),
                    },
                },
                "required": ["filename"],
            },
        },
        {
            "name": "detect_board",
            "description": (
                "Analyze a Klipper config snippet and detect the likely printer "
                "board type and MCU family from common pin names, MCU definitions, "
                "and section patterns. Also cross-references the pin layout "
                "against the bundled reference config library: a strong single "
                "match identifies the board even when the text never names it, "
                "and near-matches are listed as reference files worth reading."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "config_text": {
                        "type": "string",
                        "description": "Klipper config text containing [mcu] or pin definitions",
                    },
                },
                "required": ["config_text"],
            },
        },
        {
            "name": "calculate_rotation_distance",
            "description": (
                "Calculate rotation_distance for a Klipper stepper config. "
                "Supports three methods: leadscrew (pitch + starts), belt-driven "
                "(pulley teeth + belt pitch), or deriving from existing steps_per_mm. "
                "Returns the exact rotation_distance value with the formula used."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "enum": ["leadscrew", "belt", "from_steps_per_mm"],
                        "description": "Calculation method: 'leadscrew' for Z leadscrews, 'belt' for belt-driven axes, 'from_steps_per_mm' if you already know steps_per_mm",
                    },
                    "pitch": {
                        "type": "number",
                        "description": "Leadscrew pitch in mm per rotation (e.g. 2 for a standard 2mm pitch leadscrew). Required for 'leadscrew' method.",
                    },
                    "starts": {
                        "type": "number",
                        "description": "Number of leadscrew starts (default: 1). Most leadscrews are single-start. A 4-start leadscrew with 8mm pitch would have starts=4, pitch=2.",
                    },
                    "pulley_teeth": {
                        "type": "number",
                        "description": "Number of teeth on the pulley attached to the motor. Required for 'belt' method.",
                    },
                    "belt_pitch": {
                        "type": "number",
                        "description": "Belt pitch in mm (default: 2 for GT2 belts). Required for 'belt' method.",
                    },
                    "motor_steps": {
                        "type": "number",
                        "description": "Motor steps per revolution (default: 200 for NEMA17 steppers). Used with 'from_steps_per_mm' method.",
                    },
                    "microsteps": {
                        "type": "number",
                        "description": "Microsteps configured in the stepper driver (e.g. 16). Used with 'from_steps_per_mm' method.",
                    },
                    "steps_per_mm": {
                        "type": "number",
                        "description": "Current steps_per_mm value to derive rotation_distance from. Required for 'from_steps_per_mm' method.",
                    },
                },
                "required": ["method"],
            },
        },
        {
            "name": "generate_macro_template",
            "description": (
                "Generate a Klipper gcode_macro template for common operations. "
                "Returns a complete, ready-to-use macro section with proper "
                "save/restore state, error handling, and Klipper-standard gcode. "
                "Supported macros: PRINT_START, PRINT_END, PAUSE, RESUME, CANCEL_PRINT."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "macro_name": {
                        "type": "string",
                        "enum": ["PRINT_START", "PRINT_END", "PAUSE", "RESUME", "CANCEL_PRINT"],
                        "description": "Which macro template to generate",
                    },
                    "include_bed_mesh": {
                        "type": "boolean",
                        "description": "Whether PRINT_START should include BED_MESH_CALIBRATE (default: false). Only applies to PRINT_START.",
                    },
                    "park_x": {
                        "type": "number",
                        "description": "X position to park the toolhead during PAUSE/PRINT_END (default: 0)",
                    },
                    "park_y": {
                        "type": "number",
                        "description": "Y position to park the toolhead during PAUSE/PRINT_END (default: 0)",
                    },
                    "park_z": {
                        "type": "number",
                        "description": "Z lift amount in mm during PAUSE (default: 10)",
                    },
                    "retract_distance": {
                        "type": "number",
                        "description": "Filament retract distance in mm during PAUSE/PRINT_END (default: 5)",
                    },
                    "retract_speed": {
                        "type": "number",
                        "description": "Filament retract speed in mm/s (default: 40)",
                    },
                },
                "required": ["macro_name"],
            },
        },
        {
            "name": "validate_macro",
            "description": (
                "Validate a gcode_macro with the real Klipper Jinja "
                "engine (the same compiler that gates config saves): full "
                "template syntax checking with error line numbers, plus "
                "registry-driven required-parameter presence (e.g. SET_LED "
                "without LED= fails at runtime), plus a render "
                "simulation of the DEFAULT invocation: the body is "
                "rendered with printer state UNKNOWN, the section's "
                "params_* defaults, and its own variable_* entries as "
                "top-level template names (Klipper semantics), and the "
                "RENDERED commands are "
                "validated — catches Jinja that compiles fine but "
                "expands to an empty or unparseable value (Klipper: "
                "'unable to parse'). Also checks save/restore "
                "state pairing, temperature commands, macro structure, "
                "and potential problems. "
                "When bed dimensions are supplied (bed_x/bed_y/max_z), also "
                "checks moves for out-of-bounds targets and no-go zone hits "
                "(including path crossings between consecutive moves). "
                "Never claims to know runtime values: unknown-state "
                "dependencies are reported as info, not errors. When "
                "runtime_error carries a pasted Klipper error, its "
                "quoted command is matched against this macro's "
                "rendered lines and source provenance is attached."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "macro_text": {
                        "type": "string",
                        "description": "The full macro text including the [gcode_macro ...] header through to the end of the gcode section",
                    },
                    "runtime_error": {
                        "type": "string",
                        "description": "Optional: a Klipper runtime error quoted verbatim (an \"Error on '<command>': ...\" line); its command frame is matched against the macro's rendered lines and the body-line provenance is reported",
                    },
                    "bed_x": {
                        "type": "number",
                        "description": "Bed width in mm (max X). Required to enable move-bounds and no-go zone checks.",
                    },
                    "bed_y": {
                        "type": "number",
                        "description": "Bed depth in mm (max Y). Required to enable move-bounds and no-go zone checks.",
                    },
                    "max_z": {
                        "type": "number",
                        "description": "Maximum Z travel in mm (default 200).",
                    },
                    "probe_offset_x": {
                        "type": "number",
                        "description": "Probe X offset in mm; expands the allowed X margin by 1.5x.",
                    },
                    "probe_offset_y": {
                        "type": "number",
                        "description": "Probe Y offset in mm; expands the allowed Y margin by 1.5x.",
                    },
                    "no_go_zones": {
                        "type": "array",
                        "description": "List of rectangular no-go zones, each {x, y, width, height} in mm. Endpoints inside a zone or paths crossing one are flagged.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "x": {"type": "number"},
                                "y": {"type": "number"},
                                "width": {"type": "number"},
                                "height": {"type": "number"},
                            },
                        },
                    },
                },
                "required": ["macro_text"],
            },
        },
        {
            "name": "simulate_macro",
            "description": (
                "Simulate a gcode_macro on DECLARED invocations and "
                "return what Klipper would actually send to the "
                "command parser: the RENDERED command lines (body-line "
                "numbered), every finding, and which values stayed "
                "<unknown>. USE IT FOR RUNTIME-BEHAVIOR QUESTIONS: "
                "'will this macro fail when called like X?', 'what "
                "does it actually send to the printer?', 'what "
                "happens on a bare call with no S= before I answer "
                "the user'. Args: macro='NAME' resolves the section "
                "from the working state (staged edits win over disk) "
                "or this host's config files; macro_text='...' "
                "simulates a full [gcode_macro ...] section you wrote "
                "or are about to write (works before the edit "
                "exists). scenarios=[{name?, params?, "
                "printer_state?, variables?}] (max 8) — params are "
                "the invocation's command-line parameters (merged "
                "OVER the section's params_* defaults: a KWC "
                "convention, not a Klipper runtime feature); "
                "printer_state declares dotted Klipper status paths "
                "as real values ({'toolhead.homed_axes': 'xyz', "
                "'extruder.temperature': 205.0}) — everything you "
                "do not declare is <unknown>, never guessed; "
                "variables set a DECLARED variable_* value and must "
                "use the stripped name — Klipper publishes "
                "variable_fan_on as fan_on, so {'fan_on': 'True'} is "
                "the state, never {'variable_fan_on': ...}; a name "
                "the section does not declare is refused with a "
                "warning and NOT injected. For ONE invocation skip the scenarios "
                "wrapper: params / variables / printer_state at the "
                "TOP LEVEL of the call are that one invocation "
                "(scenarios is only for comparing independent "
                "states). runs=N models N CONSECUTIVE "
                "calls from one starting state, threading the macro's "
                "own SET_GCODE_VARIABLE writes between calls (Klipper "
                "renders a body before executing it, so a write shows "
                "up on the NEXT call) and printing a "
                "'Sequence: ... commands differ: YES/NO' verdict — use "
                "runs=2 for any 'does this toggle / does it remember' "
                "question, never two independent scenarios (they "
                "prove branches, not state). Every call also reports "
                "'Expected effect (commanded, not observed)': fan "
                "percent, LED colours, temperature TARGETS, console "
                "text — so you can check the outcome matches the "
                "intent, not merely that it renders. Motion commands "
                "additionally run through the 'Execution trace': the "
                "rendered lines execute over a simple motion model — "
                "position after every move annotated against the "
                "geometry the project DECLARES ([stepper] bounds, "
                "home/endstops), un-homed and soft-limit moves shown "
                "as REFUSED (a refused line aborts), heater/fan/LED "
                "commands showing their TARGET changing before \u2192 "
                "after (targets only \u2014 never a current "
                "temperature), and a 'Final "
                "state' line \u2014 read it before claiming a macro "
                "reaches where the user asked (front centre is not "
                "the centre). Heat lines say "
                "'Set' vs 'Set and Wait': M104/M140 return "
                "immediately, while M109/M190 BLOCK the macro until "
                "the target is reached — the wait works inside "
                "macros (it is Klipper's own cmd_M104 with wait=True; "
                "the 'M109 does not block in a macro' belief is "
                "Marlin lore), except Klipper skips the wait when "
                "S=0. Pure blocking waits (TEMPERATURE_WAIT, G4, "
                "M400) are listed too. Do NOT add a manual "
                "TEMPERATURE_WAIT after M109/M190 to 'make it wait'. "
                "Hardware names (FAN=, LED=, PIN=, SERVO=, HEATER=) "
                "are resolved "
                "against the sections THIS project declares: FAN= "
                "only takes [fan_generic] names (FAN=fan is refused at "
                "run time even when [fan] exists), and an unknown name "
                "returns Klipper's own 'not valid for' warning with a "
                "near-miss. With no scenarios "
                "the DEFAULT invocation renders (params_* defaults, "
                "printer state unknown; branches on undeclared "
                "state render BOTH ways) and NO invocation is "
                "declared: a param read without a params_* default is "
                "reported as param-dependent, never fabricated as an "
                "error — declare params (even {}) to grade one call. "
                "Renders longer than 200 lines per scenario are "
                "elided with the elided count stated (read the "
                "config for the full expansion). Limits it states on "
                "every "
                "result: it renders the TEMPLATE only — CALL macros "
                "are not recursed; the 'Execution trace' executes a "
                "simple motion model only (speeds and dwell do not "
                "run; heater/fan/LED report TARGETS while heating "
                "itself does not run; probing and other Z-movers "
                "make Z unresolved, "
                "they do not fake a position); heating and delays do "
                "not execute (waiting commands are reported as "
                "waiting under 'Expected effect', nothing pauses)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "macro": {
                        "type": "string",
                        "description": "Existing macro name (bare NAME, or [gcode_macro NAME]) — working state first, then this host's config files",
                    },
                    "macro_text": {
                        "type": "string",
                        "description": "Full [gcode_macro NAME] section text (header + gcode: body) for macros that do not exist yet",
                    },
                    "scenarios": {
                        "type": "array",
                        "maxItems": 8,
                        "description": "Invocations to simulate, each rendered independently: {name?: 'hotend-only home', params?: {'S': '215'}, printer_state?: {'toolhead.homed_axes': 'xyz'}, variables?: {'speed': '50'}}. Omit for one default-invocation render.",
                        "items": {"type": "object"},
                    },
                    "params": {
                        "type": "object",
                        "description": "SHORTHAND for a single invocation: same as scenarios=[{params: {...}}]. Use params/variables/printer_state at the top level when you have ONE state to test; use scenarios=[...] only to compare independent states. Do not pass both.",
                    },
                    "printer_state": {
                        "type": "object",
                        "description": "SHORTHAND for a single invocation: dotted Klipper status paths as declared values, e.g. {'toolhead.homed_axes': 'xyz', 'extruder.temperature': 205.0}.",
                    },
                    "variables": {
                        "type": "object",
                        "description": "SHORTHAND for a single invocation: a DECLARED variable_* by its stripped name, e.g. {'fan_on': 'True'} for variable_fan_on.",
                    },
                    "runs": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 6,
                        "description": "Consecutive calls from ONE starting state (max 6), threading this macro's own SET_GCODE_VARIABLE writes between them. Use runs=2 for toggle / remember-state / 'call it twice' questions: the result then reports each call and a 'commands differ: YES/NO' verdict, which independent scenarios cannot give you.",
                    },
                },
            },
        },
        {
            "name": "validate_config_project",
            "description": (
                "Validate the user's CURRENT Klipper project — every "
                "config file on this host with includes expanded the way "
                "Klipper loads them — against the full config schema. "
                "Reports every active finding by severity: errors (Klipper "
                "would refuse to start or a value is invalid), warnings "
                "(likely problems; acknowledged ones are already hidden), "
                "and info (legal-but-noteworthy, e.g. merged duplicate "
                "sections), each with file, section, parameter, and line "
                "number. Read-only: changes nothing on disk. Use it to "
                "check the current state after an edit, before advising a "
                "FIRMWARE_RESTART, or when the user asks 'is my config "
                "OK?'. For validating a DRAFT snippet you wrote in chat, "
                "use validate_klipper_config instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filenames": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional subset of config files to validate "
                            "(e.g. ['printer.cfg', 'macros.cfg']). Their "
                            "include closure is still expanded. Omit to "
                            "validate the whole project."
                        ),
                    },
                },
            },
        },
        {
            "name": "list_connected_devices",
            "description": (
                "List the serial devices attached to this host for [mcu] "
                "and CAN wiring: USB serial devices by their "
                "/dev/serial/by-id/ path (the value that belongs in a "
                "config's serial: parameter), UART devices (/dev/ttyAMA0 "
                "etc. for serial: /dev/ttyS... on-board MCUs), CAN "
                "interfaces with up/down state and bitrate, and — when a "
                "scan runs — each interface's Klipper CAN UUIDs from "
                "canbus_query. Use when setting or debugging a "
                "canbus_uuid, serial: or CAN interface line, or when the "
                "user asks which board is plugged in. The scan takes a "
                "few seconds; set scan_can_uuids=false to only enumerate "
                "interfaces without probing the bus."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scan_can_uuids": {
                        "type": "boolean",
                        "description": (
                            "Probe each CAN interface for Klipper CAN "
                            "UUIDs (default true). Set false to skip the "
                            "bus scan."
                        ),
                    },
                },
            },
        },
        {
            "name": "get_section_schema",
            "description": (
                "Look up the exact parameter spec of Klipper config "
                "sections from the structured schema: every parameter's "
                "type (float/int/bool/pin/enum/multi_line), default "
                "value, required flag, allowed enum values, and numeric "
                "bounds — plus whether the section takes a name (e.g. "
                "[heater_generic my_heater]) and which sections it "
                "requires. Faster and more precise than reading the "
                "Config_Reference prose when you only need to know WHICH "
                "parameters are allowed and what values they accept. "
                "Pass sections=['bed_mesh', 'input_shaper'] to fetch "
                "several in one call. For explanations and examples, use "
                "get_config_reference_section instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "description": (
                            "Section type name, with or without brackets "
                            "(e.g. 'bed_mesh' or '[extruder]')"
                        ),
                    },
                    "sections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of section types to fetch in "
                            "one call (e.g. ['extruder', 'gcode_arcs'])."
                        ),
                    },
                },
            },
        },
        {
            "name": "get_klippy_status",
            "description": (
                "Report Klipper's live state on this host: ready / "
                "startup error / shutdown, the state message, and the "
                "active print job (state and filename, via Moonraker). "
                "When Klipper is NOT ready, recent klippy.log error "
                "context is attached automatically so you can diagnose "
                "without a second call. Optionally attach a klippy.log "
                "excerpt for a section or error even while ready "
                "(include_log_excerpt=true, optionally section_name / "
                "error_text to match). Use this BEFORE recommending "
                "FIRMWARE_RESTART — restarting interrupts an active "
                "print — and whenever the user says the printer won't "
                "start, has a config error, or the app shows Klipper not "
                "ready."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_log_excerpt": {
                        "type": "boolean",
                        "description": (
                            "Also pull a klippy.log excerpt even when "
                            "Klipper is ready (default false; excerpts "
                            "attach automatically on startup errors)."
                        ),
                    },
                    "section_name": {
                        "type": "string",
                        "description": (
                            "Optional Klipper section (e.g. 'probe') to "
                            "focus the log excerpt on."
                        ),
                    },
                    "error_text": {
                        "type": "string",
                        "description": (
                            "Optional error text to match in klippy.log "
                            "(e.g. the message from state_message)."
                        ),
                    },
                },
            },
        },
    ]
