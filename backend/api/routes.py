"""API routes for Klipper Wire Configurator."""
from __future__ import annotations

from pathlib import Path
from typing import List

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import PlainTextResponse

from models.config_models import (
    AcknowledgementRemovalRequest,
    BulkWarningAcknowledgementRequest,
    ConfigUpdate,
    ExportRequest,
    GenerateRequest,
    ParamUpdate,
    ProjectValidationRequest,
    SectionUpdate,
    WarningAcknowledgementRequest,
)
from parser.config_parser import (
    ConfigFile,
    ConfigParam,
    ConfigSection,
    parse_config,
)
from parser.config_schema import (
    SECTION_DEFS,
    ParamType,
    get_all_section_types,
    get_section_def,
)
from parser.config_writer import smart_export
from parser.validator import validate_config, validate_project_configs
from services.board_detector import (
    BOARD_TYPE_DIRS,
    detect_board_from_config,
    fuzzy_match_examples,
    get_available_examples,
)
from services.gcode_registry import load_registry
from services.project_summary import build_project_summary
from services.warning_acknowledgments import (
    acknowledge_duplicate_section_type,
    acknowledge_warning_for_section,
    acknowledge_warning_identities,
    clear_all_acknowledgements,
    finding_identity,
    load_acknowledged_duplicate_section_types,
    load_acknowledged_warning_identities,
    load_acknowledged_warning_sections,
    remove_acknowledged_duplicate_section_type,
    remove_acknowledged_warning_identity,
    remove_acknowledged_warning_section,
)

router = APIRouter()


def _human_validation_dict(validation) -> dict:
    """D1 boundary (plan 2026-11-12 W4R, Cliff's dev-server audit):
    render-simulation WARNINGS/INFOS never appear in a human-facing
    validation response — the engine keeps computing them (shared
    surface stays simple; the tool path reports them via
    validate_macro/simulate_macro results). Sim ERRORS pass: a broken
    rendered command shape is a true defect of the text being saved.
    Implementation lives on ValidationResult.human_to_dict() so every
    surface (this API and the native boot-load path) filters
    identically and recomputes the counts post-filter."""
    return validation.human_to_dict()

# Projection of the generated G-code registry served to the editor for
# completion. Built once per process (load_registry is lru_cached, this just
# avoids re-trimming the dict per request).
_gcode_commands_payload: dict | None = None

# Hard-failover doc/config sources (installed Klipper repo when present,
# bundled copies otherwise) — shared with the MCP docs tools.
from klipper_paths import (  # noqa: E402
    CONFIG_EXAMPLES_DIR,
    KLIPPER_DOCS_DIR,
    KLIPPER_INSTALL_DIR,
    REFERENCE_DIR,
)


def _resolve_config_path(filename: str) -> Path | None:
    """Find a config file by name, searching type subdirectories first."""
    config_dir = CONFIG_EXAMPLES_DIR
    # Check subdirectories
    for subdir in BOARD_TYPE_DIRS:
        candidate = config_dir / subdir / filename
        if candidate.exists():
            return candidate
    # Fall back to flat root
    candidate = config_dir / filename
    if candidate.exists():
        return candidate
    return None


def _resolve_klipper_doc_path(filename: str) -> Path:
    if Path(filename).name != filename or not filename.endswith(".md"):
        raise HTTPException(status_code=400, detail="Invalid doc filename")

    doc_path = KLIPPER_DOCS_DIR / filename
    if not doc_path.exists() or not doc_path.is_file():
        raise HTTPException(status_code=404, detail=f"{filename} not found")

    return doc_path


# ── Import / Parse ──────────────────────────────────────────────


