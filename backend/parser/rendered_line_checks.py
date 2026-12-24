"""Per-command rendered-line checks for the W2 render simulator.

Split out of ``parser/macro_render.py`` (LF-B6): ``_check_rendered_line`` and the
param/mux/enum/either-of/bounds check helpers it drives. The render engine, the
UNKNOWN sentinel helpers, and ``RenderFinding`` stay in ``macro_render`` and are
reached through the module object so patches on their owner stay live.
"""
from __future__ import annotations

import ast
import json
import re
import shlex

from parser import macro_render


def _check_rendered_line(text: str, registry: dict, variant: int,
                         source_line: int | None = None,
                         sections: "frozenset[str] | None" = None
                         ) -> list[macro_render.RenderFinding]:
    from services.gcode_registry import NON_COMMAND_TOKENS, _CMD_TOKEN_RE

    # Klipper executes every line comment-stripped (gcode.py:204-208:
    # strip, then cut at the FIRST ';' — whitespace or not, quotes or
    # not). Review L2: skipping this false-flagged Klipper's own shipped
    # 'M140 S{...}; keep temperature' as unparseable.
    text = text.strip()
    cpos = text.find(';')
    if cpos >= 0:
        text = text[:cpos]

    parts = text.split()
    if not parts:
        return []
    token = parts[0].upper()

    # SET_GCODE_VARIABLE is shape-checked like any command: Klipper
    # dispatches it as a MUX command on MACRO (gcode_macro.py:148 →
    # gcode.py _cmd_mux → gcmd.get(key) with no default), so a line
    # spelling ACTION=/MACRO-less dies with "Error on '...': missing
    # MACRO" before the body runs. The registry entry already carries
    # MACRO/VARIABLE/VALUE required + mux_key, so the generic checks
    # below handle presence; this block adds Klipper's literal rule for
    # VALUE (gcode_macro.py:180-185: ast.literal_eval + json.dumps).
    # (It used to return [] wholesale — "every param is str; tracked by
    # the caller" — which let `SET_GCODE_VARIABLE ACTION=TOGGLE_FAN ...`
    # pass both the sim and the write gate on every branch.)

    if macro_render._G1_RE.match(text):
        # Traditional motion commands have no registry entry; the
        # extrusion advisory runs POST-render so templated values cannot
        # hide it (plan 2.2).
        if macro_render._G1_E_RE.search(text) and not macro_render._G1_F_RE.search(text):
            return [macro_render.RenderFinding(
                "warning", "macro_rendered_g1_no_feedrate",
                f"Extrusion move without feedrate: '{text[:80]}'. Add an F "
                "parameter to control extrusion speed.", variant=variant)]
        return []

    if not _CMD_TOKEN_RE.match(token) or token in NON_COMMAND_TOKENS:
        return []
    entry = registry.get("commands", {}).get(token)
    if entry is None:
        # Unknown token or user macro: the registry pass
        # (unknown_gcode_command) owns that verdict — post-render does
        # not duplicate it.
        return []

    # PR #43 review F1: the UNKNOWN sentinel must never be tokenized as a
    # value. Klipper never sees '<unknown>'/'nan' — they are simulation
    # markers — but args_r cuts 'S<unknown>' into S='<' (bogus unparseable
    # ERROR that survived the human filter and the AI delta gate: a false
    # block on a config Klipper executes) and absorbs 'Snan' into one
    # letter run (the S check silently VANISHED). Traditional letter
    # commands have no string grammar: a marker anywhere on the line means
    # a value is unknown state — one info, shape not decisive.
    # THIRD PASS (own review, R-4): the scan must match the MARKER, not
    # marker-shaped words. Forms: '<unknown>' exactly as the sentinel
    # stringifies it (lowercase) and a value ABSORBED into its letter
    # run by args_r ('Snan', 'X-inf' — the marker text reached this way
    # is always lowercase, always letter-prefixed, because it is
    # str(UNKNOWN) / str(NaN) glued to the parameter letter). Uppercase
    # 'M117 NAN' / 'M118 INF' / 'M117 UNKNOWN < 50' are free message
    # text — claiming unknown state there was an untrue info.
    if macro_render._is_traditional_gcode(token):
        if ("<unknown>" in text
                or macro_render._ABSORBED_MARKER_RE.search(text)):
            return [macro_render.RenderFinding(
                "info", "macro_unknown_value",
                f"A parameter of {token} renders as unknown printer state "
                "(<unknown>/NaN) — the command SHAPE was simulated with "
                "the value unmeasured.", variant=variant,
                source_line=source_line)]

    findings: list[macro_render.RenderFinding] = []
    # Klipper tokenizes parameters in TWO flavors (review L7):
    # traditional letter+digits commands parse letter+value chunks with
    # NO quote handling (gcode.py args_r split), while every other
    # command goes through _get_extended_params (gcode.py:266-276):
    # shlex posix, whitespace_split, commenters '#;', 'NAME=value' split
    # at the first '=', keys uppercased, unbalanced quotes -> 'Malformed
    # command' refusal at run time. Last occurrence wins, like the
    # params dict.
    present: dict[str, str] = {}
    malformed = False
    if macro_render._is_traditional_gcode(token):
        # Letter params only (gcode.py:201/210-218 args_r split): the
        # tokenizer never consumes '=', so 'S=220' is value '=220' and
        # the handler's float() raises "unable to parse =220" — proven
        # LIVE on the .164 printer: `M104 S=0` -> Error on 'M104 S=0':
        # unable to parse =0, while `M104 S0` -> ok. The '=' must stay
        # IN the value here so the type checks below fail it exactly
        # like Klipper does. (The extended branch is the only place
        # 'KEY=value' grammar exists.)
        # Klipper parses the WHOLE line with args_r (gcode.py:198-215:
        # split on '([A-Z_]+|[A-Z*])', pair letter-run -> following
        # chunk, .strip() only whitespace). Whitespace between letter
        # and value is legal: 'M106 S 100' runs with S='100'. A naive
        # per-whitespace-token split recorded S='' there and flagged a
        # save-gate error on a config Klipper executes (PR #43 review
        # A-01). '=' stays inside the value exactly like the old shape
        # ('M104 S=0' -> value '=0' -> float() fails, live on .164).
        uparts = macro_render._KLIPPER_ARGS_R.split(text.upper())
        for i in range(1, len(uparts) - 1, 2):
            present[uparts[i]] = uparts[i + 1].strip()
    else:
        lexer = shlex.shlex(text[len(token):], posix=True)
        lexer.whitespace_split = True
        lexer.commenters = "#;"
        try:
            for earg in lexer:
                key, sep, value = earg.partition("=")
                if not sep:
                    # klippy's earg.split('=', 1) unpack raises ValueError
                    # -> 'Malformed command': a bare arg is a refusal.
                    malformed = True
                    break
                present[key.upper()] = value
        except ValueError:
            malformed = True
    if malformed:
        return [macro_render.RenderFinding(
            "error", "macro_param_unparseable",
            f"Malformed command '{text[:80]}' — Klipper refuses to parse "
            "it at run time (unbalanced quotes or a bare argument).",
            variant=variant, source_line=source_line)]
    seen_unknown = False
    for pname, pdef in sorted((entry.get("params") or {}).items()):
        pdef = pdef or {}
        value = present.get(pname.upper())
        if value is None:
            if pdef.get("required"):
                findings.append(macro_render.RenderFinding(
                    "error", "macro_param_renders_empty",
                    f"Rendered command '{text[:80]}' is missing required "
                    f"parameter {pname} — Klipper refuses the line at run "
                    "time.", variant=variant))
            continue
        if macro_render._looks_unknown(value):
            if not seen_unknown:
                findings.append(macro_render.RenderFinding(
                    "info", "macro_unknown_value",
                    f"A parameter of {token} renders as unknown printer "
                    f"state ({value}) — the command SHAPE was simulated, "
                    "the value was not.", variant=variant))
                seen_unknown = True
            continue
        if value == "":
            # An empty value only breaks Klipper where it must PARSE
            # (float/int — the field repro 'RED='), or where it names a
            # mux target (an empty mux name can never resolve: lookup of
            # '' fails). A plain string param accepts '' — Klipper's own
            # sample configs spell the unsync as `MOTION_QUEUE=`
            # (kinematics/extruder.py cmd_SYNC_EXTRUDER_MOTION: gcmd.get
            # returns '' and sync_to_extruder(None) is the documented
            # detach), so 'required and empty' alone is NOT an error.
            _numeric = pdef.get("type") in ("float", "int")
            _is_mux = (pname.upper()
                       == str(entry.get("mux_key") or "").upper())
            if _numeric or (_is_mux and pdef.get("required")):
                findings.append(macro_render.RenderFinding(
                    "error", "macro_param_renders_empty",
                    f"Parameter {pname} renders EMPTY ('{pname}=') — "
                    f"{token} parses it as "
                    f"{pdef.get('type') or 'a required value'} and fails on "
                    "an empty string.", variant=variant))
            continue
        ptype = pdef.get("type")
        number: float | None = None
        try:
            if ptype == "float":
                number = float(value)
            elif ptype == "int":
                number = int(value)
        except ValueError:
            _hint = ""
            if value.startswith("="):
                _hint = (f" — letter-style commands like {token} take "
                         f"no '=' after the parameter letter: write "
                         f"{pname}{value[1:]} not {pname}={value[1:]} "
                         "(Klipper's own error: 'unable to parse "
                         f"{value}').")
            elif "=" in value:
                _hint = (f" — letter-style commands like {token} have no "
                         f"'KEY=value' grammar at all: Klipper read "
                         f"{pname} as '{value}' (the '=' is part of the "
                         "value). Spell it as a plain letter parameter "
                         "(e.g. G4 uses P<milliseconds>).")
            findings.append(macro_render.RenderFinding(
                "error", "macro_param_unparseable",
                f"Parameter {pname}={value!r} does not parse as "
                f"{ptype} that {token} expects.{_hint}", variant=variant))
        if number is not None:
            findings.extend(_bound_findings(token, pname, value, number, pdef,
                                            variant, source_line))

    if token == "SET_GCODE_VARIABLE":
        # Klipper stores VALUE through ast.literal_eval + json.dumps
        # (gcode_macro.py:180-185), so an unquoted string (`VALUE=on`)
        # or a bare `VALUE=` is refused at run time. Registry type str
        # alone cannot express that; check it here. Rendered <unknown>
        # was already downgraded to info above.
        stored = present.get("VALUE")
        if stored is not None and not macro_render._looks_unknown(stored):
            try:
                json.dumps(ast.literal_eval(stored), separators=(",", ":"))
            except (SyntaxError, ValueError, TypeError):
                findings.append(macro_render.RenderFinding(
                    "error", "macro_param_unparseable",
                    f"SET_GCODE_VARIABLE VALUE={stored!r} is not a Python "
                    "literal — Klipper parses VALUE with literal_eval and "
                    "fails the call at run time (quote strings with nested "
                    "quotes: VALUE=\"'on'\" — plain VALUE='on' has the "
                    "quotes stripped by the command tokenizer and fails "
                    "again).", variant=variant))
    findings.extend(_either_of_findings(token, present, variant, source_line))
    findings.extend(_enum_findings(token, present, variant, source_line))
    findings.extend(_mux_target_findings(token, entry, present, sections,
                                         variant, source_line))
    return findings


