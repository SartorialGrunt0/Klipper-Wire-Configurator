"""Multi-file project validation helpers moved out of parser.validator
(LF-B3): include-cycle closure walking, project file ordering/selection,
cross-file duplicate-header reporting, and the cross-file probe-warning
cleanup owned by validate_project_configs.
"""

from __future__ import annotations

import glob
from collections.abc import Iterable, Iterator

from parser import hardware_checks
from parser.validator import ValidationError, ValidationResult, _basename
from parser.config_schema import get_section_def
from parser.config_parser import ConfigFile, ConfigSection

def _project_file_order(configs: dict[str, ConfigFile], main_file: str) -> list[str]:
    """Files in effective-merge order: deepest includes first, main LAST.

    Approximation of Klipper's linear parse (configfile.py _parse_config
    processes an [include] at its line position). KWC's parser does not keep
    include line numbers, so we assume the conventional layout — include
    directives at the top, own definitions below — which makes the including
    file's own content win over anything its includes define. The live
    Trident/voron configs all follow this layout (printer.cfg's
    [idle_timeout] overriding Hotkey.cfg's is exactly this precedence).
    Worst case (an [include] placed BELOW a duplicated section) the shadow
    is attributed to the wrong side; conventional layout makes that rare.
    """
    basename_map = {_basename(filename): filename for filename in configs}
    ordered: list[str] = []
    seen: set[str] = set()

    # Iterative post-order DFS (review fix 2026-09-26): the recursive
    # visit() raised RecursionError on a >1000-file include chain, the
    # same failure class as the cycle walk. Semantics unchanged: first-
    # visit wins, a file lands after everything it includes.
    stack: list[tuple[str, bool]] = [(main_file, False)]
    while stack:
        filename, expanded = stack.pop()
        if expanded:
            ordered.append(filename)
            continue
        if filename in seen:
            continue
        seen.add(filename)
        stack.append((filename, True))
        config = configs.get(filename)
        if config is not None:
            children = []
            for include_path in config.includes:
                target = (include_path if include_path in configs
                          else basename_map.get(_basename(include_path)))
                if target is not None:
                    children.append(target)
            # Reverse so the first include is popped first (visit order).
            stack.extend((c, False) for c in reversed(children))
    return ordered


def _find_main_project_file(configs: dict[str, ConfigFile]) -> str | None:
    if not configs:
        return None

    for filename in configs:
        if _basename(filename) == "printer.cfg":
            return filename

    max_includes = -1
    max_file: str | None = None
    for filename, config in configs.items():
        if len(config.includes) > max_includes:
            max_includes = len(config.includes)
            max_file = filename
    if max_file is not None:
        return max_file

    for filename, config in configs.items():
        if any(section.section_type == "mcu" and not section.section_name for section in config.sections):
            return filename

    return next(iter(configs))


def _get_active_project_files(configs: dict[str, ConfigFile]) -> set[str]:
    main_file = _find_main_project_file(configs)
    if main_file is None:
        return set()

    basename_map = {_basename(filename): filename for filename in configs}
    active_files = {main_file}
    pending = [main_file]

    while pending:
        filename = pending.pop()
        for include_path in configs[filename].includes:
            target = include_path if include_path in configs else basename_map.get(_basename(include_path))
            if target is None or target in active_files:
                continue
            active_files.add(target)
            pending.append(target)

    return active_files