@router.post("/import")
async def import_config(file: UploadFile = File(...)):
    """Import and parse a .cfg file."""
    content = await file.read()
    text = content.decode("utf-8", errors="replace")
    # Strip any path prefix the browser may include (e.g. "config/printer.cfg" → "printer.cfg")
    filename = Path(file.filename or "printer.cfg").name or "printer.cfg"

    config = parse_config(text, filename)
    validation = validate_config(config)
    board_info = detect_board_from_config(config)

    return {
        "config": config.to_dict(),
        "validation": _human_validation_dict(validation),
        "board_info": board_info,
    }


@router.post("/import-project")
async def import_project(files: List[UploadFile] = File(...)):
    """Import multiple .cfg files as a project.

    Parses all files, detects the main config (printer.cfg or the file
    with the most [include] directives), and returns per-file results
    plus a project-level summary of MCUs found and include relationships.
    """
    configs = {}
    board_infos = {}

    for f in files:
        content = await f.read()
        text = content.decode("utf-8", errors="replace")
        # Strip any path prefix the browser may include (e.g. "config/printer.cfg" → "printer.cfg")
        filename = Path(f.filename or "unknown.cfg").name or "unknown.cfg"

        # Only process .cfg files
        if not filename.endswith(".cfg"):
            continue

        config = parse_config(text, filename)
        configs[filename] = config
        board_infos[filename] = detect_board_from_config(config)

    if not configs:
        raise HTTPException(status_code=400, detail="No .cfg files found in upload")

    validations = validate_project_configs(configs)
    results = {
        filename: {
            "config": config.to_dict(),
            "validation": _human_validation_dict(validations[filename]),
            "board_info": board_infos[filename],
        }
        for filename, config in configs.items()
    }

    project = build_project_summary(configs)

    return {
        "files": results,
        "project": project,
    }


@router.post("/parse")
async def parse_config_text(data: dict):
    """Parse config text directly."""
    text = data.get("text", "")
    filename = data.get("filename", "printer.cfg")
    config = parse_config(text, filename)
    validation = validate_config(config)
    return {
        "config": config.to_dict(),
        "validation": _human_validation_dict(validation),
    }


# ── Validate ────────────────────────────────────────────────────


@router.post("/validate")
async def validate_config_api(data: ConfigUpdate):
    """Validate a configuration."""
    config = _config_update_to_config_file(data)
    validation = validate_config(config, gcode_registry=data.gcode_registry)
    return _human_validation_dict(validation)


@router.post("/validate-project")
async def validate_project_api(data: ProjectValidationRequest):
    """Validate a multi-file configuration project."""
    configs = {}
    for config_data in data.config_files:
        config = _config_update_to_config_file(config_data)
        if config_data.raw_text:
            config.raw_text = config_data.raw_text
        configs[config_data.filename] = config

    validations = validate_project_configs(
        configs, gcode_registry=data.gcode_registry)
    return {
        "files": {
            filename: _human_validation_dict(validation)
            for filename, validation in validations.items()
        }
    }


@router.post("/warning-acknowledgements")
async def acknowledge_warning_api(data: WarningAcknowledgementRequest):
    """Persist a section whose unknown-section warning has been acknowledged."""
    section = ConfigSection(
        section_type=data.section.section_type,
        section_name=data.section.section_name,
        full_header=data.section.full_header,
        line_number=data.section.line_number,
        params=[
            ConfigParam(
                key=param.key,
                value=param.value,
                comment=param.comment,
                is_commented_out=param.is_commented_out,
                separator=param.separator,
            )
            for param in data.section.params
        ],
        header_comments=data.section.header_comments,
        trailing_comments=data.section.trailing_comments,
        is_commented_out=data.section.is_commented_out,
    )
    file_path = acknowledge_warning_for_section(section)
    return {"status": "acknowledged", "file": file_path}


@router.post("/warning-acknowledgements/duplicate")
async def acknowledge_duplicate_api(data: WarningAcknowledgementRequest):
    """Persist acknowledgment of a duplicate-section warning for a section type.

    Duplicate-section warnings are per section *type* (a singleton section
    repeated in one file or across included files), so the ack is keyed by
    ``section_type`` and suppresses the warning for every occurrence.
    """
    file_path = acknowledge_duplicate_section_type(data.section.section_type)
    return {
        "status": "acknowledged",
        "file": file_path,
        "section_type": data.section.section_type,
    }