# ── mux targets: does the named hardware object exist? ────────────────────
#
# A mux command resolves its key against the printer objects Klipper
# REGISTERED from config (gcode.py:317-335 _cmd_mux): an unknown value is
# a run-time gcmd.error — `The value 'fan' is not valid for FAN. Did you
# mean 'Aux_Fan'?` — while the config itself loads and boots fine. That
# makes an unknown target a WARNING here (repo taxonomy: error = Klipper
# refuses to start or a config value is invalid), and it is sim-origin, so
# it never reaches the human save gate.
#
# The resolution is per FAMILY, not per key: SET_FAN_SPEED's FAN only
# enumerates [fan_generic NAME] — [fan] is the part-cooling fan driven by
# M106/M107 and is NOT addressable that way, which is exactly the trap the
# SIMTOOL-02 r9 leg b walk-through fell into.
#
# v1 covers the families whose mux VALUE is the section's own name — each
# entry below is the set of section types whose code calls
# register_mux_command, read out of reference/klipper/klippy:
#   FAN         fan_generic.py only (that is the whole point: [fan] is
#               NOT addressable)
#   PIN         output_pin.py, pwm_cycle_time.py, pwm_tool.py
#   LED         LEDHelper users: neopixel, dotstar, pca9533, pca9632,
#               [led] (led.py load_config_prefix)
#   HEATER      heaters.py setup_heater() — [extruder]/[extruderN],
#               [heater_bed], [heater_generic X]
#   SERVO       servo.py
#   BUTTON      gcode_button.py
#   ID          delayed_gcode.py
#   LOAD_CELL   load_cell.py
#   DIGIPOT     mcp4018.py
#   SENSOR      filament_switch_sensor.py (both switch and motion)
#   PROBE       temperature_probe.py
#   TEMPERATURE_FAN temperature_fan.py
# Deferred to v2, because the value is NOT the section suffix:
#   EXTRUDER    kinematics/extruder.py registers with key None when there
#               is a single extruder (key optional) and ACTIVATE_EXTRUDER
#               enumerates extruder1+ only — a naive suffix rule invents
#               "extruder1 already exists" warnings.
#   SENSOR (TEMPERATURE_WAIT) values are FULL section names (heaters.py
#               register_sensor: config.get_name()), so the target text is
#               'temperature_sensor chamber' — space and all.
#   STEPPER     MANUAL_STEPPER -> [manual_stepper X], FORCE_MOVE ->
#               stepper_x/z1, DUMP_TMC -> the tmc section: three spaces.
#   CHIP        adxl345 / angle / ldc1612 / probe_eddy_current, all
#               registered `"CHIP", config.get_name().split()[-1]` — the
#               trailing name is the value ([adxl345] -> 'adxl345',
#               [angle my_chip] -> 'my_chip').
_CHIP_FAMILIES = ("adxl345", "angle", "ldc1612", "probe_eddy_current")