def _active_include_lines(
    configs: dict[str, ConfigFile],
    active_files: set[str] | None = None,
) -> Iterator[tuple[str, int, str, str]]:
    """Yield (holder_file, line_number, full_header, spec) per ACTIVE include line.

    The ONE include-line scan (#96): the cycle builder, the single-source
    check, the missing-include scan and the self-include scan all consume
    this instead of each carrying its own copy of the filter law. The law:
    files outside `active_files` never contribute (None = every loaded
    file — Klipper only reads what printer.cfg transitively reaches),
    commented-out lines are inert (Klipper never reads them), and an empty
    or glob spec never participates — a glob names a pattern, not a file,
    and keying its literal '*.cfg' tail once made disjoint globs like
    'macros/*.cfg' + 'panels/*.cfg' look like twins (F14). Files yield in
    sorted order, lines in source order.
    """
    if active_files is None:
        active_files = set(configs)
    for filename in sorted(configs):
        if filename not in active_files:
            continue
        for section in configs[filename].sections:
            if section.section_type != "include" or section.is_commented_out:
                continue
            spec = section.section_name.strip()
            if not spec or glob.has_magic(spec):
                continue
            yield filename, section.line_number, section.full_header, spec


def _check_include_cycles(
    configs: dict[str, ConfigFile],
    active_files: set[str],
    include_lines: Iterable[tuple[str, int, str, str]] | None = None,
) -> list[tuple[str, ValidationError]]:
    """Find circular [include] graphs across the loaded project.

    Klipper loads includes recursively with NO visited-set guard
    (configfile.py resolves [include] by simply reading the target into the
    same parser), so a cycle never terminates and the printer cannot start.
    KWC refused only a file including ITSELF, at the AI op layer — the
    two-file cycle (A -> B -> A) staged clean through the write path and was
    invisible to the save gate (live text-protocol trace + REPL repro,
    Phase-5 parity sweep 2026-09-24).

    Edges come from the shared `_active_include_lines` scan (active-only,
    non-commented, non-glob — globs can never be edges, they name patterns);
    each spec resolves the way `_get_active_project_files` resolves, so the
    walk mirrors what Klipper would actually load. One error per cycle,
    anchored on the file + line that closes it. `include_lines` lets the
    orchestrator hand over ONE pre-walked scan instead of re-walking every
    section here (#96).
    """
    basename_map = {_basename(name): name for name in configs}
    # src -> [(dst, line_number, full_header, spec)]
    edges: dict[str, list[tuple[str, int, str, str]]] = {}
    lines = (_active_include_lines(configs, active_files)
             if include_lines is None else include_lines)
    for src, line_number, full_header, spec in lines:
        target = spec if spec in configs else basename_map.get(_basename(spec))
        if target is None:
            continue
        edges.setdefault(src, []).append(
            (target, line_number, full_header, spec))

    findings: list[tuple[str, ValidationError]] = []
    reported_cycles: set[frozenset[str]] = set()
    reported_edges: set[tuple[str, int]] = set()

    def _emit_cycle(chain: list[str], loop: list[str]) -> None:
        """Report the loop on EVERY include line that takes part in it.

        Each of those lines is a real defect and removing any one of them
        breaks the cycle, so anchoring only on the walk's back-edge would
        hide the other fixable lines — and would make the file that gets
        the finding depend on walk order. Self-includes (a one-file loop)
        are emitted per-file by validate_config instead, so they are
        skipped here to avoid reporting them twice.
        """
        key = frozenset(loop)
        if len(loop) < 2 or key in reported_cycles:
            return
        reported_cycles.add(key)
        message = (
            "Circular include: " + " -> ".join(chain) + ". Klipper loads "
            "includes recursively, so this loop never terminates and the "
            "printer will fail to start — remove one of these [include] "
            "lines."
        )
        for src, dst in zip(chain, chain[1:]):
            edge = next((e for e in edges.get(src, []) if e[0] == dst), None)
            if edge is None or (src, edge[1]) in reported_edges:
                continue
            _dst, line, header, _spec = edge
            reported_edges.add((src, line))
            findings.append((src, ValidationError(
                severity="error",
                section=header,
                param="",
                message=message,
                line_number=line,
                code="include_cycle",
            )))

    # Iterative three-colour DFS (review fix 2026-09-26): the recursive
    # walk had no memoization, so cost was exponential in duplicated
    # include edges (measured: 11.8s on a 22-file chain with each edge
    # doubled) and a deep chain (>1000 files) raised RecursionError out
    # of validation. A node fully explored BLACK can never lead to a
    # cycle that an earlier walk has not already reported, so it is
    # skipped; iteration moves the depth bound off the Python stack.
    WHITE, GRAY, BLACK = 0, 1, 2
    state: dict[str, int] = {}

    for start in sorted(active_files):
        if state.get(start, WHITE) == BLACK:
            continue
        stack: list[tuple[str, "object"]] = [(start, iter(edges.get(start, [])))]
        path: list[str] = [start]
        on_path: set[str] = {start}
        state[start] = GRAY
        while stack:
            node, it = stack[-1]
            edge = next(it, None)  # type: ignore[call-builtins]
            if edge is None:
                stack.pop()
                path.pop()
                on_path.discard(node)
                state[node] = BLACK
                continue
            target = edge[0]
            if target in on_path:
                loop = path[path.index(target):]
                _emit_cycle(loop + [target], loop)
                continue
            if state.get(target, WHITE) == BLACK:
                continue  # fully explored; its cycles are already reported
            stack.append((target, iter(edges.get(target, []))))
            path.append(target)
            on_path.add(target)
            state[target] = GRAY

    return findings


