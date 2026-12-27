"""G-code scanning and macro-template (Jinja) helpers moved out of
parser.validator (LF-B3): the registry command scan, macro rename/shadow
scan, and the Klipper-faithful Jinja compile/strip machinery.

Owned by these helpers: everything they need lives here; validator.py keeps
the validate_config / validate_project_configs orchestrators and calls these
through this module object so patches here stay live.
"""

from __future__ import annotations

import json
import logging
import re

import jinja2
from parser.validator import ValidationError, ValidationResult
from services.gcode_registry import (
    STATUS_CONDITIONAL_OUT,
    STATUS_UNKNOWN,
    STATUS_VALID,
    classify_command,
    is_traditional_gcode,
    is_valid_registration_name,
    load_registry as load_gcode_registry,
    scan_gcode_body,
)
from parser.config_schema import (
    ParamType,
    SECTION_DEFS,
)
from parser.config_parser import ConfigFile, ConfigSection
from functools import lru_cache

# Section types whose params are executed G-code (scanned for
# command-name validity against the G-code command registry). DERIVED
# from the schema registry instead of a hardcoded pair: any MULTI_LINE
# param whose name ends in 'gcode' is executed body text (gcode,
# runout_gcode, press_gcode, activate_gcode, on_error_gcode, ...) while
# identifier-shaped STRING params (gcode_id) never match. Live gap this
# closes (Sir 2026-09-19): hallucinated SET_LED_COLOR in [idle_timeout]
# gcode sailed through because only gcode_macro/delayed_gcode bodies
# were ever scanned. Seeded with the canonical macro types so the scan
# survives any schema-registry gap there.
def _derived_gcode_scan_params() -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = {
        'gcode_macro': {'gcode'},
        'delayed_gcode': {'gcode'},
    }
    for stype, sdef in SECTION_DEFS.items():
        for p in sdef.params:
            if p.name.endswith('gcode') \
                    and p.param_type == ParamType.MULTI_LINE:
                out.setdefault(stype, set()).add(p.name)
    return {k: frozenset(v) for k, v in out.items()}


_GCODE_SCAN_PARAMS = _derived_gcode_scan_params()


# Klipper's own macro template environment (klippy/extras/gcode_macro.py):
# custom single-brace variable delimiters. Parsing gcode bodies with the
# same engine flags unbalanced {% if %}/{% endif %}, {% for %}/{% endfor %},
# {% raw %}/{% endraw %}, and other template syntax errors exactly as Klippy
# would when loading the macro.
_MACRO_JINJA_ENV = jinja2.Environment("{%", "%}", "{", "}")


# Section types whose bodies are Jinja templates evaluated by Klipper. The
# gcode family stores the body in 'gcode'; display_template / display_data
# store it in 'text' and load it through the same gcode_macro.load_template
# machinery (klippy/extras/display/display.py DisplayTemplate.__init__ /
# DisplayGroup.__init__), so both are validated with the identical env.
_MACRO_TEMPLATE_SECTIONS = frozenset({"gcode_macro", "delayed_gcode"})


_DISPLAY_TEMPLATE_SECTIONS = frozenset({"display_template", "display_data"})


_TEMPLATE_SECTION_BODIES = {
    **{sec: "gcode" for sec in _MACRO_TEMPLATE_SECTIONS},
    **{sec: "text" for sec in _DISPLAY_TEMPLATE_SECTIONS},
}


# Compile results are cached by comment-stripped body: project validation runs
# on every load (and per file), so a config with many macros spends most of its
# startup time re-parsing the same template text. Line numbers returned are
# body-relative and re-based at call time, so cached entries are safe to reuse
# across sections/files. Bounded to keep memory in check.
@lru_cache(maxsize=2048)
def _compile_macro_template(body: str) -> tuple[str, int] | None:
    """Compile a stripped gcode body as Klipper Jinja.

    Returns None when the template is valid, or (message, body_lineno) on a
    TemplateSyntaxError. body_lineno is 1-indexed within the gcode body.
    """
    # A body with no '{' at all is plain text — jinja2 can never raise on it.
    # ~half of real-world macros are plain G-code, so skip the compile entirely
    # (behavior-identical: from_string on text-only templates always succeeds).
    if "{" not in body:
        return None
    try:
        _MACRO_JINJA_ENV.from_string(body)
        return None
    except jinja2.exceptions.TemplateSyntaxError as exc:
        # str(None) renders "None" — same output the caller's f-string produced.
        return (str(exc.message), exc.lineno)