_MUX_TARGET_FAMILIES: dict[str, tuple[str, ...]] = {
    "SET_FAN_SPEED": ("fan_generic",),
    "SET_LED": ("neopixel", "dotstar", "pca9533", "pca9632", "led"),
    "SET_LED_TEMPLATE": ("neopixel", "dotstar", "pca9533", "pca9632", "led"),
    "SET_PIN": ("output_pin", "pwm_cycle_time", "pwm_tool"),
    "SET_SERVO": ("servo",),
    "SET_HEATER_TEMPERATURE": ("extruder", "heater_bed", "heater_generic"),
    "SET_TEMPERATURE_FAN_TARGET": ("temperature_fan",),
    "TEMPERATURE_PROBE_CALIBRATE": ("temperature_probe",),
    "TEMPERATURE_PROBE_ENABLE": ("temperature_probe",),
    "QUERY_BUTTON": ("button",),
    "UPDATE_DELAYED_GCODE": ("delayed_gcode",),
    "LOAD_CELL_CALIBRATE": ("load_cell",),
    "LOAD_CELL_DIAGNOSTIC": ("load_cell",),
    "LOAD_CELL_READ": ("load_cell",),
    "LOAD_CELL_TARE": ("load_cell",),
    "SET_FILAMENT_SENSOR": ("filament_switch_sensor",
                            "filament_motion_sensor"),
    "QUERY_FILAMENT_SENSOR": ("filament_switch_sensor",
                              "filament_motion_sensor"),
    "SET_DIGIPOT": ("mcp4018",),
    # v2 (P4): the CHIP space.
    "ACCELEROMETER_MEASURE": _CHIP_FAMILIES,
    "ACCELEROMETER_QUERY": _CHIP_FAMILIES,
    "ACCELEROMETER_DEBUG_READ": _CHIP_FAMILIES,
    "ACCELEROMETER_DEBUG_WRITE": _CHIP_FAMILIES,
    "ANGLE_CALIBRATE": _CHIP_FAMILIES,
    "ANGLE_CHIP_CALIBRATE": _CHIP_FAMILIES,
    "ANGLE_DEBUG_READ": _CHIP_FAMILIES,
    "ANGLE_DEBUG_WRITE": _CHIP_FAMILIES,
    "LDC_CALIBRATE_DRIVE_CURRENT": _CHIP_FAMILIES,
    "PROBE_EDDY_CURRENT_CALIBRATE": _CHIP_FAMILIES,
    # MANUAL_STEPPER resolves against [manual_stepper NAME]; the OTHER
    # stepper-keyed commands resolve against rail names (see below).
    "MANUAL_STEPPER": ("manual_stepper",),
}