def _check_include_single_source(
    configs: dict[str, ConfigFile],
    active_files: set[str] | None = None,
    include_lines: Iterable[tuple[str, int, str, str]] | None = None,
) -> list[tuple[str, ValidationError]]:
    """Klipper would define every section of a doubly-included file twice -> startup fail.

    A basename appearing in 2+ ACTIVE include lines across files is an error
    (mirror of the UI re-home law). The lines come from the shared
    `_active_include_lines` scan (#96), so glob lines NEVER collide: a glob
    names a pattern, not a file, and keying its literal basename ('*.cfg')
    once made unrelated globs like 'macros/*.cfg' + 'panels/*.cfg' look like
    twins (F14). An include line only counts in the file it is written
    in; commented-out lines are inert. One finding per participating line,
    each anchored on ITS holder + line (a line-0 finding never renders in the
    editor gutter), and every message names all holders so the fix is obvious.
    A pure one-line self-include stays the per-file include_cycle check's
    job — that one already fires on a single occurrence, and double-reporting
    a one-file loop here would be noise. `include_lines` lets the
    orchestrator hand over the already-walked scan instead of a re-walk.
    """
    if active_files is None:
        active_files = set(configs)
    # basename -> [(holder_file, line_number, full_header)] over ACTIVE lines
    seen: dict[str, list[tuple[str, int, str]]] = {}
    lines = (_active_include_lines(configs, active_files)
             if include_lines is None else include_lines)
    for holder_file, line_number, full_header, spec in lines:
        seen.setdefault(_basename(spec), []).append(
            (holder_file, line_number, full_header))

    findings: list[tuple[str, ValidationError]] = []
    for base, occurrences in seen.items():
        if len(occurrences) < 2:
            continue
        holders = sorted({filename for filename, _line, _hdr in occurrences})
        if len(holders) > 1:
            lead = (f"'{base}' is included by {len(holders)} files "
                    f"({', '.join(holders)}).")
        else:
            lead = (f"'{base}' is included {len(occurrences)} times in "
                    f"{holders[0]}.")
        message = (
            lead + " Klipper loads it once per active [include] line and "
            "would define its sections twice, so the printer will fail to "
            "start — keep exactly one of these [include] lines (move the "
            "definitions to a separate file if both holders need them)."
        )
        for filename, line, header in occurrences:
            findings.append((filename, ValidationError(
                severity="error",
                section=header,
                param="",
                message=message,
                line_number=line,
                code="double_include",
            )))
    return findings


def _project_duplicate_message(sec_type: str, other_files: list[str]) -> str:
    # Cross-file duplication of a singleton section is INFO: Klipper merges
    # duplicate sections (RawConfigParser(strict=False), later file wins) and
    # never hard-fails. The finding's value is stating the precedence — which
    # definition wins — not alarm.
    message = f"Section [{sec_type}] is also defined in: {', '.join(other_files)}."
    message += " Klipper merges duplicate sections — the later definition"
    message += " takes precedence."
    return message


