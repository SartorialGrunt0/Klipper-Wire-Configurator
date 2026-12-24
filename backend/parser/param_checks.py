"""Parameter/requirement validation helpers moved out of
parser.validator (LF-B3): value/enum/range/relational checks, schema
requirements (printer/bed-mesh/lettered steppers/screws) and dependency
lookups.
"""

from __future__ import annotations

import re
from parser.validator import ValidationError, ValidationResult
from parser.config_schema import (
    ParamType,
    SECTION_DEFS,
    get_section_def,
)
from parser.config_parser import ConfigFile, ConfigSection

PIN_RE = re.compile(
    r"^[!^~]*(?:[A-Za-z0-9_][A-Za-z0-9_-]*:\s*)?(?:<[^>]+>|[A-Za-z0-9_]+(?:[./][A-Za-z0-9_]+)*)$",
    re.IGNORECASE,
)


LETTERED_STEPPER_RE = re.compile(r"^stepper_([a-w])$", re.IGNORECASE)


SCREW_PARAM_RE = re.compile(r"^screw\d+$", re.IGNORECASE)


REQUIREMENT_COMPONENT_GROUPS: dict[str, set[str]] = {
    "probe": {"probe"},
    "adxl345": {"accelerometer"},
}


def _validate_param_value(param, param_def, section, result):
    """Validate a parameter value against its definition."""
    value = param.value.strip()
    if not value:
        # Empty values are invalid for enum params — they must be one of the allowed options
        if param_def.param_type == ParamType.ENUM and param_def.enum_values:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"Empty value for '{param.key}'. "
                        f"Expected one of: {', '.join(param_def.enum_values)}",
                line_number=param.line_number,
            ))
        elif param_def.param_type in (ParamType.INT, ParamType.FLOAT, ParamType.BOOL, ParamType.PIN):
            # A present-but-empty typed param is a Klipper startup hard-fail:
            # the option IS present so the code's default is never used —
            # getint('')/getfloat('')/getboolean('') raise, and lookup_pin('')
            # fails in parse_pin with a traceback rather than a config error.
            # STRING and MULTI_LINE params may legitimately be empty.
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"Empty value for '{param.key}'. This parameter requires a value.",
                line_number=param.line_number,
            ))
        return

    if param_def.param_type == ParamType.INT:
        # Ground truth: getint -> RawConfigParser.getint = int(value).
        # '16'/'-1'/'007' parse; '16.0', 'true', 'hello', formulas all
        # raise (verified empirically 2026-08-25).
        try:
            int(value)
        except ValueError:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"Expected integer for '{param.key}', got '{value}'.",
                line_number=param.line_number,
            ))

    elif param_def.param_type == ParamType.FLOAT:
        try:
            float(value)
        except ValueError:
            # Not a plain number. Klipper also tolerates pin references
            # (position_endstop: ^PA0 when the endstop object supplies the
            # position) and formula-shaped values (homing_speed/2) — the old
            # alpha-skip existed to keep those passing. What we DO reject is a
            # lone bare identifier ('hello', 'xyz', 'true'): a pure word that
            # is neither a number, a pin, nor an expression, which can never be
            # a valid Klipper numeric value. This is the F22(a) spec ("allow
            # homing_speed/2 but reject hello").
            # Ground truth (2026-08-25): Klipper has NO formula/symbol support
            # in config parsing, so 'homing_speed/2' would in fact hard-fail —
            # the formula tolerance is kept per the spec to avoid false
            # positives on community configs. See plan F22(a).
            if re.fullmatch(r"[A-Za-z_]+", value.strip()):
                result.errors.append(ValidationError(
                    severity="error",
                    section=section.full_header,
                    param=param.key,
                    message=f"Expected number for '{param.key}', got '{value}'.",
                    line_number=param.line_number,
                ))

    elif param_def.param_type == ParamType.BOOL:
        # Ground truth: Klipper getboolean -> RawConfigParser.getboolean
        # (klippy/configfile.py:73) = Python configparser. Accepts exactly
        # BOOLEAN_STATES = true/false/yes/no/on/off/1/0 (case-insensitive,
        # whitespace-stripped); anything else raises ValueError -> startup
        # hard-fail. 'on'/'off' are valid — do not flag them.
        if value.lower() not in ("true", "false", "yes", "no", "1", "0", "on", "off"):
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"Expected boolean (true/false/yes/no/on/off/1/0) for '{param.key}', got '{value}'.",
                line_number=param.line_number,
            ))

    elif param_def.param_type == ParamType.ENUM:
        if param_def.enum_values and value not in param_def.enum_values:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"Invalid value '{value}' for '{param.key}'. "
                        f"Expected one of: {', '.join(param_def.enum_values)}",
                line_number=param.line_number,
            ))

    elif param_def.param_type == ParamType.PIN:
        if value and not PIN_RE.match(value) and "," not in value:
            result.errors.append(ValidationError(
                severity="warning",
                section=section.full_header,
                param=param.key,
                message=f"Pin format '{value}' may be invalid for '{param.key}'.",
                line_number=param.line_number,
            ))
        # F22: a bare (unprefixed) pin name with no digits is not a pin shape
        # — real pins are PB0/PE11/gpio20/AA1, chip-prefixed virtual pins
        # (tmc2209_stepper_x:virtual_endstop — pin-part letters allowed),
        # <placeholders>, or device paths. 'step_pin: abcd' passes PIN_RE but
        # Klipper would look for a pin literally named 'abcd' and fail at
        # connect/identify. Warning (not error): KWC's ceiling is config-load
        # validation, and exotic board pin names may be legal.
        for raw_pin in value.split(","):
            clean_pin = raw_pin.strip().lstrip("!^~").strip()
            if not clean_pin or clean_pin.startswith("<") or ":" in clean_pin or clean_pin.startswith("/"):
                continue
            if not any(c.isdigit() for c in clean_pin) and clean_pin.isidentifier():
                result.errors.append(ValidationError(
                    severity="warning",
                    section=section.full_header,
                    param=param.key,
                    message=f"Pin '{clean_pin}' does not look like a valid pin (no chip prefix, no number). Klipper only validates pin names at connect time.",
                    line_number=param.line_number,
                ))
                break

    # Range enforcement (F17): only params that actually carry bounds are
    # checked. Inclusive min_val/max_val (Klipper minval=/maxval=) and strict
    # strict_above/strict_below (Klipper above=/below=: v<=X / v>=X errors).
    # A value that float() can't parse is not range-checked (it is already a
    # FLOAT/INT type error from the branch above; F22 removed formula
    # tolerance since Klipper has no formula support).
    if param_def.param_type in (ParamType.INT, ParamType.FLOAT):
        has_bounds = (param_def.min_val is not None or param_def.max_val is not None
                      or param_def.strict_above is not None or param_def.strict_below is not None)
        if has_bounds:
            try:
                numeric = float(value)
            except ValueError:
                numeric = None
            if numeric is not None:
                if param_def.min_val is not None and numeric < param_def.min_val:
                    result.errors.append(ValidationError(
                        severity="error",
                        section=section.full_header,
                        param=param.key,
                        message=f"Value {value} for '{param.key}' is below the minimum of {_format_bound(param_def.min_val)}.",
                        line_number=param.line_number,
                    ))
                elif param_def.max_val is not None and numeric > param_def.max_val:
                    result.errors.append(ValidationError(
                        severity="error",
                        section=section.full_header,
                        param=param.key,
                        message=f"Value {value} for '{param.key}' is above the maximum of {_format_bound(param_def.max_val)}.",
                        line_number=param.line_number,
                    ))
                elif param_def.strict_above is not None and numeric <= param_def.strict_above:
                    result.errors.append(ValidationError(
                        severity="error",
                        section=section.full_header,
                        param=param.key,
                        message=f"Value {value} for '{param.key}' must be above {_format_bound(param_def.strict_above)}.",
                        line_number=param.line_number,
                    ))
                elif param_def.strict_below is not None and numeric >= param_def.strict_below:
                    result.errors.append(ValidationError(
                        severity="error",
                        section=section.full_header,
                        param=param.key,
                        message=f"Value {value} for '{param.key}' must be below {_format_bound(param_def.strict_below)}.",
                        line_number=param.line_number,
                    ))


