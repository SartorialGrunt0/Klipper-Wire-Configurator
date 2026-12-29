"""Klipper configuration validator.

Checks for:
- Required parameters missing
- Invalid parameter types
- Unknown sections
- Duplicate sections (when max_instances=1)
- Missing required hardware dependencies
- Pin conflicts
- Invalid enum values
"""
from __future__ import annotations

import os

from parser.config_parser import ConfigFile, ConfigSection
from parser.config_schema import (
    ParamType,
    SectionDef,
    get_section_def,
)
from parser import param_coverage
from services.warning_acknowledgments import (
    canonicalize_section,
    finding_identity,
    load_acknowledged_duplicate_section_types,
    load_acknowledged_warning_identities,
    load_acknowledged_warning_sections,
)
from services.gcode_registry import (
    build_project_context,
)

# Finding codes produced by the registry scan (defined in
# services.warning_acknowledgments so identity derivation needs no import
# back into the validator; re-exported here for validator consumers).
from services.warning_acknowledgments import GCODE_FINDING_CODES  # noqa: F401

from dataclasses import dataclass, field


@dataclass
class ValidationError:
    severity: str  # "error", "warning", "info"
    section: str  # Section header where error occurs
    param: str  # Parameter name (empty if section-level)
    message: str
    line_number: int = 0
    # Stable machine-facing identity for error classes that the frontend
    # branches on (retry-exempt, acknowledge gate, Jinja repair derivation).
    # Empty string when no consumer needs a code. `message` stays human-facing
    # and may be reworded freely without breaking those branches.
    code: str = ""
    # Code-specific discriminator for ack identities, set at the emit site
    # (gcode findings carry the command name, so one ack silences one
    # command in a macro, not the whole macro body). Round-tripped to the
    # client and echoed back on bulk-ack.
    extra: str = ""

    def to_dict(self) -> dict:
        return {
            "severity": self.severity,
            "section": self.section,
            "param": self.param,
            "message": self.message,
            "line_number": self.line_number,
            "code": self.code,
            "extra": self.extra,
        }


@dataclass
class ValidationResult:
    errors: list[ValidationError] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(e.severity == "error" for e in self.errors)

    @property
    def has_warnings(self) -> bool:
        return any(e.severity == "warning" for e in self.errors)

    def to_dict(self) -> dict:
        return {
            "has_errors": self.has_errors,
            "has_warnings": self.has_warnings,
            "errors": [e.to_dict() for e in self.errors],
        }

    def human_to_dict(self) -> dict:
        """D1 boundary in ONE place: render-simulation advisories
        (warning/info severity, sim-origin codes) never reach a
        human-facing validation response, and the has_errors/
        has_warnings flags are RECOMPUTED from the filtered list
        (review B-L2/C-F5: to_dict() would ship flags counting the
        filtered-out advisories — stale dots in the issues panel).
        Sim ERRORS pass: a broken rendered shape is a true defect."""
        from parser.macro_render import is_sim_advisory
        d = self.to_dict()
        kept = [e for e in d["errors"]
                if not is_sim_advisory(e.get("code", ""),
                                       e.get("severity", ""))]
        d["errors"] = kept
        d["has_errors"] = any(e["severity"] == "error" for e in kept)
        d["has_warnings"] = any(e["severity"] == "warning" for e in kept)
        return d


@dataclass(frozen=True)
class PinUse:
    pin: str
    section: str
    section_type: str
    param: str
    line_number: int = 0
    filename: str = ""
    # cs_pin of a daisy-chained TMC2130/TMC5160 (chain_length >= 2): klippy
    # looks it up with share_type="tmc_spi_cs" (tmc2130.py:190-194), so
    # pins.py permits several such drivers on one pin.
    tmc_spi_chain_cs: bool = False

    @property
    def label(self) -> str:
        if self.filename:
            return f"{self.filename}:[{self.section}] {self.param}"
        return f"[{self.section}] {self.param}"


def _basename(filename: str) -> str:
    return filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]


def _get_printer_kinematics(config: ConfigFile) -> str | None:
    printer = config.get_section("printer")
    if printer is None or printer.is_commented_out:
        return None
    kinematics = printer.get_value("kinematics").strip().lower()
    return kinematics or None


def _suppress_acknowledged_warning_identities(
    filename: str, result: ValidationResult,
) -> None:
    """Drop warnings whose stable identity is bulk-acknowledged (Phase 4).

    Warnings only — errors and info are never suppressed from the identity
    store. Runs at the end of every ``validate_config`` call, so both
    single-file and project validation get it (project mode calls this per
    file first, then adds cross-file findings which are already filtered).
    """
    if not any(e.severity == "warning" and e.code for e in result.errors):
        return
    try:
        acked = load_acknowledged_warning_identities()
    except Exception:
        return
    if not acked:
        return
    result.errors = [
        e for e in result.errors
        if not (
            e.severity == "warning"
            and e.code
            and finding_identity(filename, e.code, e.section, e.param,
                                 e.extra) in acked
        )
    ]


def _include_self_reference(config: ConfigFile) -> ValidationError | None:
    """Finding for a file whose [include] names itself (None when clean).

    Klipper resolves includes recursively with no visited-set guard, so a
    self-include never terminates and the printer cannot start. Cross-file
    loops need the project pass (`_check_include_cycles`); a self-include is
    visible from ONE file, so it is caught here — and therefore on every
    validation path, including single-file editor validation. The
    include-line scan is the shared `project_checks._active_include_lines`
    law (#96).
    """
    own = _basename(config.filename)
    if not own:
        return None
    for _holder, line_number, full_header, spec in (
            project_checks._active_include_lines({config.filename: config})):
        if _basename(spec) == own:
            return ValidationError(
                severity="error",
                section=full_header,
                param="",
                message=(
                    f"[include {spec}] makes {own} include itself — Klipper "
                    "loads includes recursively, so this file can never "
                    "finish loading. Remove that include line."
                ),
                line_number=line_number,
                code="include_cycle",
            )
    return None