def _strip_inline_comments(body: str) -> str:
    """Mirror Klipper's config parsing before templates reach jinja2.

    Two passes, matching how Klippy actually reads a config:
    1. klippy/configfile.py _parse_config strips from the first '#' on every
       line unconditionally (community macros write '#' as \\x23 inside jinja
       strings to survive this, e.g. sample-macros.cfg M117).
    2. configparser inline_comment_prefixes=(';', '#') strips ';' only when
       preceded by whitespace or at line start — so 'split(\\';\\', 1)' inside
       a jinja expression is preserved while 'G28 ; home' is not.
    """
    stripped_lines = []
    for line in body.split("\n"):
        hash_pos = line.find("#")
        if hash_pos >= 0:
            line = line[:hash_pos]
        semi_match = re.search(r"(?:^|\s);", line)
        if semi_match:
            line = line[: semi_match.start() + 1]
        stripped_lines.append(line)
    return "\n".join(stripped_lines)


def _validate_macro_jinja(section: ConfigSection, result: ValidationResult) -> None:
    """Validate a Jinja-template body (gcode_macro / delayed_gcode /
    display_template / display_data) as a Klipper Jinja template.

    Catches structural template errors (dropped {% endif %}, unbalanced
    {% for %}/{% endfor %}, malformed blocks) that a plain config parser
    cannot see because the body is opaque text to it. Uses the same
    jinja2 environment Klipper builds for macros, so valid Klipper
    single-brace syntax ({printer.x}) is accepted. The body param is 'gcode'
    for the gcode family and 'text' for the display family.
    """
    body_param = _TEMPLATE_SECTION_BODIES[section.section_type]
    gcode_param = section.get_param(body_param)
    if gcode_param is None:
        return
    body = gcode_param.value
    if not body.strip():
        return
    # Klipper strips inline #/; comments from every config line before
    # the body is templated; do the same so community comment styles do
    # not false-positive.
    outcome = _compile_macro_template(_strip_inline_comments(body))
    if outcome is None:
        return
    message, body_lineno = outcome
    # body_lineno is 1-indexed within the body, which starts on the
    # line after the body key ('gcode:' / 'text:').
    # Code only for the dropped-closer case: it's the class the AI repair
    # loop derives a prescriptive "append {% endX %}" fix from. Other
    # template errors (bad expression, stray brace) get no code.
    label = "macro" if section.section_type in _MACRO_TEMPLATE_SECTIONS else "display template"
    result.errors.append(ValidationError(
        severity="error",
        section=section.full_header,
        param=body_param,
        message=f"Jinja template error in {label}: {message}",
        line_number=gcode_param.line_number + body_lineno,
        code="macro_jinja_unterminated" if "Unexpected end of template" in message else "",
    ))