@router.post("/warning-acknowledgements/bulk")
async def acknowledge_bulk_warnings_api(
    data: BulkWarningAcknowledgementRequest,
):
    """Bulk-acknowledge warning findings by stable identity (Phase 4 save gate).

    Each identity is ``file|code|section|param|extra`` — ``extra`` is
    DERIVED SERVER-SIDE (the include spec for missing includes; the command
    name for gcode registry findings, round-tripped from the finding's
    ``extra`` field; empty otherwise) so suppression and the ack store
    always agree. Warnings only: the validator never suppresses errors or
    info from this store. Idempotent; the frontend revalidates the project
    afterwards so the warning state clears.
    """
    if not data.identities:
        raise HTTPException(
            status_code=422, detail="No warning identities to acknowledge")
    identities = [
        finding_identity(item.file, item.code, item.section, item.param,
                         item.extra)
        for item in data.identities
    ]
    file_path = acknowledge_warning_identities(identities)
    return {
        "status": "acknowledged",
        "file": file_path,
        "count": len(identities),
    }


@router.get("/warning-acknowledgements")
async def list_warning_acknowledgements_api():
    """List every stored acknowledgement across the three ack stores.

    Feeds the Settings-menu Acknowledgements manager. Keys are returned
    verbatim so the DELETE endpoint can match them exactly: ``sections``
    are canonical snippets, ``duplicate_section_types`` are section types,
    ``identities`` are bulk finding identities (``file|code|section|param|
    extra``).
    """
    return {
        "sections": sorted(load_acknowledged_warning_sections()),
        "duplicate_section_types": sorted(
            load_acknowledged_duplicate_section_types()),
        "identities": sorted(load_acknowledged_warning_identities()),
    }


@router.delete("/warning-acknowledgements")
async def remove_warning_acknowledgement_api(
    data: AcknowledgementRemovalRequest,
):
    """Remove a single acknowledgement entry (exact key match per store).

    ``kind``: ``section`` | ``duplicate`` | ``identity``. 404 when no entry
    matches — the caller's view is stale and should refresh the list.
    """
    removers = {
        "section": remove_acknowledged_warning_section,
        "duplicate": remove_acknowledged_duplicate_section_type,
        "identity": remove_acknowledged_warning_identity,
    }
    remover = removers.get(data.kind)
    if remover is None:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown acknowledgement kind '{data.kind}'")
    removed = remover(data.key)
    if not removed:
        raise HTTPException(
            status_code=404, detail="Acknowledgement not found")
    return {"status": "deleted", "kind": data.kind, "removed": removed}


@router.delete("/warning-acknowledgements/all")
async def clear_all_warning_acknowledgements_api():
    """Clear every acknowledgement from all three stores (Clear all)."""
    counts = clear_all_acknowledgements()
    return {"status": "cleared", **counts}


# ── Export ──────────────────────────────────────────────────────


@router.post("/export")
async def export_config(data: ConfigUpdate):
    """Export configuration to .cfg text."""
    config = _config_update_to_config_file(data)
    if data.raw_text:
        config.raw_text = data.raw_text
    text = smart_export(config)
    return PlainTextResponse(content=text, media_type="text/plain")


@router.post("/export-project")
async def export_project(data: ExportRequest):
    """Export a full project as multiple .cfg files."""
    files = {}
    for cfg_data in data.project.config_files:
        config = _config_update_to_config_file(cfg_data)
        if cfg_data.raw_text:
            config.raw_text = cfg_data.raw_text
        files[cfg_data.filename] = smart_export(config)
    return {"files": files}


# ── Generate ────────────────────────────────────────────────────