# ══════════════════════════════════════════════════════════════════════
# Single-file validation: context + named check passes (CX-04).
#
# validate_config is a thin orchestrator; every rule lives in one of the
# named helpers below and runs in EXACTLY the sequence the pre-CX-04 body
# did: file-level prechecks, then per-section checks through the
# _SECTION_* registries, then the post-loop passes in _FILE_POST_CHECKS.
# Cross-module calls stay on the owner module object (hardware_checks.X,
# param_checks.X, project_checks.X, gcode_scan.X) so monkeypatching the
# owner modules remains effective.
# ══════════════════════════════════════════════════════════════════════

@dataclass
class _FileCheckContext:
    """Shared state for one validate_config run (CX-04).

    ``sec_def`` / ``active_params`` are transient per-section state, set by
    ``_validate_section`` before each registry pass runs.
    """
    config: ConfigFile
    result: ValidationResult
    gcode_registry: bool
    acknowledged_sections: set[str]
    acknowledged_duplicate_types: set[str]
    printer_kinematics: str | None
    section_counts: dict[str, int] = field(default_factory=dict)
    used_pins: dict[str, list[PinUse]] = field(default_factory=dict)
    defined_sections: set[str] = field(default_factory=set)
    # User-defined [thermistor NAME] sections are registered as sensor
    # factories by heaters.py at load, so they are valid sensor_type values
    # alongside the builtin enum (heaters.py add_factory, exact-name
    # lookup — configparser section names are case-sensitive).
    user_thermistor_names: set[str] = field(default_factory=set)
    # A TMC driver's diag pin is allocated only while sensorless homing is
    # active for that driver (tmc.py TMCVirtualPinHelper.setup_pin); compute
    # the set of '<chip>:virtual_endstop' references once per file so dead
    # diag pins never enter the conflict ledger.
    active_virtual_chips: set[str] = field(default_factory=set)
    save_config_params_by_header: dict[str, set[str]] = field(default_factory=dict)
    save_config_section_types: set[str] = field(default_factory=set)
    save_config_component_groups: set[str] = field(default_factory=set)
    sec_def: SectionDef | None = None
    active_params: set[str] = field(default_factory=set)


def _check_unclosed_section_headers(ctx: _FileCheckContext) -> None:
    # Malformed section header (column-0 '[' with no closing ']') — Klipper
    # hard-fails at load with "Unable to read section header", so this is an
    # error that blocks save. The parser records the exact line; the section
    # header itself is absent from config.sections, so this check runs
    # independently of the per-section loop below.
    for line_number, header_text in ctx.config.unclosed_headers:
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=header_text.lstrip("[").strip() or header_text,
            param="",
            message=(
                f"Section header '{header_text}' is missing its closing ']' — "
                "Klipper will refuse to load this file. Add the closing "
                "bracket (e.g. '[mcu mainboard]')."
            ),
            line_number=line_number,
            code="unclosed_section_header",
        ))


def _check_malformed_lines(ctx: _FileCheckContext) -> None:
    # Column-0 line configparser itself rejects (unindented value wrap,
    # stray prose, bare Jinja at column 0) — the load aborts with
    # ParsingError before anything runs, so this blocks save. Section is
    # resolved to the enclosing header so the graph dot and gutter agree.
    for line_number, line_text in ctx.config.malformed_lines:
        enclosing = ""
        enclosing_line = 0
        for sec in ctx.config.sections:
            if sec.is_commented_out or not sec.line_number:
                continue
            if sec.line_number <= line_number and sec.line_number >= enclosing_line:
                enclosing = sec.full_header
                enclosing_line = sec.line_number
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=enclosing,
            param="",
            message=(
                f"Line '{line_text}' at column 0 is not a section header or "
                "an option — Klipper will refuse to load this file. If it is "
                "the continuation of the value above, indent it."
            ),
            line_number=line_number,
            code="malformed_config_line",
        ))


def _check_include_self_reference(ctx: _FileCheckContext) -> None:
    # A file that includes itself: same recursive-load failure as a
    # multi-file cycle, but visible from one file — so it is checked here
    # and shows on every validation path (the cross-file walk in
    # validate_project_configs skips one-file loops to avoid duplicates).
    self_reference = _include_self_reference(ctx.config)
    if self_reference is not None:
        ctx.result.errors.append(self_reference)


# File-level prechecks, run before the per-section loop, in this order.
_FILE_PRECHECKS = [
    _check_unclosed_section_headers,
    _check_malformed_lines,
    _check_include_self_reference,
]


def _init_file_state(ctx: _FileCheckContext) -> None:
    """Collect the per-file derived state the section loop consults."""
    config = ctx.config
    ctx.user_thermistor_names = {
        section.section_name.strip()
        for section in config.sections
        if section.section_type == "thermistor" and not section.is_commented_out
        and section.section_name.strip()
    }
    ctx.active_virtual_chips = hardware_checks._collect_active_virtual_endstop_chips(config.sections)

    for save_section in config.save_config_sections:
        ctx.save_config_params_by_header.setdefault(save_section.full_header, set()).update({
            param.key
            for param in save_section.params
            if not param.is_commented_out and param.key != "_comment_"
        })
        ctx.defined_sections.add(save_section.full_header)
        # SAVE_CONFIG sections contribute persisted values for existing sections,
        # but they should not satisfy cross-section hardware dependencies.