def _emit_project_duplicate(
    results: dict[str, ValidationResult],
    entries: list[tuple[str, ConfigSection]],
    duplicate_name: str | None = None,
) -> None:
    """Emit the info finding for every occurrence of a cross-file duplicate.

    Shared by the singleton-type pass and the exact-header pass; entries are
    (filename, section) pairs of the duplicated group. `duplicate_name`
    overrides the name in the message (singleton pass uses the section TYPE);
    by default each entry's own full_header is used.
    """
    files = {filename for filename, _ in entries}
    for filename, section in entries:
        other_files = sorted(files - {filename})
        name = duplicate_name if duplicate_name is not None else section.full_header
        message = _project_duplicate_message(name, other_files)
        hardware_checks.emit_error_once(results[filename], ValidationError(
            severity="info",
            section=section.full_header,
            param="",
            message=message,
            line_number=section.line_number,
            code="project_duplicate",
        ))


def _append_same_file_duplicate_headers(
    config: ConfigFile,
    result: ValidationResult,
    acknowledged_duplicate_types: set[str],
) -> None:
    # Same-file exact-header duplicates of MULTI-instance section types
    # (max_instances != 1), e.g. two [gcode_macro T3] in printer.cfg. The
    # count check in validate_config covers SINGLETON types only, and the
    # project pass in validate_project_configs groups by FILE so it stays
    # silent when every copy of a duplicated header lives in one file —
    # that gap is this pass. Klipper merges duplicate headers case-
    # insensitively (RawConfigParser strict=False, later definition wins)
    # and never hard-fails, so — like every other duplicate path — this is
    # INFO with code project_duplicate, suppressed by the per-type ack.
    header_sections: dict[str, list[ConfigSection]] = {}
    for section in config.sections:
        if section.section_type == "include" or section.is_commented_out:
            continue

        sec_def = get_section_def(section.section_type)
        if hardware_checks._is_suppressed_for_validation(section, sec_def.category if sec_def else None):
            continue
        if sec_def is not None and sec_def.max_instances == 1:
            # Singleton types are already counted per-file in validate_config.
            continue

        header_sections.setdefault(section.full_header.lower(), []).append(section)

    for sections in header_sections.values():
        if len(sections) <= 1:
            continue

        sec_type = sections[0].section_type
        if sec_type in acknowledged_duplicate_types:
            continue

        for section in sections:
            result.errors.append(ValidationError(
                severity="info",
                section=section.full_header,
                param="",
                message=(
                    f"Section [{section.full_header}] is defined multiple times in this"
                    " file. Klipper merges duplicate sections — the later"
                    " definition takes precedence."
                ),
                line_number=section.line_number,
                code="project_duplicate",
            ))


def _remove_false_single_file_probe_warnings(
    results: dict[str, ValidationResult],
    cross_file_warnings: list[tuple[str, ValidationError]],
) -> None:
    """Remove false 'requires [probe]' warnings that are resolved by cross-file probe detection.
    
    When [bed_mesh] is in one file and [probe] is in another, the single-file
    _check_dependencies function incorrectly shows "requires [probe] which is not defined."
    The cross-file check above already handles this correctly, so we remove the false warnings.
    """
    for filename, cfg in results.items():
        filtered_errors = []
        for error in cfg.errors:
            # If this is a "requires [probe]" warning for bed_mesh, keep it only if
            # there's also a cross-file warning for the same section (meaning no probe exists)
            if "requires [probe]" in error.message and error.section.startswith("bed_mesh"):
                # Check if there's a cross-file warning for this same section
                has_cross_file_warning = any(
                    w.section == error.section and "not defined" in w.message
                    for _, w in cross_file_warnings
                )
                if not has_cross_file_warning:
                    # Probe exists somewhere — this single-file warning is false
                    continue
            filtered_errors.append(error)
        cfg.errors = filtered_errors