@router.post("/generate")
async def generate_config(data: GenerateRequest):
    """Generate a new config from a template or blank."""
    if data.template:
        # Load from example
        config_path = _resolve_config_path(data.template)
        if not config_path:
            raise HTTPException(status_code=404, detail=f"Template '{data.template}' not found")
        text = config_path.read_text(encoding="utf-8", errors="replace")
        config = parse_config(text, "printer.cfg")
    else:
        # Generate blank with selected kinematics
        config = _generate_blank_config(data.kinematics)

    validation = validate_config(config)
    return {
        "config": config.to_dict(),
        "validation": _human_validation_dict(validation),
    }


# ── Examples ────────────────────────────────────────────────────


@router.get("/examples")
async def list_examples():
    """List all available example configurations."""
    examples = get_available_examples(REFERENCE_DIR)
    return {"examples": examples}


@router.get("/examples/search")
async def search_examples(q: str = ""):
    """Fuzzy search example configurations."""
    examples = get_available_examples(REFERENCE_DIR)
    if q:
        results = fuzzy_match_examples(q, examples)
    else:
        results = examples
    return {"results": results}


@router.get("/examples/{filename}")
async def get_example(filename: str):
    """Load a specific example config."""
    # Validate filename to prevent path traversal
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    config_path = _resolve_config_path(filename)
    if not config_path:
        raise HTTPException(status_code=404, detail="Example not found")
    text = config_path.read_text(encoding="utf-8", errors="replace")
    config = parse_config(text, filename)
    return {"config": config.to_dict(), "raw_text": text}


@router.get("/reference/config-reference")
async def get_config_reference():
    """Return the Klipper Config_Reference.md document.

    Which copy is served follows klipper_paths: the installed Klipper
    repo's docs when KWC runs alongside Klipper (version-matched to the
    user's firmware), else the bundled mirror. ``source`` labels which.
    """
    config_ref = KLIPPER_DOCS_DIR / "Config_Reference.md"
    if not config_ref.exists():
        raise HTTPException(status_code=404, detail="Config_Reference.md not found")
    return {
        "content": config_ref.read_text(encoding="utf-8", errors="replace"),
        "source": "installed" if KLIPPER_INSTALL_DIR is not None else "bundled",
    }


@router.get("/reference/klipper-docs/{filename}")
async def get_klipper_doc(filename: str):
    """Return a Klipper markdown document by filename, served from the
    resolved docset — the installed repo's docs when present, the bundled
    mirror otherwise (klipper_paths decides; same rule as config-reference).
    """
    doc_path = _resolve_klipper_doc_path(filename)
    return {
        "filename": doc_path.name,
        "content": doc_path.read_text(encoding="utf-8", errors="replace"),
    }


# ── Schema ──────────────────────────────────────────────────────


@router.get("/schema")
async def get_schema():
    """Get all available section schemas for the UI."""
    schemas = {}
    for sec_type, sec_def in SECTION_DEFS.items():
        schemas[sec_type] = {
            "section_type": sec_def.section_type,
            "display_name": sec_def.display_name,
            "category": sec_def.category,
            "component_group": sec_def.component_group,
            "is_named": sec_def.is_named,
            "description": sec_def.description,
            "max_instances": sec_def.max_instances,
            "requires": sec_def.requires,
            "params": [
                {
                    "name": p.name,
                    "type": p.param_type.value,
                    "required": p.required,
                    "default": p.default,
                    "description": p.description,
                    "enum_values": p.enum_values,
                    "unit": p.unit,
                }
                for p in sec_def.params
            ],
        }
    return {"schemas": schemas}