def _check_macro_template_jinja(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # Validate Jinja-template bodies (gcode_macro / delayed_gcode use
    # 'gcode'; display_template / display_data use 'text') so dropped
    # {% endif %} and similar structural errors are caught in the
    # graph/text editors and the AI draft retry loop.
    sec_type = section.section_type
    if sec_type in gcode_scan._MACRO_TEMPLATE_SECTIONS or sec_type in gcode_scan._DISPLAY_TEMPLATE_SECTIONS:
        gcode_scan._validate_macro_jinja(section, ctx.result)


def _check_macro_render_simulation(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # W2 render simulation for the gcode family only: display
    # templates render UI text, not commands, so rendered-command
    # verdicts do not apply to them.
    if ctx.gcode_registry and section.section_type in gcode_scan._MACRO_TEMPLATE_SECTIONS:
        gcode_scan._simulate_macro_render(section, ctx.result)


def _check_neopixel_color_order(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # neopixel.color_order: each entry must be a permutation of RGB or
    # RGBW (extras/neopixel.py:33-37). It is a per-chain list, not a plain
    # enum, so it gets a dedicated check.
    if section.section_type == "neopixel":
        hardware_checks._validate_neopixel_color_order(section, ctx.result)


# Run for EVERY section before defined_sections.add / section_counts
# increment (see _validate_section — suppressed sections never reach them).
_SECTION_PRE_REGISTER_CHECKS = [
    _check_macro_template_jinja,
    _check_macro_render_simulation,
    _check_neopixel_color_order,
]


def _check_unknown_section(ctx: _FileCheckContext, section: ConfigSection) -> None:
    """Handle a section whose type has no SectionDef (always ends the section).

    A KNOWN type written in the WRONG CASE is a hard fail, not an
    acknowledgeable typo (2026-09-29). Klipper's load_object resolves a
    section's type token to a module FILENAME — extras/<token>.py, a literal
    lookup (klippy.py:92-102) — so '[Gcode_Macro x]' raises "Unable to load
    module 'Gcode_Macro x'" while '[gcode_macro x]' loads. Checked BEFORE the
    ack path on purpose: an ack granted for the old warning must not silence
    a finding that can never be saved. A genuinely unknown token stays a
    warning — it may be a plugin-provided section, which loads fine and is
    KWC's documented blind spot.
    """
    sec_type = section.section_type
    token = sec_type.split()[0] if sec_type else sec_type
    folded = token.lower()
    if token and folded != token and get_section_def(folded) is not None:
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param="",
            message=(
                f"Section type '{token}' is not valid — Klipper "
                f"section types are case-sensitive and this one "
                f"resolves to a module file that does not exist, so "
                f"the config cannot load. Write '[{folded}"
                f"{sec_type[len(token):]}]'."),
            line_number=section.line_number,
            code="section_type_case",
        ))
        return
    if canonicalize_section(section) in ctx.acknowledged_sections:
        return
    # Unknown section - just a warning
    ctx.result.errors.append(ValidationError(
        severity="warning",
        section=section.full_header,
        param="",
        message=f"Unknown section type '{sec_type}'. Parameters won't be validated.",
        line_number=section.line_number,
        code="unknown_section",
    ))


def _check_singleton_redefinition(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # Check max instances
    # Klipper merges a duplicated singleton section (later definition
    # wins) and never hard-fails, so this is info — legal, order-
    # dependent, no action required. The old warning tier forced ack +
    # save-button yellow on a finding that was not wrong (3.5).
    # An acknowledged section type still suppresses the finding (ack is
    # per type — existing users' acks stay effective).
    sec_type = section.section_type
    sec_def = ctx.sec_def
    if sec_def is None:  # registry guarantee: known sections only
        return
    if sec_def.max_instances == 1 and ctx.section_counts[sec_type] > 1:
        if sec_type not in ctx.acknowledged_duplicate_types:
            ctx.result.errors.append(ValidationError(
                severity="info",
                section=section.full_header,
                param="",
                message=(
                    f"Section [{sec_type}] is defined multiple times in this"
                    " file. Klipper merges duplicate sections — the later"
                    " definition takes precedence."
                ),
                line_number=section.line_number,
                code="project_duplicate",
            ))


def _check_missing_required_params(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # Check required parameters
    sec_def = ctx.sec_def
    if sec_def is None:  # registry guarantee: known sections only
        return
    for param_def in sec_def.params:
        if not param_def.required or param_def.name in ctx.active_params:
            continue
        if param_def.name == "rotation_distance" and "gear_ratio" in ctx.active_params:
            # klippy/stepper.py parse_step_distance (297-309):
            # rotation_distance is read only when gear_ratio is absent
            # (the units_in_radians path fixes one rotation at 2*pi).
            continue
        if param_checks._skip_missing_required_param(section, param_def.name, ctx.active_params):
            continue
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param=param_def.name,
            message=f"Required parameter '{param_def.name}' is missing.",
            line_number=section.line_number,
        ))


def _check_printer_requirements(ctx: _FileCheckContext, section: ConfigSection) -> None:
    if section.section_type == "printer":
        param_checks._validate_printer_requirements(section, ctx.active_params, ctx.result)


def _check_bed_mesh_requirements(ctx: _FileCheckContext, section: ConfigSection) -> None:
    if section.section_type == "bed_mesh":
        param_checks._validate_bed_mesh_requirements(section, ctx.active_params, ctx.result)


def _check_lettered_stepper_requirements(ctx: _FileCheckContext, section: ConfigSection) -> None:
    if param_checks.LETTERED_STEPPER_RE.match(section.section_type):
        param_checks._validate_lettered_stepper_requirements(
            section, ctx.active_params, ctx.printer_kinematics, ctx.result)


def _check_minimum_screw_count(ctx: _FileCheckContext, section: ConfigSection) -> None:
    if section.section_type in {"bed_screws", "screws_tilt_adjust"}:
        param_checks._validate_minimum_screw_count(section, ctx.active_params, ctx.result)


def _check_sensorless_homing(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # Sensorless homing warning: diag_pin or driver_SGTHRS with homing_retract_dist != 0
    if section.section_type.startswith("stepper") or section.section_type.startswith("extruder"):
        hardware_checks._check_sensorless_homing_warning(section, ctx.result, ctx.config)


def _check_mcu_communication(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # MCU-specific: validate communication method (serial XOR canbus_uuid)
    if section.section_type != "mcu":
        return
    active_params = ctx.active_params
    # Param findings anchor on THEIR line (house pattern: _unknown_param_-
    # finding, gcode_scan, hardware_checks pass param.line_number, and the
    # UI's resolveIssueLine trusts any backend line > 0 — a section number
    # here would pin the gutter dot to the header forever). Which
    # occurrence of a duplicated key is active is NOT decided here anymore:
    # ConfigSection.active_param_map (getlast, Klipper override semantics)
    # is the one definition, shared with every other consumer (#93).
    active_param_objs = section.active_param_map()

    def _param_line(key: str) -> int:
        p = active_param_objs.get(key)
        return p.line_number if p is not None and p.line_number else section.line_number

    has_serial = "serial" in active_params
    has_baud = "baud" in active_params
    has_canbus = "canbus_uuid" in active_params
    if has_serial and has_canbus:
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param="serial",
            message="Cannot specify both 'serial' and 'canbus_uuid'. Use one communication method.",
            line_number=_param_line("serial"),
        ))
    elif not has_serial and not has_canbus:
        # No param line exists to point at — the header is the honest anchor.
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param="serial",
            message="MCU requires either 'serial' (USB/UART) or 'canbus_uuid' (CAN bus) to be set.",
            line_number=section.line_number,
        ))
    if has_canbus and has_baud:
        ctx.result.errors.append(ValidationError(
            severity="error",
            section=section.full_header,
            param="baud",
            message="Cannot specify 'baud' when 'canbus_uuid' is set. Baud only applies to serial connections.",
            line_number=_param_line("baud"),
        ))
    # #76: the four SILENT startup-fails. Present-but-empty IS specified in
    # Klipper ('' is not None — mcu.py), and emptiness is judged in whichever
    # branch is LIVE, so the values come from section.params (active_params is
    # a set of NAMES only, see validator._FileCheckContext).
    active_values = {k: (p.value or "") for k, p in active_param_objs.items()}
    if has_canbus:
        # Klipper's CAN branch takes over whenever canbus_uuid is PRESENT (even
        # empty, '' is not None — mcu.py), so these options are live and MUST
        # have values.
        if not active_values.get("canbus_uuid", "").strip():
            ctx.result.errors.append(ValidationError(
                severity="error", section=section.full_header, param="canbus_uuid",
                message="Empty value for 'canbus_uuid'. Klipper fails at startup "
                        "(Invalid CAN uuid) — fill in a UUID or comment the line out.",
                line_number=_param_line("canbus_uuid")))
        if "canbus_interface" in active_values and not active_values["canbus_interface"].strip():
            ctx.result.errors.append(ValidationError(
                severity="error", section=section.full_header, param="canbus_interface",
                message="Empty value for 'canbus_interface'. Klipper fails at startup "
                        "(Unable to open CAN port) — name the interface (e.g. can0) or comment it out.",
                line_number=_param_line("canbus_interface")))
        if "restart_method" in active_values:
            ctx.result.errors.append(ValidationError(
                severity="error", section=section.full_header, param="restart_method",
                message="Cannot specify 'restart_method' when 'canbus_uuid' is set. "
                        "restart_method applies only to serial connections (comment it out).",
                line_number=_param_line("restart_method")))
    elif has_serial and not active_values.get("serial", "").strip():
        ctx.result.errors.append(ValidationError(
            severity="error", section=section.full_header, param="serial",
            message="Empty value for 'serial'. Klipper fails at startup "
                    "(Unable to open serial port) — set the device path (e.g. /dev/serial/by-id/...).",
            line_number=_param_line("serial")))