# Mux families whose VALUE is the full section header, not its last token:
# heaters.py register_sensor uses config.get_name(), so the legal
# TEMPERATURE_WAIT SENSOR value is 'temperature_sensor chamber', space and
# all. Every module that calls pheaters.register_sensor is listed, or a
# legitimate target would be reported missing.
_MUX_FULL_NAME_FAMILIES: dict[str, tuple[str, ...]] = {
    "TEMPERATURE_WAIT": ("extruder", "heater_bed", "heater_generic",
                         "temperature_fan", "temperature_probe",
                         "temperature_sensor", "z_thermal_adjust"),
}

# Commands whose mux value is a STEPPER RAIL name: force_move and
# stepper_enable register per `mcu_stepper.get_name()` ('stepper_x',
# extruder rails 'extruder'/'extruder1'), tmc registers
# `config.get_name().split()[-1]` ('stepper_x' from [tmc2209 stepper_x]).
# The legal set is the rails the project declares, so it is derived from
# section headers rather than from a family list.
_MUX_STEPPER_RAIL_COMMANDS = frozenset({
    "DUMP_TMC", "INIT_TMC", "SET_TMC_CURRENT", "SET_TMC_FIELD",
    "FORCE_MOVE", "STEPPER_BUZZ", "SET_STEPPER_ENABLE",
})