@router.get("/gcode-commands")
async def get_gcode_commands():
    """Command names + gating info from the generated registry.

    Same source the validator's unknown/conditional command scan uses, so the
    editor's completion can never suggest a command that then fails validation.
    Project-defined macros are layered per-project at validation time and are
    deliberately NOT included here — the client knows its own project's macros.
    """
    global _gcode_commands_payload
    if _gcode_commands_payload is None:
        registry = load_registry()
        commands = {}
        for name, entry in sorted(registry.get("commands", {}).items()):
            commands[name] = {
                "requires_sections": list(entry.get("requires_sections", [])),
                "requires_mode": entry.get("requires_mode"),
                "requires_flags": dict(entry.get("requires_flags", {}) or {}),
                "extra": entry.get("extra"),
                "simulated": bool(entry.get("simulated", False)),
            }
        _gcode_commands_payload = {
            "source_rev": registry.get("source_rev"),
            "commands": commands,
        }
    return _gcode_commands_payload


@router.get("/schema/{section_type}")
async def get_section_schema(section_type: str):
    """Get schema for a specific section type."""
    sec_def = get_section_def(section_type)
    if not sec_def:
        raise HTTPException(status_code=404, detail=f"Unknown section type: {section_type}")
    return {
        "section_type": sec_def.section_type,
        "display_name": sec_def.display_name,
        "category": sec_def.category,
        "component_group": sec_def.component_group,
        "is_named": sec_def.is_named,
        "description": sec_def.description,
        "params": [
            {
                "name": p.name,
                "type": p.param_type.value,
                "required": p.required,
                "default": p.default,
                "description": p.description,
                "enum_values": p.enum_values,
                "unit": p.unit,
            }
            for p in sec_def.params
        ],
    }


# ── Helpers ─────────────────────────────────────────────────────


def _match_sections_to_parsed(
    sections: list[ConfigSection], parsed: list[ConfigSection], *, skip_commented: bool = False,
):
    """Yield (submitted, original) pairs over one shared consumed-pool walk.

    Match by `full_header`, preferring an equal real line, and never handing
    two submitted sections the same text section. `skip_commented` keeps inert
    '#[x]' blocks out of the pool (line backfill must not anchor onto them);
    param reconciliation deliberately includes them — it copies LINES from
    key order, which is identical for a commented copy.
    """
    by_header: dict[str, list[ConfigSection]] = {}
    for sec in parsed:
        if skip_commented and sec.is_commented_out:
            continue
        by_header.setdefault(sec.full_header, []).append(sec)
    consumed: set[int] = set()
    for sec in sections:
        pool = [s for s in by_header.get(sec.full_header, []) if id(s) not in consumed]
        if not pool:
            continue
        original = next(
            (s for s in pool if sec.line_number and s.line_number == sec.line_number),
            pool[0],
        )
        consumed.add(id(original))
        yield sec, original


def _reconcile_param_lines(sections: list[ConfigSection], originals: list[ConfigSection]) -> None:
    """Restore param line numbers onto rebuilt sections from a fresh parse.

    ParamUpdate can carry line_number, but to_dict() never serialized the
    params' lines, so UI payloads arrive with 0 on every param. Section-level errors
    survive, but findings computed FROM a param's line — macro Jinja body
    offsets (param.line + body offset) above all — produce a confident but
    wrong line_number (offset-only), which the frontend treats as fresh and
    authoritative and paints on the wrong line. Re-match each rebuilt section
    to its original (by line number, falling back to header order) and copy
    param lines while the key order agrees; renamed/inserted params stay 0
    and the frontend heuristic re-resolves them as designed.
    """
    for sec, original in _match_sections_to_parsed(sections, originals):
        for param, orig_param in zip(sec.params, original.params):
            if param.key != orig_param.key:
                break
            param.line_number = orig_param.line_number