def _unknown_param_finding(sec_def: SectionDef, section: ConfigSection, param) -> ValidationError:
    """Finding for a parameter no definition matched (severity by grounding).

    Escalate only when KWC can GROUND the claim (plan
    2026-09-29_230500-unknown-param-escalation). Klipper hard-fails on any
    option no module read: configfile.py check_unused (424-441) runs as the
    last step of startup (klippy.py:127). An ungrounded warning here means a
    config klippy REFUSES to load can still be saved from the editor or
    applied by the AI chat edit path (both treat warnings as advisory).
    Grounding requires: the SectionDef models at least one param (params=[]
    means KWC makes no claim), a coverage record exists for the section
    type, and the param is absent from it. Wildcard param names never reach
    here — _find_param_def matched them. (SectionDef wildcards only;
    coverage-record wildcards are matched inside param_known.) Reaching this
    point also means the section type is known (the unknown_section skip is
    upstream), so plugin sections are unaffected.
    """
    sec_type = section.section_type
    grounded = (
        bool(sec_def.params)
        and param_coverage.has_record(sec_type)
        and not param_coverage.param_known(sec_type, param.key.lower())
    )
    unknown_msg = (
        f"Unknown parameter '{param.key}' for section [{sec_type}] "
        "— Klipper reads no such option here and will refuse to "
        "start with this config."
        if grounded else
        f"Unknown parameter '{param.key}' for section [{sec_type}]."
    )
    if param.key.lower().startswith("params_"):
        # `params_<NAME>` is NOT a Klipper macro option
        # (gcode_macro reads only gcode / description /
        # rename_existing / variable_*; an unread option is a
        # load error at configfile.py:440). The ERROR is
        # correct parity — the message must teach the two
        # spellings that actually work.
        pname = param.key[len("params_"):].upper()
        unknown_msg += (
            f" '{param.key}' is not a Klipper parameter-default "
            f"option: read the value as {{params.{pname}}} and "
            "give it a fallback with |default('...') in the "
            "gcode body, or have the caller pass it "
            f"({pname}=...)."
        )
    return ValidationError(
        severity="error" if grounded else "warning",
        section=section.full_header,
        param=param.key,
        message=unknown_msg,
        line_number=param.line_number,
        code="unknown_param",
    )