def _simulate_macro_render(section: ConfigSection, result: ValidationResult) -> None:
    """W2 render-simulation pass (parser/macro_render.py): render the body
    with the section's DECLARED state (params_* defaults ride every
    Klipper invocation; no single invocation is claimed) and validate the
    RENDERED commands.

    Catches what both compile-time layers provably cannot: Jinja that
    compiles fine but EXPANDS to garbage — the field repro
    ``SET_LED ... RED={params.red}`` rendering ``RED=`` (Klipper:
    'unable to parse') is a deterministic error here, while reads of
    UNDECLARED params are param-dependent info (3.1) and unknown
    printer-state values stay info (the simulation never claims to know
    runtime values). Findings rebase body-relative lines onto the gcode
    param line, same convention as _validate_macro_jinja. Runs only with
    the registry gate on (gcode_registry=True): the command verdicts are
    registry-driven, and the flag doubles as the documented vacuity lever.
    """
    from parser.macro_render import simulate_macro

    body_param = _TEMPLATE_SECTION_BODIES[section.section_type]
    gcode_param = section.get_param(body_param)
    if gcode_param is None or not gcode_param.value.strip():
        return
    params = {
        param.key[len("params_"):].lower(): param.value
        for param in section.params
        if param.key.startswith("params_") and not param.is_commented_out
    }
    # The macro's own variable_* entries are template context on every
    # invocation (gcode_macro.py cmd(): kwparams = dict(self.variables))
    # — omitting them false-flags the canonical variable-based toggle.
    variables = {
        param.key[len("variable_"):]: param.value
        for param in section.params
        if param.key.lower().startswith("variable_")
        and not param.is_commented_out
    }
    simulation = None
    try:
        simulation = simulate_macro(gcode_param.value,
                                    declared_defaults=params,
                                    variables=variables)
    except Exception:  # noqa: BLE001 — round-2 D7
        # Belt-and-braces: the engine contains its own render failures,
        # but a future non-Exception path (or a bug in splicing/alias/
        # shape helpers) must never take down validation of every other
        # section. Loud, never silent.
        logging.getLogger(__name__).warning(
            "render simulation crashed for %s — section skipped",
            section.full_header, exc_info=True)
    if simulation is None:
        return
    for finding in simulation.findings:
        # The body value carries a leading newline (everything after
        # 'gcode:'), so value line 1 is the remainder of the key line:
        # file line = key line + value line - 1.
        result.errors.append(ValidationError(
            severity=finding.severity,
            section=section.full_header,
            param=body_param,
            message=finding.message,
            line_number=(gcode_param.line_number + finding.source_line - 1
                         if finding.source_line else gcode_param.line_number),
            code=finding.code,
        ))


def _scan_file_gcode_commands(
    config: ConfigFile, context, *, enabled: bool = True,
) -> list[ValidationError]:
    """Registry findings for one file's executed-gcode bodies.

    Warning tier ONLY (never error): an unknown name may be a third-party
    plugin extra the stock extractor can't see; false-ERRORs that block
    saves violate the validator's trust contract. Acks flow through the
    standard identity store like any other warning.

    `context` is a ProjectGcodeContext: file-local when validating a single
    file, whole-project when called from validate_project_configs (cross-
    file macro calls are legal — Klipper loads includes into one namespace).

    `enabled=False` (AI-loop consumers) returns nothing: command-name
    findings stay out of the chat retry loop until the edit-tools branch
    wires them deliberately.
    """
    findings: list[ValidationError] = []
    if not enabled:
        return findings
    bodies = [
        (section, pname, section.get_param(pname))
        for section in config.sections
        if not section.is_commented_out
        for pname in _GCODE_SCAN_PARAMS.get(section.section_type, ())
    ]
    if not bodies:
        return findings
    try:
        # Registry artifact missing/corrupt must never crash validation —
        # the scan silently no-ops (run scripts/generate-gcode-registry.py).
        scanned = [
            (section, pname, base, list(scan_gcode_body(gp.value, context)))
            for section, pname, gp in bodies
            if gp is not None and not gp.is_commented_out and gp.value.strip()
            for base in (gp.line_number - 1,)
        ]
    except (FileNotFoundError, json.JSONDecodeError):
        # Expected, benign case: the generated artifact is missing or
        # corrupt. Quiet by design (a per-file traceback per validation run
        # on artifact-less machines is noise); fix is running
        # scripts/generate-gcode-registry.py.
        return findings
    except Exception:  # pragma: no cover - defensive
        # Swallowed (a broken registry must never take validation down) but
        # LOGGED with traceback: silently losing the feature is bad, but
        # silently losing it for a reason nobody can diagnose is worse.
        logging.getLogger(__name__).warning(
            "gcode registry scan failed; findings for this file skipped",
            exc_info=True)
        return findings
    for section, pname, base, problems in scanned:
        for rel_line, verdict in problems:
            if verdict.status == STATUS_CONDITIONAL_OUT:
                wanted = ", ".join(f"[{s}]" for s in verdict.required_sections)
                if verdict.requires_flags:
                    # Flag-gated: the section can exist and the command
                    # still not register (force_move.py:42-57).
                    opts = ", ".join(
                        f"{f.split('.', 1)[1]}: true"
                        for f in verdict.requires_flags)
                    message = (
                        f"'{verdict.name}' needs {wanted} with {opts} set "
                        "in the configuration — it will error at runtime "
                        "without it."
                    )
                else:
                    message = (
                        f"'{verdict.name}' needs a {wanted} section in the "
                        "configuration — it will error at runtime without one."
                    )
                code = "gcode_command_section_missing"
            else:
                if verdict.suggestions:
                    hint = ", ".join(verdict.suggestions)
                    message = (
                        f"'{verdict.name}' is not a Klipper command. "
                        f"Did you mean: {hint}?"
                    )
                else:
                    message = (
                        f"'{verdict.name}' is not a Klipper command "
                        "(not defined by any stock module or by a "
                        "[gcode_macro] in this configuration)."
                    )
                code = "unknown_gcode_command"
            findings.append(ValidationError(
                severity="warning",
                section=section.full_header,
                param=pname,
                message=message,
                line_number=base + rel_line,
                code=code,
                # ack granularity: one ack per command, not per macro body
                extra=verdict.name,
            ))
    return findings