def _backfill_section_lines(sections: list[ConfigSection], parsed: list[ConfigSection]) -> None:
    """Give a line-0 section the header line its own TEXT proves.

    `_config_update_to_config_file` copies every submitted `line_number`
    verbatim, and `_reconcile_param_lines` restores PARAM lines only — so a
    section the graph editor added (line 0, because it was never in `raw_text`
    when the model was built) stayed at line 0 even after #74 put its header
    into the text. Every SECTION-anchored finding (`_check_missing_required_params`
    and friends) was then filed at line 0 and the editor could not anchor it.

    Pool discipline lives in `_match_sections_to_parsed` (shared with
    `_reconcile_param_lines`). Lines only, never content: a section that exists in the text but not in the
    submitted model stays absent, and a section whose header the text never
    carried KEEPS line 0 — the ApplyDialog/ExportDialog `line_number < 1`
    guards remain the honest floor for that case (Sir's call on #74: fix the
    add, do not paper over the line-0 sources).

    Matching follows `_reconcile_param_lines`' consumed-pool discipline — the
    shared `_match_sections_to_parsed` walk. COMMENTED headers never join the
    pool here (skip_commented): a '#[fan]' block is inert text, and an active
    line-0 section claiming its line would anchor a finding onto a line
    Klipper never loads.
    """
    for sec, original in _match_sections_to_parsed(sections, parsed, skip_commented=True):
        if not sec.line_number and original.line_number:
            sec.line_number = original.line_number


def _config_update_to_config_file(data: ConfigUpdate) -> ConfigFile:
    """Convert API model to parser model."""
    sections = []
    for sec_data in data.sections:
        params = [
            ConfigParam(
                key=p.key,
                value=p.value,
                is_commented_out=p.is_commented_out,
                comment=p.comment,
                separator=p.separator,
                line_number=p.line_number,
            )
            for p in sec_data.params
        ]
        section = ConfigSection(
            section_type=sec_data.section_type,
            section_name=sec_data.section_name,
            full_header=sec_data.full_header,
            line_number=sec_data.line_number,
            params=params,
            header_comments=sec_data.header_comments,
            trailing_comments=sec_data.trailing_comments,
            is_commented_out=sec_data.is_commented_out,
        )
        sections.append(section)

    # Parse-time fields do not survive the API model: to_dict() drops the
    # #*# SAVE_CONFIG tail and the params' line numbers (ParamUpdate's field
    # only rides for direct API callers; the UI's payloads get lines from the
    # rederive+reconcile below). Klipper
    # appends the autosave data into the loaded config (its values satisfy
    # required params), so dropping the tail made delta/vendor configs with
    # tail-only position_endstop/arm_length/delta_radius false-error
    # "Required parameter is missing". And param-anchored findings (macro
    # Jinja body offsets especially) collapse to a confident wrong line
    # when param lines are 0. Re-derive both from ONE fresh parse of the raw
    # text; params that only exist in the submitted model (graph-editor
    # additions) stay at line 0 so the frontend heuristic resolves them.
    rederived = parse_config(data.raw_text, data.filename) if data.raw_text else None
    if rederived is not None:
        _reconcile_param_lines(sections, rederived.sections)
        # #74: param lines are not enough — a line-0 section whose header IS in
        # the text takes that header's line, or section-anchored findings keep
        # landing where the editor can't anchor them.
        _backfill_section_lines(sections, rederived.sections)
    return ConfigFile(
        filename=data.filename,
        sections=sections,
        includes=data.includes,
        header_comments=data.header_comments,
        raw_text=data.raw_text or "",
        # unclosed_headers is a parse-time field that to_dict() doesn't
        # serialize, so re-derive it from the raw text when present — the
        # validation endpoints otherwise reconstruct the file without it and
        # the malformed-header check would silently never run.
        unclosed_headers=rederived.unclosed_headers if rederived else [],
        # same reconstruction trap: malformed_lines is parse-time raw-text
        # state that to_dict() drops — re-derive or the live editor never
        # sees the unindented-wrap error.
        malformed_lines=rederived.malformed_lines if rederived else [],
        save_config_start_line=rederived.save_config_start_line if rederived else 0,
        save_config_sections=rederived.save_config_sections if rederived else [],
    )