def _check_section_parameters(ctx: _FileCheckContext, section: ConfigSection) -> None:
    # Validate individual parameters (unknown-param, enum/value, relational,
    # pin tracking). The dead-TMC-diag skip is a `continue` of THIS loop:
    # the pin never enters the conflict ledger, later params still check.
    sec_def = ctx.sec_def
    if sec_def is None:  # registry guarantee: known sections only
        return
    for param in section.params:
        if param.is_commented_out or param.key == "_comment_":
            continue

        # Find param definition (case-insensitive match)
        param_def = param_checks._find_param_def(sec_def, param.key)

        if param_def is None:
            ctx.result.errors.append(_unknown_param_finding(sec_def, section, param))
            continue

        # sensor_type is validated against the BUILTIN Klipper sensor
        # list, but heaters.py add_factory also registers every user
        # [thermistor NAME] section in the config (Config_Reference:
        # "if one defines a [thermistor my_thermistor] section then one
        # may use sensor_type: my_thermistor"). Skip the enum check for
        # those names; unknown names still error.
        if not (
            param.key == "sensor_type"
            and param.value.strip() in ctx.user_thermistor_names
        ):
            param_checks._validate_param_value(param, param_def, section, ctx.result)

        # Relational validation (param A vs param B, same section)
        param_checks._check_relational_param(param, param_def, section, ctx.result)

        # Track pin usage
        if param_def.param_type == ParamType.PIN and param.value:
            if hardware_checks._is_dead_tmc_diag_use(param, section, ctx.active_virtual_chips):
                continue
            hardware_checks._track_pin_usage(param, section, ctx.used_pins)


# Known-section checks, in the order the pre-CX-04 inline body ran them.
_SECTION_CHECKS = [
    _check_singleton_redefinition,
    _check_missing_required_params,
    _check_printer_requirements,
    _check_bed_mesh_requirements,
    _check_lettered_stepper_requirements,
    _check_minimum_screw_count,
    _check_sensorless_homing,
    _check_mcu_communication,
    _check_section_parameters,
]


def _validate_section(ctx: _FileCheckContext, section: ConfigSection) -> None:
    """Run every check for one section, preserving the original control flow.

    The pre-register checks (Jinja / render simulation / neopixel) run
    BEFORE defined_sections.add and the count increment so suppressed and
    unknown sections never register; an unknown type is fully handled by
    _check_unknown_section and the section ends there, exactly like the
    old `continue` branches.
    """
    if section.section_type == "include" or section.is_commented_out:
        return
    sec_type = section.section_type

    # Get schema definition
    sec_def = get_section_def(sec_type)

    if hardware_checks._is_suppressed_for_validation(section, sec_def.category if sec_def else None):
        return

    ctx.sec_def = sec_def

    for check in _SECTION_PRE_REGISTER_CHECKS:
        check(ctx, section)

    ctx.defined_sections.add(section.full_header)

    # Track section counts
    ctx.section_counts[sec_type] = ctx.section_counts.get(sec_type, 0) + 1

    if sec_def is None:
        _check_unknown_section(ctx, section)
        return

    ctx.active_params = {
        p.key
        for p in section.params
        if not p.is_commented_out and p.key != "_comment_"
    }
    ctx.active_params |= ctx.save_config_params_by_header.get(section.full_header, set())

    for check in _SECTION_CHECKS:
        check(ctx, section)


def _append_special_temperature_sensor_errors_single(ctx: _FileCheckContext) -> None:
    hardware_checks._append_special_temperature_sensor_errors(
        {ctx.config.filename: ctx.result},
        hardware_checks._collect_special_temperature_sensor_uses({ctx.config.filename: ctx.config}),
    )


def _check_dependencies_single(ctx: _FileCheckContext) -> None:
    param_checks._check_dependencies(
        ctx.config,
        ctx.defined_sections,
        ctx.save_config_section_types,
        ctx.save_config_component_groups,
        ctx.result,
    )


def _check_pin_conflicts_single(ctx: _FileCheckContext) -> None:
    # Check for pin conflicts (drop uses shadowed by duplicate-section merge —
    # a pin value overridden by a later definition of the same section is
    # never allocated by Klipper)
    hardware_checks._drop_shadowed_pin_uses(ctx.used_pins, hardware_checks._collect_live_pin_values_single_file(ctx.config))
    hardware_checks._check_pin_conflicts(
        ctx.used_pins,
        ctx.result,
        hardware_checks._collect_duplicate_pin_override_pins(
            {ctx.config.filename: ctx.config}, {ctx.config.filename},
        ),
    )


def _check_tmc_spi_chain_single(ctx: _FileCheckContext) -> None:
    # TMC SPI daisy-chain consistency (same length / unique positions).
    hardware_checks._check_tmc_spi_chain_conflicts(
        {ctx.config.filename: ctx.config}, {ctx.config.filename: ctx.result}, {ctx.config.filename},
    )


def _check_same_file_duplicate_headers_single(ctx: _FileCheckContext) -> None:
    # Same-file exact-header duplicates (multi-instance types — singletons
    # are handled by the count check in the section loop).
    project_checks._append_same_file_duplicate_headers(ctx.config, ctx.result, ctx.acknowledged_duplicate_types)