# Section types that register themselves under a bare name (the value is
# the section name) and, for extruders, also under a numbered name.
_MUX_NUMBERED_FAMILIES = ("extruder",)


def _mux_target_names(sections: "frozenset[str] | None",
                      families: tuple[str, ...]) -> set[str]:
    """Every legal mux value for `families` given the project's section
    headers (lowercased, e.g. 'fan_generic aux_fan').

    Klipper registers a heater under the LAST token of its section name
    (heaters.py setup_heater: config.get_name().split()[-1]), so
    [heater_generic chamber] -> 'chamber' and bare [heater_bed] ->
    'heater_bed'. Numbered extruders ([extruder1]) register as
    'extruder1'.
    """
    names: set[str] = set()
    numbered = any(f in _MUX_NUMBERED_FAMILIES for f in families)
    for raw in sections or ():
        head, _, rest = str(raw).strip().lower().partition(" ")
        if head in families:
            names.add(rest.split()[-1] if rest else head)
        elif numbered and re.fullmatch(r"extruder\d*", head):
            names.add(head)
    return names


def _full_section_names(sections: "frozenset[str] | None",
                        families: tuple[str, ...]) -> set[str]:
    """Every legal value for a mux command whose target is a FULL section
    header (heaters.py register_sensor: config.get_name())."""
    names: set[str] = set()
    for raw in sections or ():
        header = str(raw).strip().lower()
        if header.partition(" ")[0] in families:
            names.add(header)
    return names


def _stepper_rail_names(sections: "frozenset[str] | None") -> set[str]:
    """Every stepper RAIL name the project declares.

    Klipper registers the stepper-keyed mux commands per rail: `stepper_x`
    and friends come from their own section header, extruders from
    [extruder]/[extruder1], and a manual stepper's rail from the token after
    `[manual_stepper NAME]`.
    """
    names: set[str] = set()
    for raw in sections or ():
        header = str(raw).strip().lower()
        head, _, rest = header.partition(" ")
        if re.fullmatch(r"stepper_[a-z0-9_]+", head):
            names.add(head)
        elif head == "extruder" or re.fullmatch(r"extruder\d+", head):
            names.add(head)
        elif head == "manual_stepper" and rest.strip():
            names.add(rest.split()[-1])
    return names