def _scan_gcode_macro_renames(
    config: ConfigFile, context, *, enabled: bool = True,
) -> list[ValidationError]:
    """rename_existing / command-registration semantics per [gcode_macro].

    Klipper registration rules (fixture-proven + source-simulated
    2026-09-25, gcode_macro.py:136-171 + gcode.py:133-152):
      * option ABSENT and the macro name is a registered stock command
        whose gates are present -> register_command collision at LOAD:
        "gcode command X already registered" (the reported restart error).
      * option PRESENT (including empty — Klipper's branch is `is not
        None`) -> rename path: the alias must currently be registered
        ("Existing command 'X' not found in gcode_macro rename"), the
        traditional/non-traditional types must match ("rename of different
        types"), and the target must be a name register_command accepts
        ("Can't register ... invalid name").
    Warning tier by the registry trust contract: a plugin extra can
    register/rename names the stock artifact can't see. An alias unknown
    to the registry is therefore SILENT (may be a plugin command); a
    gated-out alias warns (gates cover plugin sections too — the stock
    command genuinely isn't registered when its section is absent).
    `context` is file-local or whole-project like the body scan; gate
    satisfaction resolves project-wide (one namespace at load).
    """
    findings: list[ValidationError] = []
    if not enabled:
        return findings
    try:
        registry = load_gcode_registry()
    except (FileNotFoundError, json.JSONDecodeError):
        return findings  # artifact missing/corrupt: scan no-ops (same policy as body scan)
    except Exception:  # pragma: no cover - defensive
        logging.getLogger(__name__).warning(
            "gcode registry load failed; rename scan skipped", exc_info=True)
        return findings

    # Merge first: duplicate [gcode_macro X] headers are ONE section in
    # Klipper (RawConfigParser strict=False, per-option union, last
    # definition wins). Walk unique aliases, anchored at the last
    # occurrence, with the last rename_existing seen for that alias.
    merged: dict[str, tuple] = {}  # alias -> (section, param|None)
    for section in config.sections:
        if section.section_type != "gcode_macro" or section.is_commented_out:
            continue
        alias = section.section_name.strip().upper()
        if not alias:
            continue
        params = [p for p in section.get_all_param("rename_existing")
                  if not p.is_commented_out]
        param = params[-1] if params else None
        prev_param = merged[alias][1] if alias in merged else None
        merged[alias] = (section, param if param is not None else prev_param)

    for alias, (section, param) in merged.items():
        verdict = classify_command(alias, context, registry)
        known = verdict.status != STATUS_UNKNOWN

        if param is None:
            # shadow case: stock command + gate satisfied + no rename ->
            # hard collision at load. Gated-out alias = legal plain
            # macro; user_macro source = the macro itself, not a shadow.
            if (known and verdict.status == STATUS_VALID
                    and verdict.source == "registry"):
                findings.append(ValidationError(
                    severity="error",
                    section=section.full_header,
                    param="",
                    message=(
                        f"'{alias}' is a registered Klipper command — a "
                        "[gcode_macro] of the same name without "
                        "rename_existing will fail the restart with "
                        f"'gcode command {alias} already registered'. Add "
                        f"rename_existing: _{alias} (or another name) to "
                        "wrap the original."
                    ),
                    line_number=section.line_number,
                    code="rename_existing_invalid",
                    extra=alias,
                ))
            continue

        target = param.value
        # option present (even empty): Klipper's rename branch. Order
        # mirrors gcode_macro.py: type check at LOAD (:137-141), then
        # connect-stage alias lookup (:164-166), then the target name
        # check inside register_command (:145-149). Traditional targets
        # skip the name check (gcode.py:145 guards it on non-traditional).
        if is_traditional_gcode(alias) != is_traditional_gcode(target):
            findings.append(ValidationError(
                severity="error",
                section=section.full_header,
                param="rename_existing",
                message=(
                    f"G-Code macro rename of different types ('{alias}' vs "
                    f"'{target}') — Klipper refuses it at startup. "
                    "Traditional (G/M + number) and named commands cannot "
                    "be renamed onto each other."
                ),
                line_number=param.line_number,
                code="rename_existing_invalid",
                extra=alias,
            ))
            continue
        if not known:
            continue  # alias unknown -> may be a plugin command; silent
        if verdict.status == STATUS_CONDITIONAL_OUT:
            findings.append(ValidationError(
                severity="warning",
                section=section.full_header,
                param="rename_existing",
                message=(
                    f"'{alias}' is not registered in this configuration "
                    f"(needs {', '.join(f'[{s}]' for s in verdict.required_sections)}) "
                    "— renaming it fails startup with \"Existing command "
                    f"'{alias}' not found in gcode_macro rename\"."
                ),
                line_number=param.line_number,
                code="rename_existing_invalid",
                extra=alias,
            ))
            continue
        if not is_traditional_gcode(target) and not is_valid_registration_name(target):
            shown = " ".join(target.split()) or "(empty)"
            findings.append(ValidationError(
                severity="error",
                section=section.full_header,
                param="rename_existing",
                message=(
                    f"rename_existing '{shown}' is an invalid command name "
                    "— Klipper rejects it at startup (\"Can't register "
                    "...\\\"). If the value wrapped to the next line, "
                    "indent it or keep it on the 'rename_existing:' line."
                ),
                line_number=param.line_number,
                code="rename_existing_invalid",
                extra=alias,
            ))
            continue
        if target == alias and verdict.source == "registry":
            # Self-collision (gcode_macro.py:161-169): connect removes the
            # builtin, re-registers IT under rename_existing == alias, then
            # the macro's own registration collides — "gcode command X
            # already registered" (gcode.py:142), the user-reported failure.
            suggest = f"{alias}.1" if is_traditional_gcode(alias) else f"_{alias}"
            findings.append(ValidationError(
                severity="error",
                section=section.full_header,
                param="rename_existing",
                message=(
                    f"rename_existing '{target}' is the same command the "
                    "macro replaces — Klipper moves the builtin to "
                    f"'{alias}', then the macro fails to register with "
                    f"'gcode command {alias} already registered'. Rename "
                    f"the original to something else, e.g. "
                    f"rename_existing: {suggest}."
                ),
                line_number=param.line_number,
                code="rename_existing_invalid",
                extra=alias,
            ))
            continue
    return findings