def _scan_file_gcode_commands_single(ctx: _FileCheckContext) -> None:
    # G-code command registry scan (file-local context; project validation
    # re-derives these findings cross-file). Warning tier only.
    ctx.result.errors.extend(gcode_scan._scan_file_gcode_commands(
        ctx.config, build_project_context({ctx.config.filename: ctx.config}),
        enabled=ctx.gcode_registry))
    ctx.result.errors.extend(gcode_scan._scan_gcode_macro_renames(
        ctx.config, build_project_context({ctx.config.filename: ctx.config}),
        enabled=ctx.gcode_registry))


def _suppress_acknowledged_warnings_single(ctx: _FileCheckContext) -> None:
    # Bulk-ack suppression (Phase 4 save gate): drop warnings whose stable
    # identity is in the identity store. Warnings ONLY — errors are never
    # acknowledged (the save-gate override is per-save by design), and info
    # is never suppressed from this store either. The per-section
    # snippet/type stores consulted during the section loop keep working in
    # parallel.
    _suppress_acknowledged_warning_identities(ctx.config.filename, ctx.result)


# Post-loop passes, in the order the pre-CX-04 inline body ran them.
_FILE_POST_CHECKS = [
    _append_special_temperature_sensor_errors_single,
    _check_dependencies_single,
    _check_pin_conflicts_single,
    _check_tmc_spi_chain_single,
    _check_same_file_duplicate_headers_single,
    _scan_file_gcode_commands_single,
    _suppress_acknowledged_warnings_single,
]


def validate_config(config: ConfigFile, *, gcode_registry: bool = True) -> ValidationResult:
    """Validate a full configuration file.

    gcode_registry=False suppresses the command-name scan (AI-loop
    consumers: MCP tools, chat draft validation). The scan stays OFF there
    until the edit-tools branch wires it deliberately.

    Orchestrator only (CX-04): file prechecks, the per-section loop through
    _validate_section, then the post-loop passes. Every pass keeps its
    original position in the sequence — later filters (the gcode re-scan in
    project mode, the final ack suppression) depend on exactly when the
    findings they act on were appended.
    """
    ctx = _FileCheckContext(
        config=config,
        result=ValidationResult(),
        gcode_registry=gcode_registry,
        acknowledged_sections=load_acknowledged_warning_sections(),
        acknowledged_duplicate_types=load_acknowledged_duplicate_section_types(),
        printer_kinematics=_get_printer_kinematics(config),
    )

    for check in _FILE_PRECHECKS:
        check(ctx)

    _init_file_state(ctx)

    for section in config.sections:
        _validate_section(ctx, section)

    for check in _FILE_POST_CHECKS:
        check(ctx)

    return ctx.result


# ══════════════════════════════════════════════════════════════════════
# Project validation: named cross-file passes (CX-04).
#
# validate_project_configs is a thin orchestrator; each pass below runs at
# the exact point of the pre-CX-04 sequence and appends to the same
# per-file ValidationResult objects (error ORDER is observable).
# ══════════════════════════════════════════════════════════════════════

def _rederive_project_gcode_findings(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
) -> None:
    """Replace each file's file-local gcode findings with project-context ones.

    G-code registry findings are context-dependent: a macro in A.cfg
    calling a macro defined in B.cfg is legal (one namespace at load).
    """
    project_gcode_ctx = build_project_context(configs)
    # Review fix 2026-09-26: duplicate [gcode_macro X] headers across
    # files are ONE option set in Klipper (strict=False merge), so a
    # rename_existing in ANY file satisfies the shadow collision in
    # every other file. Probe-proven FP: A defined [gcode_macro G28]
    # bare, B defined the same alias WITH rename_existing, and A got
    # a restart-failure error klipper never produces.
    renames_defined_project_wide: set[str] = set()
    # Round-2 review: scope to the include closure — Klipper's load
    # namespace is exactly what printer.cfg (transitively) includes
    # (configfile.py _parse_config); a rename in an UN-included
    # project file must not mask a real shadow error.
    for _cfg_file in project_checks._get_active_project_files(configs):
        _cfg = configs.get(_cfg_file)
        if _cfg is None:
            continue
        for _sec in _cfg.sections:
            if _sec.section_type != "gcode_macro" or _sec.is_commented_out:
                continue
            if any(not p.is_commented_out
                   for p in _sec.get_all_param("rename_existing")):
                renames_defined_project_wide.add(
                    _sec.section_name.strip().upper())
    for filename, result in results.items():
        result.errors = [
            e for e in result.errors if e.code not in GCODE_FINDING_CODES
        ]
        result.errors.extend(gcode_scan._scan_file_gcode_commands(
            configs[filename], project_gcode_ctx))
        result.errors.extend(gcode_scan._scan_gcode_macro_renames(
            configs[filename], project_gcode_ctx))
        result.errors = [
            e for e in result.errors
            if not (e.code == "rename_existing_invalid"
                    and e.param == ""
                    and (e.extra or "").upper() in renames_defined_project_wide)
        ]
        # re-derived warnings bypassed the per-file ack pass above
        _suppress_acknowledged_warning_identities(filename, result)


def _drop_project_wide_thermistor_errors(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
) -> None:
    # A [thermistor NAME] in ANY active file registers a sensor factory for
    # the whole project (Klipper loads includes into one namespace), so a
    # sensor_type error raised file-locally is a false positive when the
    # name is defined elsewhere in the project.
    project_thermistor_names = {
        section.section_name.strip()
        for filename, config in configs.items()
        if filename in project_checks._get_active_project_files(configs)
        for section in config.sections
        if section.section_type == "thermistor" and not section.is_commented_out
        and section.section_name.strip()
    }
    if project_thermistor_names:
        for filename, result in results.items():
            result.errors = [
                e for e in result.errors
                if not (
                    e.severity == "error"
                    and e.param == "sensor_type"
                    and e.message.startswith("Invalid value '")
                    and e.message.split("'")[1] in project_thermistor_names
                )
            ]