def _format_bound(value: float) -> str:
    # Render integer-valued bounds without a trailing .0 (min_val=1 -> "1").
    return str(int(value)) if float(value).is_integer() else str(value)


def _check_relational_param(param, param_def, section: ConfigSection, result: ValidationResult) -> None:
    """Validate a same-section relational constraint (param A vs param B).

    Ground truth (klippy/configfile.py _get_wrapper, verified 2026-08-25):
        above=X  -> error when v <= X   (strictly above)
        below=X  -> error when v >= X   (strictly below)
    The `rel_between=(low, high)` form (stepper position_endstop within
    [position_min, position_max]) is INCLUSIVE: error when v < low or v > high.
    `rel_min`/`rel_max` (verified 2026-08-30) are the single-sided inclusive
    forms — Klipper's minval=<other param>/maxval=<other param> (e.g.
    resonance_tester max_freq minval=self.min_freq, heaters.py
    min_extrude_temp maxval=self.max_temp, extruder.py filament_diameter
    minval=self.nozzle_diameter).

    When the referenced param is ABSENT, Klipper still compares against the
    reference's *default* (self.min_temp is set before it is referenced), so
    resolve through the referenced ParamDef's schema default first.
    Skip when the param or its reference is absent/unparseable (a formula or
    pin reference, e.g. position_endstop: ^PA0) — matching the range branch.
    """
    if (param_def.rel_above is None and param_def.rel_below is None
            and param_def.rel_between is None
            and param_def.rel_min is None and param_def.rel_max is None):
        return

    def _num(value: str):
        try:
            return float(value)
        except ValueError:
            return None

    def _resolve(name: str):
        """(display, numeric) for a ref param: config value first, then the
        referenced ParamDef's schema default (Klipper compares against the
        resolved value, not the presence of the option)."""
        val = section.get_value(name)
        if val == "":
            sd = SECTION_DEFS.get(section.section_type)
            ref_def = next((p for p in sd.params if p.name == name), None) if sd else None
            val = ref_def.default if ref_def is not None and ref_def.default else ""
        if val == "":
            return "", None
        return val, _num(val)

    my_num = _num(param.value) if param.value else None
    if my_num is None:
        return  # formula / pin reference / empty — not comparable

    if param_def.rel_above is not None:
        ref, ref_num = _resolve(param_def.rel_above)
        if ref_num is not None and my_num <= ref_num:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"{param.key} ({param.value}) must be above {param_def.rel_above} ({ref}).",
                line_number=param.line_number,
            ))

    if param_def.rel_below is not None:
        ref, ref_num = _resolve(param_def.rel_below)
        if ref_num is not None and my_num >= ref_num:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"{param.key} ({param.value}) must be below {param_def.rel_below} ({ref}).",
                line_number=param.line_number,
            ))

    if param_def.rel_between is not None:
        low_name, high_name = param_def.rel_between
        low, low_num = _resolve(low_name)
        high, high_num = _resolve(high_name)
        if low_num is None or high_num is None:
            return  # skip when either bound is unresolvable
        if my_num < low_num or my_num > high_num:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"{param.key} ({param.value}) must be between {low_name} ({low}) and {high_name} ({high}).",
                line_number=param.line_number,
            ))

    # Single-sided inclusive refs: Klipper minval=<param> / maxval=<param>.
    if param_def.rel_min is not None:
        ref, ref_num = _resolve(param_def.rel_min)
        if ref_num is not None and my_num < ref_num:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"{param.key} ({param.value}) must be at or above {param_def.rel_min} ({ref}).",
                line_number=param.line_number,
            ))

    if param_def.rel_max is not None:
        ref, ref_num = _resolve(param_def.rel_max)
        if ref_num is not None and my_num > ref_num:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param=param.key,
                message=f"{param.key} ({param.value}) must be at or below {param_def.rel_max} ({ref}).",
                line_number=param.line_number,
            ))