def _generate_blank_config(kinematics: str) -> ConfigFile:
    """Generate a minimal blank configuration."""
    sections = [
        ConfigSection(
            section_type="mcu",
            section_name="",
            full_header="mcu",
            params=[
                ConfigParam(key="serial", value="/dev/serial/by-id/usb-..."),
            ],
        ),
        ConfigSection(
            section_type="printer",
            section_name="",
            full_header="printer",
            params=[
                ConfigParam(key="kinematics", value=kinematics),
                ConfigParam(key="max_velocity", value="300"),
                ConfigParam(key="max_accel", value="3000"),
                ConfigParam(key="max_z_velocity", value="5"),
                ConfigParam(key="max_z_accel", value="100"),
            ],
        ),
    ]

    # Add appropriate steppers
    if kinematics in ("cartesian", "corexy", "corexz", "hybrid_corexy", "hybrid_corexz"):
        for axis in ["stepper_x", "stepper_y", "stepper_z"]:
            sections.append(ConfigSection(
                section_type=axis,
                section_name="",
                full_header=axis,
                params=[
                    ConfigParam(key="step_pin", value=""),
                    ConfigParam(key="dir_pin", value=""),
                    ConfigParam(key="enable_pin", value=""),
                    ConfigParam(key="microsteps", value="16"),
                    ConfigParam(key="rotation_distance", value="40"),
                    ConfigParam(key="endstop_pin", value=""),
                    ConfigParam(key="position_endstop", value="0"),
                    ConfigParam(key="position_max", value="200"),
                ],
            ))
    elif kinematics == "delta":
        for tower in ["stepper_a", "stepper_b", "stepper_c"]:
            sections.append(ConfigSection(
                section_type=tower,
                section_name="",
                full_header=tower,
                params=[
                    ConfigParam(key="step_pin", value=""),
                    ConfigParam(key="dir_pin", value=""),
                    ConfigParam(key="enable_pin", value=""),
                    ConfigParam(key="microsteps", value="16"),
                    ConfigParam(key="rotation_distance", value="40"),
                    ConfigParam(key="endstop_pin", value=""),
                    ConfigParam(key="position_endstop", value=""),
                ],
            ))

    # Add default extruder
    sections.append(ConfigSection(
        section_type="extruder",
        section_name="",
        full_header="extruder",
        params=[
            ConfigParam(key="step_pin", value=""),
            ConfigParam(key="dir_pin", value=""),
            ConfigParam(key="enable_pin", value=""),
            ConfigParam(key="microsteps", value="16"),
            ConfigParam(key="rotation_distance", value="33.500"),
            ConfigParam(key="nozzle_diameter", value="0.400"),
            ConfigParam(key="filament_diameter", value="1.750"),
            ConfigParam(key="heater_pin", value=""),
            ConfigParam(key="sensor_type", value="Generic 3950"),
            ConfigParam(key="sensor_pin", value=""),
            ConfigParam(key="control", value="pid"),
            ConfigParam(key="pid_Kp", value="22.2"),
            ConfigParam(key="pid_Ki", value="1.08"),
            ConfigParam(key="pid_Kd", value="114"),
            ConfigParam(key="min_temp", value="0"),
            ConfigParam(key="max_temp", value="250"),
        ],
    ))

    # Add heater bed
    sections.append(ConfigSection(
        section_type="heater_bed",
        section_name="",
        full_header="heater_bed",
        params=[
            ConfigParam(key="heater_pin", value=""),
            ConfigParam(key="sensor_type", value="Generic 3950"),
            ConfigParam(key="sensor_pin", value=""),
            ConfigParam(key="control", value="pid"),
            ConfigParam(key="pid_Kp", value="54.027"),
            ConfigParam(key="pid_Ki", value="0.770"),
            ConfigParam(key="pid_Kd", value="948.182"),
            ConfigParam(key="min_temp", value="0"),
            ConfigParam(key="max_temp", value="130"),
        ],
    ))

    return ConfigFile(
        filename="printer.cfg",
        sections=sections,
        header_comments=[
            "# Klipper Configuration",
            "# Generated by Klipper Wire Configurator",
        ],
    )