def _check_project_singleton_duplicates(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
    active_files: set[str],
    acknowledged_duplicate_types: set[str],
) -> None:
    """Cross-file duplicates of max_instances=1 section types (info)."""
    singleton_sections: dict[str, list[tuple[str, ConfigSection]]] = {}
    for filename, section, sec_def in hardware_checks.iter_active_sections(configs, active_files):
        if sec_def is None or sec_def.max_instances != 1:
            continue

        singleton_sections.setdefault(section.section_type, []).append((filename, section))

    for sec_type, entries in singleton_sections.items():
        files = {filename for filename, _ in entries}
        if len(entries) <= 1 or len(files) <= 1:
            continue

        if sec_type in acknowledged_duplicate_types:
            continue

        project_checks._emit_project_duplicate(results, entries, sec_type)


def _check_project_duplicate_headers(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
    active_files: set[str],
    acknowledged_duplicate_types: set[str],
) -> None:
    # Cross-file EXACT-header duplicates for multi-instance section types
    # (max_instances=0), e.g. two [gcode_macro FOO] or [tmc2209 stepper_x]
    # across included files. Klipper merges duplicate headers
    # case-insensitively (RawConfigParser(strict=False), later file wins)
    # and never hard-fails, so — like singleton-type duplicates — this is an
    # info finding, not an error or warning. Ack (per section type) still
    # suppresses it, same store as the singleton path above.
    header_sections: dict[str, list[tuple[str, ConfigSection]]] = {}
    for filename, section, sec_def in hardware_checks.iter_active_sections(configs, active_files):
        if sec_def is not None and sec_def.max_instances == 1:
            # Singleton types are already covered by the pass above.
            continue

        header_sections.setdefault(section.full_header.lower(), []).append((filename, section))

    for header_entries in header_sections.values():
        files = {filename for filename, _ in header_entries}
        if len(files) <= 1:
            continue

        sec_type = header_entries[0][1].section_type
        if sec_type in acknowledged_duplicate_types:
            continue

        project_checks._emit_project_duplicate(results, header_entries)


def _append_cross_file_temperature_sensor_errors(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
    active_files: set[str],
) -> None:
    hardware_checks._append_special_temperature_sensor_errors(
        results,
        hardware_checks._collect_special_temperature_sensor_uses(configs, active_files=active_files),
        require_multiple_files=True,
    )


def _emit_virtual_endstop_warnings(
    results: dict[str, ValidationResult],
    configs: dict[str, ConfigFile],
    active_files: set[str],
) -> None:
    # Check for z_virtual_endstop without a probe section
    virtual_endstop_warnings = hardware_checks._check_virtual_endstop_without_probe(configs, active_files=active_files)
    for filename, warning in virtual_endstop_warnings:
        hardware_checks.emit_error_once(results[filename], warning)


def _emit_cross_file_dependency_warnings(
    results: dict[str, ValidationResult],
    cross_file_warnings: list[tuple[str, ValidationError]],
) -> None:
    # Check for cross-file dependency issues (e.g., bed_mesh requiring probe in another file)
    for filename, warning in cross_file_warnings:
        hardware_checks.emit_error_once(results[filename], warning)


def _emit_kinematics_warnings(
    results: dict[str, ValidationResult],
    configs: dict[str, ConfigFile],
    active_files: set[str],
) -> None:
    # Check that the printer's kinematics can find its base stepper sections
    # somewhere in the active project (e.g. corexy needs [stepper_x/y/z]).
    kinematics_warnings = hardware_checks._check_kinematics_stepper_requirements(configs, active_files=active_files)
    for filename, warning in kinematics_warnings:
        results[filename].errors.append(warning)


def _check_missing_includes(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
    active_files: set[str],
    all_basenames: set[str],
    include_lines: list[tuple[str, int, str, str]] | None = None,
) -> None:
    # Check that non-glob [include] targets exist in the loaded project
    # (F19). A plain missing include is a Klipper startup hard-fail
    # (configfile.py:187-189 "Include file '%s' does not exist"), so it is
    # an ERROR (severity promotion 2026-08-28). The message carries the
    # resolved path — include resolved relative to the directory of the
    # including file, mirroring configfile.py:183-184 — so the user sees
    # exactly where Klipper would have looked. KWC often loads a PARTIAL
    # import, where the file may exist on disk; the save-gate wording
    # ("will *likely* prevent Klipper from starting") keeps that honest.
    # Globs are never flagged: they name patterns and can never be
    # "resolved" in-memory — the shared _active_include_lines scan already
    # drops them; `include_lines` is the orchestrator's one pre-walked scan
    # (#96), falling back to walking the project here when not supplied.
    lines = (include_lines if include_lines is not None
             else project_checks._active_include_lines(configs, active_files))
    for holder, line_number, full_header, spec in lines:
        if _basename(spec) not in all_basenames:
            include_dir = os.path.dirname(holder.replace("\\", "/"))
            resolved = (
                f"{include_dir}/{spec}" if include_dir else spec
            )
            message = (
                f"Include file '{resolved}' was not found in the "
                "loaded project."
            )
            hardware_checks.emit_error_once(results[holder], ValidationError(
                severity="error",
                section=full_header,
                param="",
                message=message,
                line_number=line_number,
                code="missing_include",
            ))