def _skip_missing_required_param(section: ConfigSection, param_name: str, active_params: set[str]) -> bool:
    if "*" in param_name:
        return True

    if section.section_type == "bed_mesh" and param_name in {"mesh_min", "mesh_max"}:
        return _is_round_bed_mesh(active_params)

    if section.section_type == "dual_carriage" and "primary_carriage" in active_params:
        return param_name in {"axis", "step_pin", "dir_pin", "microsteps", "rotation_distance"}

    if (
        section.section_type == "tmc2240"
        and param_name == "cs_pin"
        and "uart_pin" in active_params
    ):
        # tmc2240.py:352 — uart_pin present selects the UART path; cs_pin
        # is never read (SPI-mode-only requirement).
        return True

    return False


def _validate_printer_requirements(section: ConfigSection, active_params: set[str], result: ValidationResult):
    kinematics = section.get_value("kinematics").strip().lower()
    conditional_requirements = {
        "delta": ["delta_radius"],
        "rotary_delta": ["shoulder_radius", "shoulder_height"],
    }

    for param_name in conditional_requirements.get(kinematics, []):
        if param_name in active_params:
            continue
        result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param=param_name,
            message=f"Required parameter '{param_name}' is missing.",
            line_number=section.line_number,
        ))


def _is_round_bed_mesh(active_params: set[str]) -> bool:
    return any(param in active_params for param in ("mesh_radius", "mesh_origin", "round_probe_count"))