# ── enum params: legal values Klipper refuses anything else for ───────────
#
# Only params whose membership test RAISES gcmd.error belong here: those
# are run-time refusals of the rendered line, the same class as an
# unparseable float. A validate-and-respond_info check (BLTouch COMMAND,
# M204) is NOT one — Klipper prints a hint and carries on, so flagging it
# would invent a failure.
#
#   RESPOND TYPE         respond.py: respond_types + respond_types_no_space
#                        else raise "RESPOND TYPE 'x' is invalid. Must be
#                        one of 'echo', 'command', or 'error'"
#   SET_DUAL_CARRIAGE MODE  kinematics/idex_modes.py VALID_MODES else
#                        raise "Invalid mode=%s specified"
#
# Bounds (minval/maxval) are deliberately NOT validated here: 63 of them
# exist in klippy and most are config-dependent (`SET_PIN VALUE` maxval is
# the pin's own scale, `SET_LED INDEX` maxval is the chain length), so a
# static verdict would be a guess. Literal-only bounds are a separate,
# smaller follow-up.
_PARAM_ENUMS: dict[str, dict[str, frozenset[str]]] = {
    "RESPOND": {"TYPE": frozenset({"echo", "command", "error",
                                   "echo_no_space"})},
    "SET_DUAL_CARRIAGE": {"MODE": frozenset({"inactive", "primary",
                                             "copy", "mirror"})},
}

# ── either-of rules: the call is refused unless a SET of params is supplied ─
#
# Only shapes where Klipper RAISES belong here (same test as _PARAM_ENUMS):
#   SET_FAN_SPEED     fan_generic.py: `(speed is None) == (template is None)`
#                     raises, so BOTH missing and BOTH present are refused —
#                     exactly one ("xor").
#   TEMPERATURE_WAIT  heaters.py: raises only when MINIMUM and MAXIMUM are
#                     both absent — at least one ("or").
_PARAM_EITHER_OF: dict[str, tuple[tuple[str, ...], str]] = {
    "SET_FAN_SPEED": (("SPEED", "TEMPLATE"), "xor"),
    "TEMPERATURE_WAIT": (("MINIMUM", "MAXIMUM"), "or"),
}


def _either_of_findings(token: str, present: dict[str, str], variant: int,
                        source_line: int | None) -> list[macro_render.RenderFinding]:
    """Reject a call whose supplied-parameter SET Klipper refuses."""
    rule = _PARAM_EITHER_OF.get(token)
    if not rule:
        return []
    names, mode = rule
    values = {name: present.get(name) for name in names}
    if any(v is not None and macro_render._looks_unknown(v) for v in values.values()):
        # A rendered-unknown value may or may not be supplied: undecidable.
        return []
    supplied = [name for name, v in values.items()
                if v is not None and str(v).strip() != ""]
    listed = " or ".join(names)
    if mode == "xor":
        if len(supplied) == 1:
            return []
        if supplied:
            wording = (f"accepts only ONE of {listed} — both "
                       f"{' and '.join(supplied)} were given")
        else:
            wording = f"needs exactly one of {listed} — neither was given"
    else:                                    # "or": at least one
        if supplied:
            return []
        wording = f"needs at least one of {listed} — neither was given"
    return [macro_render.RenderFinding(
        "error", "macro_param_missing_choice",
        f"{token} {wording}. Klipper refuses the call at run time.",
        variant=variant, source_line=source_line)]


_RANGE_WORDING = {
    "minval": "must have minimum of",
    "maxval": "must have maximum of",
    "above": "must be above",
    "below": "must be below",
}