def _append_include_cycle_findings(
    configs: dict[str, ConfigFile],
    results: dict[str, ValidationResult],
    active_files: set[str],
    include_lines: list[tuple[str, int, str, str]] | None = None,
) -> None:
    # Circular includes: Klipper resolves [include] recursively with no
    # visited-set guard, so A -> B -> A never terminates and the printer
    # fails to start. KWC refused only SELF-includes at the op layer, and
    # nothing caught the two-file cycle: it staged clean through the AI
    # write path and the save gate stayed silent (live trace + REPL repro,
    # Phase-5 parity sweep 2026-09-24). Deterministic graph walk over the
    # loaded project; the finding is anchored on the file+line holding the
    # edge that closes the cycle, and names the whole loop so the fix is
    # obvious. Both passes below consume the ONE include-line scan (#96)
    # instead of each re-walking every section.
    for filename, finding in project_checks._check_include_cycles(
            configs, active_files, include_lines):
        results[filename].errors.append(finding)
    # #75: the same load-twice failure mode reached through TWO HOLDERS on
    # one file instead of a loop (UI re-home law's validation mirror). Same
    # seam, same active-only, non-commented edge model.
    for filename, finding in project_checks._check_include_single_source(
            configs, active_files, include_lines):
        results[filename].errors.append(finding)


def _check_cross_file_pins(configs, results, active_files) -> None:
    # Cross-file pin conflicts (F8): a pin shared by sections in different
    # project files is the same conflict as within one file — Klipper loads
    # the whole project into a single pin namespace.
    hardware_checks._check_cross_file_pin_conflicts(
        configs,
        results,
        hardware_checks._collect_duplicate_pin_override_pins(configs, active_files),
    )


def _check_cross_file_tmc_spi_chain(configs, results, active_files) -> None:
    # TMC SPI daisy chains can span files (drivers in an included file);
    # the per-file pass only sees one file's drivers.
    hardware_checks._check_tmc_spi_chain_conflicts(configs, results, active_files)


def _check_cross_file_pin_chip_membership(configs, results, active_files) -> None:
    # Pin-chip membership (F8): a pin's chip prefix must name a chip the
    # project registers ([mcu NAME], probe, TMC virtual-endstop chips, ...),
    # mirroring klippy/pins.py parse_pin's 'Unknown pin chip name' hard-fail.
    hardware_checks._check_pin_chip_membership(configs, results, active_files)


def validate_project_configs(configs: dict[str, ConfigFile], *,
                             gcode_registry: bool = True,
                             ) -> dict[str, ValidationResult]:
    """Validate a set of config files as one Klipper project.

    Single-file validation remains file-local. For multi-file projects, this
    adds cross-file checks for sections that Klipper allows only once across the
    effective configuration, such as [printer], [stepper_x], or [stepper_z].
    Duplicates are info findings (Klipper merges them, later file wins —
    legal, no action required); an acknowledged section type suppresses them.

    gcode_registry=False suppresses the command-name scan for AI-loop
    consumers (chat draft validation, MCP tools).

    Orchestrator only (CX-04): the passes below run in the pre-CX-04
    sequence, top to bottom; extraction kept every append/filter point at
    the same position so error ORDER is unchanged.
    """
    results = {
        filename: validate_config(config, gcode_registry=gcode_registry)
        for filename, config in configs.items()
    }

    if len(configs) > 1 and gcode_registry:
        _rederive_project_gcode_findings(configs, results)

    # Cross-section references (F25): a TMC driver's header references the
    # stepper section it drives; Klipper resolves it at config load
    # regardless of file count (tmc.py), so this runs for single-file
    # projects too (unlike the cross-file passes below it).
    hardware_checks._check_tmc_stepper_references(configs, results, project_checks._get_active_project_files(configs))

    if len(configs) > 1:
        _drop_project_wide_thermistor_errors(configs, results)

    if len(configs) <= 1:
        return results

    active_files = project_checks._get_active_project_files(configs)
    all_basenames = {_basename(filename) for filename in configs}
    acknowledged_duplicate_types = load_acknowledged_duplicate_section_types()

    _check_project_singleton_duplicates(configs, results, active_files, acknowledged_duplicate_types)

    _check_project_duplicate_headers(configs, results, active_files, acknowledged_duplicate_types)

    _append_cross_file_temperature_sensor_errors(configs, results, active_files)

    _emit_virtual_endstop_warnings(results, configs, active_files)

    cross_file_warnings = hardware_checks._check_cross_file_dependencies(configs, active_files=active_files)
    _emit_cross_file_dependency_warnings(results, cross_file_warnings)

    # Remove false single-file "requires probe" warnings when probe exists in another file.
    # The _check_dependencies function only checks within a single file, so if [bed_mesh] is
    # in one file and [probe] is in another, it incorrectly shows "requires [probe]".
    # The cross-file check above already handles this correctly, so we remove the false warnings.
    project_checks._remove_false_single_file_probe_warnings(results, cross_file_warnings)

    _emit_kinematics_warnings(results, configs, active_files)

    # C-96: ONE scan of the project's active include lines feeds the
    # missing-include, cycle and single-source passes; each used to
    # re-walk every section with its own copy of the filter.
    include_lines = list(project_checks._active_include_lines(
        configs, active_files))

    _check_missing_includes(configs, results, active_files, all_basenames,
                            include_lines)

    _append_include_cycle_findings(configs, results, active_files,
                                   include_lines)

    _check_cross_file_pins(configs, results, active_files)

    _check_cross_file_tmc_spi_chain(configs, results, active_files)

    _check_cross_file_pin_chip_membership(configs, results, active_files)

    # Bulk-ack suppression for the CROSS-FILE findings added above (per-file
    # findings were already filtered inside validate_config). Warnings only.
    for filename, result in results.items():
        _suppress_acknowledged_warning_identities(filename, result)

    return results

# Module split (LF-B3): the check helpers live in the owner modules below.
# Imported at module bottom so the modules can import the public types kept
# in this file without an import cycle; every call site goes through the
# owner module object so monkeypatching the owner stays effective.
from parser import gcode_scan, hardware_checks, param_checks, project_checks  # noqa: E402,F401