def _validate_bed_mesh_requirements(section: ConfigSection, active_params: set[str], result: ValidationResult):
    required_params = ["mesh_radius"] if _is_round_bed_mesh(active_params) else ["mesh_min", "mesh_max"]

    for param_name in required_params:
        if param_name in active_params:
            continue
        result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param=param_name,
            message=f"Required parameter '{param_name}' is missing.",
            line_number=section.line_number,
        ))


def _validate_lettered_stepper_requirements(
    section: ConfigSection,
    active_params: set[str],
    printer_kinematics: str | None,
    result: ValidationResult,
) -> None:
    match = LETTERED_STEPPER_RE.match(section.section_type)
    if match is None or printer_kinematics is None:
        return

    stepper_letter = match.group(1).lower()
    required_params: list[str] = []

    if printer_kinematics == "delta":
        required_params.append("rotation_distance")
        if stepper_letter == "a":
            required_params.extend(["position_endstop", "arm_length"])
    elif printer_kinematics == "rotary_delta":
        required_params.append("gear_ratio")
        if "rotation_distance" in active_params:
            result.errors.append(ValidationError(
                severity="error",
                section=section.full_header,
                param="rotation_distance",
                message="Parameter 'rotation_distance' is not valid for rotary_delta stepper sections; use 'gear_ratio' instead.",
                line_number=section.line_number,
            ))
        if stepper_letter == "a":
            required_params.extend(["position_endstop", "upper_arm_length", "lower_arm_length"])
    elif printer_kinematics == "winch":
        required_params.extend(["rotation_distance", "anchor_x", "anchor_y", "anchor_z"])
    else:
        return

    for param_name in required_params:
        if param_name in active_params:
            continue
        result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param=param_name,
            message=f"Required parameter '{param_name}' is missing.",
            line_number=section.line_number,
        ))


def _validate_minimum_screw_count(
    section: ConfigSection,
    active_params: set[str],
    result: ValidationResult,
) -> None:
    screw_count = sum(1 for param_name in active_params if SCREW_PARAM_RE.fullmatch(param_name))
    if screw_count >= 3:
        return

    result.errors.append(ValidationError(
        severity="error",
        section=section.full_header,
        param="",
        message=f"{section.section_type}: Must have at least three screws",
        line_number=section.line_number,
    ))


def _check_dependencies(
    config: ConfigFile,
    defined_sections: set[str],
    save_config_section_types: set[str],
    save_config_component_groups: set[str],
    result: ValidationResult,
):
    """Check that required dependencies are present."""
    active_sections: list[ConfigSection] = []
    active_component_groups: set[str] = set()
    for s in config.sections:
        sec_def = get_section_def(s.section_type)
        if sec_def is None:
            active_sections.append(s)
            continue
        if sec_def.category in ("sub_component", "feature"):
            if s.is_commented_out:
                continue
            real_params = [p for p in s.params if p.key != "_comment_"]
            if real_params and all(p.is_commented_out for p in real_params):
                continue
        active_sections.append(s)
        active_component_groups.add(sec_def.component_group)

    section_types = {s.section_type for s in active_sections} | save_config_section_types
    active_component_groups |= save_config_component_groups

    for section in active_sections:
        sec_def = get_section_def(section.section_type)
        if sec_def and sec_def.requires:
            for req in sec_def.requires:
                if not _dependency_is_satisfied(req, section_types, active_component_groups):
                    result.errors.append(ValidationError(
                        severity="warning",
                        section=section.full_header,
                        param="",
                        message=f"Section [{section.full_header}] requires [{req}] which is not defined.",
                        line_number=section.line_number,
                    ))


def _dependency_is_satisfied(req: str, section_types: set[str], component_groups: set[str]) -> bool:
    if req in section_types:
        return True

    return bool(REQUIREMENT_COMPONENT_GROUPS.get(req, set()) & component_groups)


def _find_param_def(sec_def, key: str):
    """Match a config param key against a section's param defs.

    Case-insensitive on both sides, with `prefix*suffix` wildcard names.
    Returns the first matching ParamDef or None.
    """
    if sec_def is None:
        return None
    param_key_lower = key.lower()
    for pd in sec_def.params:
        wildcard_match = False
        if "*" in pd.name:
            wildcard_prefix, wildcard_suffix = pd.name.lower().split("*", 1)
            wildcard_match = (
                param_key_lower.startswith(wildcard_prefix)
                and param_key_lower.endswith(wildcard_suffix)
            )
        if pd.name == key or pd.name.lower() == param_key_lower or wildcard_match:
            return pd
    return None