def _bound_findings(token: str, pname: str, raw: str, number: float,
                    pdef: dict, variant: int,
                    source_line: int | None) -> list[macro_render.RenderFinding]:
    """Reject a literal value outside the range Klipper's own get() enforces.

    gcode.py `GCodeCommand.get()` raises when `value < minval` or
    `value > maxval` (inclusive limits), and when `value <= above` or
    `value >= below` (exclusive). Only LITERAL limits reach the artifact — a
    config-derived limit (`maxval=self.scale`, `above=min_temp`) is never
    recorded — so anything reported here is decidable from the template.
    Klipper raises at the first failing check, in this order.
    """
    for key in ("minval", "maxval", "above", "below"):
        limit = pdef.get(key)
        if not isinstance(limit, (int, float)) or isinstance(limit, bool):
            continue
        violated = {
            "minval": number < limit,
            "maxval": number > limit,
            "above": number <= limit,
            "below": number >= limit,
        }[key]
        if not violated:
            continue
        return [macro_render.RenderFinding(
            "error", "macro_param_out_of_bounds",
            f"{token} {pname}={raw} is outside the range Klipper accepts — "
            f"the call errors at run time ({pname} {_RANGE_WORDING[key]} "
            f"{limit}).", variant=variant, source_line=source_line)]
    return []


def _enum_findings(token: str, present: dict[str, str], variant: int,
                   source_line: int | None) -> list[macro_render.RenderFinding]:
    """Reject a param value Klipper's own membership test refuses."""
    spec = _PARAM_ENUMS.get(token)
    if not spec:
        return []
    out: list[macro_render.RenderFinding] = []
    for pname, allowed in spec.items():
        value = present.get(pname)
        if value is None or not value.strip() or macro_render._looks_unknown(value):
            continue          # absent = required-check's job; unknown = undecidable
        if value.strip().lower() in allowed:
            continue
        listed = ", ".join("'%s'" % v for v in sorted(allowed))
        out.append(macro_render.RenderFinding(
            "error", "macro_param_enum_invalid",
            f"{token} {pname}='{value}' is not a legal value — Klipper "
            f"refuses the call at run time. Allowed: {listed}.",
            variant=variant, source_line=source_line))
    return out


def _mux_target_findings(token: str, entry: dict, present: dict[str, str],
                         sections: "frozenset[str] | None", variant: int,
                         source_line: int | None) -> list[macro_render.RenderFinding]:
    """Warn when a mux command names hardware the project does not define.

    `sections is None` means the loaded files cannot decide absence (an
    include we cannot read, no project at all): silence, never a guess —
    the same decidable-absence law the variable checks follow.
    """
    key = str(entry.get("mux_key") or "").upper()
    if not key or sections is None:
        return []
    value = present.get(key)
    if not value or macro_render._looks_unknown(value):
        return []          # empty is an ERROR above; unknown is undeclared
    families = _MUX_TARGET_FAMILIES.get(token)
    full = _MUX_FULL_NAME_FAMILIES.get(token)
    if full is not None:
        legal = _full_section_names(sections, full)
        label = "/".join(f"[{f}]" for f in full)
    elif token in _MUX_STEPPER_RAIL_COMMANDS:
        legal = _stepper_rail_names(sections)
        label = "stepper rail"
    elif families:
        legal = _mux_target_names(sections, families)
        label = "/".join(f"[{f}]" for f in families)
    else:
        return []
    if value.strip().lower() in legal:
        return []
    guess = ""
    matches = sorted(n for n in legal if value.strip().lower() in n)
    if matches:
        guess = " Did you mean '%s'?" % matches[0]
    elif legal:
        shown = sorted(legal)[:8]
        more = "" if len(legal) <= 8 else ", …"
        guess = " Options: %s%s." % (
            ", ".join("'%s'" % n for n in shown), more)
    else:
        guess = f" No {label} section exists in the loaded project."
    return [macro_render.RenderFinding(
        "warning", "macro_mux_target_unknown",
        f"The value '{value}' is not valid for {key}.{guess} Klipper "
        f"resolves {key} against the {label} objects the config "
        "registers, so this call errors at run time (the config itself "
        "still boots).",
        variant=variant, source_line=source_line)]
