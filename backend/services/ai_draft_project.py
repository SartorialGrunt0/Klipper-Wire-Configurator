"""Mechanical project-state ops for tool-mediated config editing (Phase 0).

A :class:`ProjectState` is a disposable, text-level working copy of the
user's config project (seeded from the request's ``contextFiles`` — the
app's live working state; there is NO per-conversation draft store, Sir's
decision 2026-09-12). The typed write ops of ``config_edit``/
``config_write`` are implemented here as deterministic text surgery:

- every op applies to raw file text (byte-stable for untouched lines —
  comments, blank lines, and formatting survive untouched by construction),
- the merged state is re-parsed and validated with the real validator,
- the delta-vs-baseline gate (message-free keys,
  ``ai_draft_validation.collect_new_validation_errors``) decides
  ``applied`` vs ``error``; warnings and retry-exempt codes ride along as
  non-blocking advisories.

Error results never raise: ops return structured ``{'status': 'error',
'error': ..., ...}`` dicts so the tool loop can hand them to the model as
tool results (kickback). ``patch_section`` anchor misses return the CURRENT
section text so the model can re-quote exactly (Claude Code edit-tool
pattern).
"""
from __future__ import annotations

import difflib
import logging
from functools import lru_cache
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from parser.config_parser import SAVE_CONFIG_BANNER_RE, parse_config
from parser.config_schema import get_all_section_types, get_section_def
from parser.macro_render import is_sim_advisory
from parser.validator import validate_project_configs

from services.draft_ops import DraftOpsMixin
from services.ai_draft_validation import (
    collect_new_validation_errors,
    is_retry_exempt,
)

RE_SECTION_HEADER = re.compile(r'^\[([^\]]+)\]\s*$')
# Parser-aligned header predicate (round-1 review 2026-10-25, L3): BOTH
# parsers that matter split the file on an INDENTED header line and on a
# header with a trailing comment — KWC's config_parser matches
# SECTION_RE against line.strip() with an optional trailing comment, and
# klippy's own reader strips '#' before matching RawConfigParser.SECTCRE,
# which itself allows leading whitespace. RE_SECTION Header anchors ']'
# to EOL against the RAW line, so '  [foo]' and '[foo] # note' slipped
# past every body guard while the parsers still split there (silent
# section duplication). Body guards use THIS predicate; RE_SECTION_HEADER
# stays for _find_section placement scans, which walk real committed
# files and must keep column-0 semantics.
RE_HEADER_LINE = re.compile(r'^\s*\[([^\]]+)\]\s*(?:#.*)?$')
# Param line inside a section body: key, separator (: or =). Mirrors the
# parser's param shape (column-indented).
RE_PARAM_LINE = re.compile(r'^(\s*)([A-Za-z_][A-Za-z0-9_.\-]*)\s*([:=])(.*)$')
# Commented-out param: '#'-prefixed key line (parser records these as
# is_commented_out params; the plain param regex never matches them).
RE_COMMENTED_PARAM_LINE = re.compile(r'^(\s*)#+\s*([A-Za-z_][A-Za-z0-9_.\-]*)\s*([:=])(.*)$')
# Include line, tolerating the trailing-comment shape KAMP writes:
# '[include ./KAMP/x.cfg]   # Include to enable ...'. RE_SECTION_HEADER
# anchors ']' to EOL, so with a trailing comment the line looked like
# "no include lines" and every include op failed even with the exact
# path (live KAMP trace 2026-09-20, round 2: model fell back to
# patch_section with an empty section and reported it impossible).
RE_INCLUDE_LINE = re.compile(r'^\s*\[include\s+([^\]]+)\]\s*(?:#.*)?$')


def _split_lines(text: str) -> list[str]:
    return text.split('\n')


def _save_config_start(lines: list[str]) -> int:
    """Index of the SAVE_CONFIG banner line, else len(lines).

    Mirrors config_parser._parse_save_config_sections (same regex, same
    semantics): from the '#*# <...SAVE_CONFIG...>' banner on, the file
    belongs to Klipper — it rewrites that block on every SAVE_CONFIG and
    the banner literally says DO NOT EDIT THIS BLOCK OR BELOW. No real
    section may own, span, or be inserted below this line.
    """
    for i, line in enumerate(lines):
        if SAVE_CONFIG_BANNER_RE.match(line.strip()):
            return i
    return len(lines)


def _insert_above_save_config(text: str, block_lines: list[str]) -> str:
    """Insert a section block (header + body lines) above the SAVE_CONFIG
    tail — at EOF when there is no tail. Every original line stays
    byte-identical; only the insertion point moves. (Dogfood
    2026-09-17: add_section/add_include appended at EOF, landing new
    sections BELOW the banner on SAVE_CONFIG'd printer.cfgs, where the
    next SAVE_CONFIG destroys them and the bare header breaks the
    '#*#' block parse.)"""
    if not text.strip():
        return '\n'.join(block_lines) + '\n'
    lines = _split_lines(text)
    banner = _save_config_start(lines)
    lines[banner:banner] = ['', *block_lines, '']
    return '\n'.join(lines)


def _find_section(lines: list[str], header: str) -> tuple[int, int] | None:
    """Return (header_index, body_end_index) for the first section whose
    header matches exactly, else None. body_end excludes the next header
    but includes trailing comments/blank lines owned by the section.

    Bounded by the SAVE_CONFIG banner: '#*# [probe]' lines never match
    RE_SECTION_HEADER, so an unbounded scan made the LAST real section
    own the whole tail — replace_section/delete_section on it rewrote or
    deleted the auto-generated block (same bug family as add-at-EOF)."""
    header_index = -1
    for i, line in enumerate(lines):
        match = RE_SECTION_HEADER.match(line)
        if match and match.group(1).strip() == header:
            header_index = i
            break
    if header_index == -1:
        return None
    end = _save_config_start(lines)
    for scan in range(header_index + 1, end):
        if RE_SECTION_HEADER.match(lines[scan]):
            end = scan
            break
    return header_index, end


def _include_lines(lines: list[str]) -> list[tuple[int, str]]:
    """(index, path) for every ACTIVE '[include <path>]' line in a file,
    including the trailing-comment shape KAMP writes."""
    out = []
    for idx, line in enumerate(lines):
        match = RE_INCLUDE_LINE.match(line)
        if match:
            out.append((idx, match.group(1).strip()))
    return out


def _include_resolves_to(path: str, includer: str, created: str) -> bool:
    """Does the include spec `path` written in `includer` target the
    project-relative file `created`? Klipper resolves includes relative
    to the INCLUDING file's directory (klippy/configfile.py:
    include_glob = os.path.join(os.path.dirname(source_filename),
    include_spec)), so a bare '[include macros.cfg]' inside sub/a.cfg
    points at sub/macros.cfg — NOT the root macros.cfg (round-6 R6-B2:
    the old raw-text comparison answered 'already present' for the
    wrong file, and folded './' on the include side only, R6-B1).
    PurePosixPath folds '.' segments on both sides as a side effect."""
    resolved = PurePosixPath(PurePosixPath(includer).parent, path)
    return str(resolved) == str(PurePosixPath(created))


def _missing_section_hint(files: "dict[str, str]", header: str,
                          filename: str) -> str:
    """Suffix for 'Section not found' errors: if the section exists in
    ANOTHER project file, name it. Wrong-file calls are the common cause
    in multi-file projects, and bare 'read the file first' sends models
    re-reading the SAME file — a dead loop that ends in 'the tool
    cannot do this' (live traces 2026-09-20). Resolution-aware
    (2026-09-27): a bare 'HOME' finds '[gcode_macro HOME]' in another
    file too, naming the FULL header the model should pass."""
    for other in sorted(files):
        if other == filename:
            continue
        other_lines = _split_lines(files[other])
        if _find_section(other_lines, header):
            return f" It exists in {other} — pass file='{other}'."
        resolved = _resolve_section_ref(header, other_lines)
        if resolved != header:
            return (f" It exists in {other} as '[{resolved}]' — pass "
                    f"file='{other}', section='{resolved}'.")
    return ''


def _header_name_part(header: str) -> str:
    """The instance-name part of a header: after the first space for
    family headers ('gcode_macro Level_Bed' -> 'Level_Bed'), else the
    header itself."""
    return header.split(' ', 1)[1] if ' ' in header else header


def _section_exists_in_project(files: "dict[str, str]", header: str) -> bool:
    """True when any project file already contains a section header equal
    to ``header`` (case-insensitively).

    Used by the add_section type gate: a section the project ALREADY uses
    (a plugin/custom construct) is never the unknown-type bug, so naming it
    stays legal. Only a brand-new unrecognized token is refused.
    """
    wanted = header.casefold()
    for text in files.values():
        for line in _split_lines(text):
            match = RE_SECTION_HEADER.match(line)
            if match and match.group(1).strip().casefold() == wanted:
                return True
    return False


@lru_cache(maxsize=1)
def _bundled_extras_tokens() -> frozenset[str]:
    """Type tokens Klipper can load that the curated schema may not list.

    klippy resolves a section's type token to the module FILENAME
    ``extras/<token>.py``; the bundled reference snapshot (reference/klipper)
    is exactly the firmware KWC's docs ship against. The curated schema is a
    hand-maintained subset, so a token with a module file here is loadable
    even when the schema misses it (sht3x, aht10, print_stats, ...).
    Package markers (``__init__``) are excluded: klippy never resolves a
    section type to one, and a section named after it would be nonsense on
    a printer. Cached per process; a missing snapshot yields the empty set
    (gate degrades to the schema-only behavior it shipped with).
    """
    extras = Path(__file__).resolve().parent.parent.parent \
        / 'reference' / 'klipper' / 'klippy' / 'extras'
    try:
        return frozenset(p.stem for p in extras.glob('*.py')
                         if not p.stem.startswith('__'))
    except OSError:
        return frozenset()


def _section_token_is_loadable(token: str) -> bool:
    """True if the token names a real module file in the bundled reference.

    Strict name check: only a bare lowercase module-name token can match, so
    a traversal-shaped or odd-character token is refused without touching the
    filesystem with it.
    """
    if not token.isidentifier() or token.lower() != token:
        return False
    return token in _bundled_extras_tokens()


def _unknown_section_type_error(token: str) -> str:
    """Model-facing refusal for a NEW section whose TYPE token is not a
    known Klipper section type (bug 2026-10-07: an op created
    ``[bed_mesh_calibrate]`` — a gcode COMMAND name used as a header).

    Klipper resolves a section's type token to a module FILENAME
    (``extras/<token>.py``), so a bare unrecognized token can never load.
    Offers the closest known types so the model can self-correct. The
    known-type set is the validator's own (``parser.config_schema``) — not
    a parallel list.
    """
    close = difflib.get_close_matches(token, get_all_section_types(), n=3)
    # Prefer a known type that is a PREFIX of the bogus token: a gcode
    # COMMAND built on a real section name ('bed_mesh_calibrate' ->
    # 'bed_mesh') is the common shape, and difflib's length-shaped ranking
    # would otherwise lead with the wrong hint ('delta_calibrate').
    prefix = sorted((t for t in get_all_section_types()
                     if t != token and token.startswith(t)),
                    key=len, reverse=True)[:3]
    if prefix:
        close = prefix + [c for c in close if c not in prefix]
    close = close[:3]
    hint = (f" Closest known section types: {', '.join(close)}."
            if close else "")
    suggest = (f" If you meant the [{close[0]}] section, retry with that "
               f"header." if close else "")
    return (
        f"Section type '{token}' is not a known section type and no section "
        f"named '{token}' exists in the project — Klipper resolves a "
        f"section's type token to a module file (extras/{token}.py), so "
        f"this would create a section the config cannot load.{hint}"
        f"{suggest} If '{token}' is a macro command, write it as a "
        f"'[gcode_macro {token}]' section instead. A custom/plugin section "
        f"is only legal here when the project already uses it."
    )


def _resolve_file_ref(requested: str, files: "dict[str, str]") -> str | None:
    """Resolve a requested project filename to the project's REAL key.

    Exact key wins. Otherwise the name is matched case-insensitively —
    whole relative path first, then basename — and only when the match is
    UNIQUE (ambiguous returns None so the caller's 'not in the project'
    error names the candidates instead of guessing).

    Always returns the project's own spelling, so a mis-cased request edits
    the existing file rather than creating a case-variant sibling. This
    mirrors what the READ side has always done (``mcp_server``:
    ``cfg_file.name.lower() == raw.lower()``, and ``_overlay_content``'s
    lowered lookup) — the edit side was the odd one out, so
    ``read_user_config(filename='Printer.cfg')`` resolved while
    ``config_edit`` on the same name hard-failed.

    Section *names* being case-insensitive is not the same argument:
    Klipper stores headers verbatim. But a filename here is a key into OUR
    project map, not Klipper content — and a case-variant of a real file is
    never what the model meant.
    """
    if requested in files:
        return requested
    wanted = requested.casefold()
    by_path = [f for f in files if f.casefold() == wanted]
    if len(by_path) == 1:
        return by_path[0]
    if len(by_path) > 1:
        return None  # two project keys differing only by case: never guess
    wanted_base = PurePosixPath(requested.replace('\\', '/')).name.casefold()
    if not wanted_base:
        return None
    by_base = [f for f in files
               if PurePosixPath(f.replace('\\', '/')).name.casefold() == wanted_base]
    if len(by_base) == 1:
        return by_base[0]
    return None


def _resolve_section_ref(requested: str, lines: list[str]) -> str:
    """Resolve a requested section reference to an actual header (live
    report 2026-09-27; extended 2026-09-28).

    Two habitual model errors, one mechanism:

    1. the BARE macro name — ``section='Level_Bed'`` for
       ``[gcode_macro Level_Bed]`` (2026-09-27): every op died on 'Section
       not found' and burned turns guessing the ``gcode_macro`` prefix;
    2. the WRONG CASE — ``section='Gcode_Macro level_bed'`` for
       ``[gcode_macro Level_Bed]`` (2026-09-28): the old code returned any
       spaced request unchanged, so a case-only mismatch hard-failed even
       though the read side has always resolved it case-insensitively.

    Order: exact header wins; then a case-insensitive FULL-HEADER match;
    then the bare-name match against family headers' NAME PART. Every
    fallback applies only when UNIQUE in the file. Ambiguous or absent
    returns the request unchanged so the caller's 'not found' path (and its
    cross-file / ambiguity hints) fires as before.

    Resolving to the REAL header is what keeps a case variant out of the
    config: add_section on ``'Printer'`` now finds ``[printer]`` and reports
    the duplicate instead of appending a second, differently-cased section.

    Never invents a header for an absent name; add_section therefore still
    creates whatever the model asked for.
    """
    exact = re.compile(r'^\[([^\]]+)\]\s*$')
    headers = []
    for line in lines:
        match = exact.match(line)
        if match:
            headers.append(match.group(1).strip())
    if requested in headers:
        return requested
    wanted = requested.casefold()
    # Case-insensitive full-header match (Klipper section casing is not
    # content — see the module note on gcode_macro aliases).
    ci = [h for h in headers if h.casefold() == wanted]
    distinct_ci = list(dict.fromkeys(ci))
    if len(distinct_ci) == 1:
        return distinct_ci[0]
    if ' ' in requested:  # full-header form that simply isn't there
        return requested
    # A bare request that is itself a complete Klipper section TYPE
    # ('stepper_x' is a top-level section per the schema) must NEVER be
    # hijacked onto a family header whose name part merely coincides
    # ('[tmc2209 stepper_x]'). BULK-04 bank re-run (2026-10-17): every
    # fix attempt for the missing [stepper_x] landed on the DRIVER
    # section — 'already exists [tmc2209 stepper_x]', unknown-param
    # kickbacks for step_pin on [tmc2209] — 51 failed ops of flail. The
    # replace_section hijack was caught only by post-merge validation;
    # had that missed, the driver body would have been overwritten with
    # stepper params. The fallback exists for names that are NOT types
    # themselves ('Level_Bed' -> [gcode_macro Level_Bed]).
    if get_section_def(wanted) is not None:
        return requested
    matches = [h for h in headers if ' ' in h
               and _header_name_part(h).casefold() == wanted]
    distinct = list(dict.fromkeys(matches))
    if len(distinct) == 1:
        return distinct[0]
    return requested


def _ambiguous_section_hint(requested: str, lines: list[str]) -> str:
    """Suffix for 'Section not found' when the request matches 2+ headers
    (live report 2026-09-27; extended 2026-09-28): the resolution stays off
    (never pick one silently), but the error names the candidates so the
    model retries with a full header instead of guessing prefixes.

    Two ambiguity shapes now:
      - a BARE name matching several family headers ('Level_Bed' →
        '[gcode_macro Level_Bed]' and '[gcode_macro level_bed]' …);
      - a SPACED request matching several headers that differ only by case
        (resolution is case-insensitive, so those collide). A spaced request
        that simply does not exist yields no hint — the cross-file hint owns
        that case.
    """
    wanted = requested.casefold()
    spaced = ' ' in requested
    matches: list[str] = []
    for line in lines:
        match = RE_SECTION_HEADER.match(line)
        if not match:
            continue
        header = match.group(1).strip()
        if not header or header in matches:
            continue
        if spaced:
            if header.casefold() == wanted:
                matches.append(header)
        elif ' ' in header and _header_name_part(header).casefold() == wanted:
            # Same type-name guard as _resolve_section_ref (BULK-04): a
            # request that IS a complete section type has nothing to
            # disambiguate — a coinciding family name part ('[tmc2209
            # stepper_x]' for 'stepper_x') is a sibling, not a candidate.
            # Offering it would steer the model onto the driver section.
            if get_section_def(wanted) is None:
                matches.append(header)
    if len(matches) < 2:
        return ''
    return (f" Multiple sections match '{requested}' — pass one of these "
            f"full headers: {', '.join('[' + h + ']' for h in matches)}.")


def _include_target_matches(target: str, path: str) -> bool:
    """True when target_file addresses include path `path`.

    Three-way match (live trace 2026-09-20, KAMP): the model habitually
    addresses '[include ./KAMP/Adaptive_Meshing.cfg]' by basename or by
    the path without './'; exact-match-only made every sensible call
    fail 'not present' and the model confabulated that the edit tools
    cannot touch include lines outside a named section at all.
    Exact -> './'-normalized -> basename (callers enforce uniqueness).
    """
    t, p = target.strip(), path.strip()
    if t == p:
        return True
    t_norm, p_norm = t.removeprefix('./'), p.removeprefix('./')
    if t_norm == p_norm:
        return True
    return PurePosixPath(t_norm).name == PurePosixPath(p_norm).name


def _find_include_target(lines: list[str], target: str,
                         in_file: str) -> tuple[int | None, str | None, dict | None]:
    """Resolve target_file to an include-line index.

    Returns (index, quoted_path, None) on a unique match (quoted_path is
    the path exactly as written in the file, for summaries), or
    (None, None, error) for no match — the error lists the file's actual
    include lines so the model can re-quote — or an ambiguous basename
    (the error lists the candidates).
    """
    matches = [(idx, path) for idx, path in _include_lines(lines)
               if _include_target_matches(target, path)]
    if len(matches) == 1:
        idx, path = matches[0]
        return idx, path, None
    if len(matches) > 1:
        listed = ', '.join(f'[include {path}]' for _, path in matches)
        return None, None, _state_error(
            f"'{target}' is ambiguous in {in_file}: it matches multiple "
            f"includes: {listed}. Pass the exact path as written.")
    present = ', '.join(f'[include {path}]' for _, path in _include_lines(lines))
    return None, None, _state_error(
        f"[include {target}] not present in {in_file}."
        + (f" Includes in {in_file}: {present}. Pass the exact path as "
           "written." if present else f" {in_file} has no include lines."))


def _splice_blank_gutter(lines: list[str], splice: int) -> None:
    """Cap the blank-line run meeting at ``splice`` after a deletion.

    When a block is deleted, the blank gutter that preceded it and the
    one that followed it join into a single run. The old cleanup was a
    file-wide re.sub(r'\\n{3,}', '\\n\\n', ...): it squashed every 2+
    blank separator in the file, including untouched sections (user
    report 2026-10-11 — delete_section "removed white space lines").
    This trims ONLY the run at the splice point and caps it at the
    larger of the two original gutters, so a file's own separator
    style survives the delete. Top of file keeps zero blanks; a
    deletion reaching EOF leaves no trailing blanks (the terminating
    '' element — the file's final newline — is never counted).
    """
    start = splice
    while start > 0 and not lines[start - 1].strip():
        start -= 1
    pre = splice - start
    end = splice
    while end < len(lines) and lines[end].strip() == '':
        end += 1
    at_eof = end == len(lines)
    # The trailing '' from split() is the final newline, not a blank
    # gutter line: discount it from the post-run length.
    post = end - splice - (1 if at_eof else 0)
    if at_eof:
        # Nothing real follows. The deletion may have EMPTIED the list
        # (round-6 R6-A1: lines[-1] on [] -> IndexError past _apply_raw's
        # catches, HTTP 500 for the whole turn); an emptied file is '' —
        # no final newline to keep.
        if not lines:
            return
        lines[start:] = [''] if lines[-1] == '' else []
        return
    lines[start:end] = [''] * (max(pre, post) if start > 0 else 0)


def _default_body_indent(lines: list[str], header_index: int, end: int) -> str:
    for scan in range(header_index + 1, end):
        match = RE_PARAM_LINE.match(lines[scan])
        if match and match.group(2) != '_comment_':
            # Exact indent of the section's params (Klipper bodies are
            # usually column 0; coercing '' to spaces would turn the
            # inserted line into the PREVIOUS param's continuation).
            return match.group(1)
    return '    '


class _OpError(Exception):
    """Internal control flow: an op precondition failed. Caught by
    :meth:`ProjectState._apply_raw` and converted to a structured error
    result — ops never propagate exceptions to the tool loop."""

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.message = message
        self.extra = extra

    def to_result(self) -> dict:
        result = {'status': 'error', 'error': self.message}
        result.update(self.extra)
        return result


def _state_error(message: str, **extra) -> dict:
    result = {'status': 'error', 'error': message}
    result.update(extra)
    return result


def _finding_dedupe_key(filename: str, error: dict) -> tuple:
    """Identity of one finding for delta/control cancellation.

    Message is included deliberately here (unlike _error_key's
    message-free identity): control cancellation compares the SAME
    validator run's output shape, and message text is stable within a
    single candidate-vs-control comparison.
    """
    return (filename, error.get('severity', ''), error.get('section', ''),
            error.get('param', ''), error.get('code', ''),
            error.get('message', ''))


@dataclass
class ProjectState(DraftOpsMixin):
    """Disposable text-level working copy of the user's project."""
    files: dict[str, str] = field(default_factory=dict)

    # ── seeding / validation ────────────────────────────────────────────

    @classmethod
    def from_context_files(cls, context_files: dict[str, dict]) -> "ProjectState":
        """Seed from the frontend contextFiles payload ({name: {content}})."""
        files: dict[str, str] = {}
        for filename, meta in (context_files or {}).items():
            content = (meta or {}).get('content', '')
            files[filename] = content if isinstance(content, str) else ''
        return cls(files=files)

    def _parse_all(self) -> dict:
        configs: dict = {}
        for filename, content in self.files.items():
            if not content.strip():
                continue
            try:
                configs[filename] = parse_config(content, filename)
            except Exception:
                # A malformed file still participates as raw text; ops on
                # it stay legal (the user may be mid-edit). Validation of
                # the *merged* state reports whatever the parser finds.
                # Review fix 2026-09-26: log the skip — a parser CRASH
                # (vs a config error) silently removing a file from the
                # validation basis was undiagnosable.
                logging.getLogger(__name__).warning(
                    "File parse failed | excluded from parse basis file=%s",
                    filename, exc_info=True)
                continue
        return configs

    def validate(self) -> dict[str, dict]:
        configs = self._parse_all()
        if not configs:
            return {}
        # gcode_registry=True: the deliberate wiring-in the validator
        # docstring anticipated ("until the edit-tools branch wires them
        # deliberately", 2026-09-19). Sir's live report: SET_LED_COLOR
        # hallucinated into [idle_timeout] staged silently. Registry
        # findings are warning-tier, and warnings route to ADVISORIES in
        # the delta gate — visible to the model ('applied with N
        # advisories' + Did-you-mean) and on the approval card, never
        # blocking, so a plugin command the stock registry can't see
        # can't wedge an edit. Pre-existing unknowns sit in the baseline
        # too and cancel out of the delta.
        results = validate_project_configs(configs, gcode_registry=True)
        return {name: result.to_dict() for name, result in results.items()}

    def copy(self) -> "ProjectState":
        return ProjectState(files=dict(self.files))

    # ── delta gate ───────────────────────────────────────────────────────

    def control_state_for(self, op: dict) -> "ProjectState":
        """Pre-op state projected to the CANDIDATE's file set.

        Validation is mode-dependent: the validator runs project-wide
        include checks only when the file count is >1, so CREATING a file
        in a partial context conjures 'include not found' errors in files
        the op never touched (a 1-file context suddenly reports 12 errors
        when a second file appears — EDIT-04 live run, 2026-09-13).
        Comparing candidate vs the plain baseline blames all of them on
        the op: unfixable kickbacks → oscillation.

        For create ops the control adds a placeholder for the new file so
        file-set-dependent checks fire identically in control and
        candidate and cancel out of the delta; only findings actually
        caused by the new file's CONTENT survive. Delete ops keep the
        plain pre-op control: breaking an include by deleting the
        included file IS a real, fixable error and must kick back.
        """
        control = self.copy()
        op_file = op.get('file', '')
        kind = op.get('op', '')
        if kind in ('new_file', 'write_file') and op_file and op_file not in self.files:
            # Comment-only content: _parse_all keeps it (non-blank) so the
            # file COUNTS toward the >1 project-mode threshold — the
            # include scan fires in control exactly as in candidate and
            # cancels out of the delta — while producing zero findings of
            # its own that could skew the comparison.
            control.files[op_file] = '# control placeholder\n'
        if kind == 'move_section':
            # move_section is a file-CREATING op too (round-1 review
            # 2026-10-25, L2): to_file is created when absent, and the
            # candidate validates in the 2+-file project mode while the
            # control stayed in the 1-file world — file-set-mode findings
            # the op never caused (e.g. kinematics_stepper_missing) lit up
            # as NEW and the whole move was refused with a false ERROR.
            # config_write making the identical file-set change succeeds,
            # so project the same placeholder for the created target.
            to_raw = str(op.get('to_file', '') or '').strip()
            if to_raw:
                from pathlib import PurePosixPath
                to_key = str(PurePosixPath(to_raw.replace('\\', '/')))
                if to_key and to_key not in self.files:
                    control.files[to_key] = '# control placeholder\n'
        return control

    def _delta_findings(self, baseline: dict[str, dict],
                        control: "ProjectState | None" = None) -> dict:
        """Run the delta gate against a baseline validation.

        Returns ``{'new_errors': [...], 'advisories': [...]}`` where
        ``new_errors`` are NEW blocking findings that CAN be fixed by a
        re-attempt, and ``advisories`` are new warnings + new instances of
        retry-exempt codes (visible to the model, non-blocking — can't be
        regenerated away, don't loop).

        ``control`` (see :meth:`control_state_for`) validates a pre-op
        state projected to the candidate's file set; its findings are
        subtracted alongside the baseline so file-set-mode artifacts never
        reach the model.
        """
        candidate = self.validate()
        issues = collect_new_validation_errors(baseline, candidate)
        control_keys: set[tuple] = set()
        if control is not None:
            control_validation = control.validate()
            for group in collect_new_validation_errors(baseline, control_validation):
                for error in group['errors']:
                    control_keys.add(_finding_dedupe_key(group['filename'], error))
        new_errors: list[dict] = []
        advisories: list[dict] = []
        seen_keys: set[tuple] = set()
        for group in issues:
            for error in group['errors']:
                if is_sim_advisory(error.get('code', ''),
                                   error.get('severity', '')):
                    # D2 (W4R pivot): render-simulation warnings/infos
                    # exist only as simulate_macro/validate_macro tool
                    # results. The write path sees sim findings ONLY at
                    # error severity — the advisory channel must never
                    # fill with hypothetical bare-invocation noise.
                    continue
                finding = {
                    'filename': group['filename'],
                    'severity': error.get('severity', ''),
                    'section': error.get('section', ''),
                    'param': error.get('param', ''),
                    'message': error.get('message', ''),
                    'code': error.get('code', ''),
                }
                # Dedupe: the validator re-derives some cross-file checks
                # per file count, so 1-file -> 2-file deltas can repeat an
                # identical finding. The model sees it once.
                dedupe_key = _finding_dedupe_key(group['filename'], error)
                if dedupe_key in seen_keys or dedupe_key in control_keys:
                    continue
                seen_keys.add(dedupe_key)
                if error.get('severity') == 'warning' or is_retry_exempt(error):
                    finding['advisory'] = True
                    advisories.append(finding)
                else:
                    new_errors.append(finding)
        return {'new_errors': new_errors, 'advisories': advisories}

    # ── op application + gate ────────────────────────────────────────────

    def apply(self, baseline_validations: dict[str, dict], op: dict) -> tuple["ProjectState", dict]:
        """Apply one op to a COPY, then run the delta gate.

        Returns ``(new_state, result)``; ``result`` is the structured tool
        result: ``{'status': 'applied'|'applied_with_advisory'|'error',
        'file', 'op', 'summary', 'newErrors', 'advisories', 'diff'}``.
        On error ``new_state`` is the unchanged copy (nothing was written).
        """
        new_state = self.copy()
        outcome = new_state._apply_raw(op)
        if outcome['status'] == 'error':
            return self.copy(), outcome
        findings = new_state._delta_findings(baseline_validations,
                                             control=self.control_state_for(op))
        base_text = self.files.get(outcome['file'], '')
        after_text = new_state.files.get(outcome['file'], '')
        result = {
            'status': 'applied' if not findings['new_errors'] else 'error',
            'file': outcome['file'],
            'op': op.get('op', ''),
            'summary': outcome.get('summary', ''),
            'newErrors': findings['new_errors'],
            'advisories': findings['advisories'],
            'diff': {'file': outcome['file'], 'before': base_text, 'after': after_text},
        }
        # move_section touches TWO files: carry the source-side diff so the
        # recorder can emit a second change-set row (and the staged entry
        # for the source file is refreshed, not left stale).
        if outcome.get('move_from'):
            src_file = outcome['move_from']
            result['diff_from'] = {
                'file': src_file,
                'before': self.files.get(src_file, ''),
                'after': new_state.files.get(src_file, ''),
            }
        # rename_section carries structured from/to through the raw outcome
        # for the chat layer's post-rename directive (see _op_rename_section).
        # needs_include carries through the same way for the post-create
        # include directive (see _op_new_file, 2026-10-12).
        for k in ('renamed_from', 'renamed_to', 'needs_include',
                  'created', 'resolvedSection'):
            if k in outcome:
                result[k] = outcome[k]
        if result['status'] == 'error':
            # Validation failure = kickback: the state copy is discarded by
            # the caller (we hand back the UNCHANGED state). Add the kick-
            # back display fields the loop formats (REPAIR-01 lean shape).
            result['error'] = 'The change failed validation after merging. Fix and re-attempt.'
            result['status'] = 'error'
            return self.copy(), result
        if findings['advisories']:
            result['status'] = 'applied_with_advisory'
        return new_state, result

    def apply_no_gate(self, op: dict) -> tuple["ProjectState", dict]:
        """Apply without validation (unit-test/REPL helper; routes use
        :meth:`apply`)."""
        new_state = self.copy()
        outcome = new_state._apply_raw(op)
        if outcome['status'] == 'error':
            return self.copy(), outcome
        outcome.setdefault('newErrors', [])
        outcome.setdefault('advisories', [])
        return new_state, outcome

    # ── raw text surgery ─────────────────────────────────────────────────

    def _apply_raw(self, op: dict) -> dict:
        kind = op.get('op', '')
        # add_section key alias (BULK-04 re-run 2026-10-17): gemma passed
        # the header under 'new_section' — rename_section's NEW-side key —
        # five identical times against 'Missing required argument:
        # section'. Same law as _resolve_op_section: resolve the model's
        # identifier habit, never land it in the config (the value is
        # used verbatim as the header, case preserved). Unambiguous:
        # add_section has no new-section/current-section pair to confuse.
        if kind == 'add_section' \
                and not str(op.get('section') or '').strip() \
                and str(op.get('new_section') or '').strip():
            op = {**op, 'section': op['new_section']}
        handler = {
            'set_param': self._op_set_param,
            'add_section': self._op_add_section,
            'replace_section': self._op_replace_section,
            'delete_section': self._op_delete_section,
            'move_section': self._op_move_section,
            'rename_section': self._op_rename_section,
            'patch_section': self._op_patch_section,
            'comment_section': self._op_comment_section,
            'uncomment_section': self._op_uncomment_section,
            'new_file': self._op_new_file,
            'delete_file': self._op_delete_file,
            'add_include': self._op_add_include,
            'remove_include': self._op_remove_include,
            'comment_include': self._op_comment_include,
        }.get(kind)
        if handler is None:
            return _state_error(
                f"Unknown op '{kind}'. Valid ops: set_param, add_section, "
                "replace_section, delete_section, move_section, "
                "rename_section, "
                "patch_section, comment_section, uncomment_section, "
                "delete_file, add_include, remove_include, comment_include "
                "— use exactly one of these, one op per call.")
        resolved_op = self._resolve_op_section(op)
        try:
            outcome = handler(resolved_op)
        except _OpError as exc:  # precondition failure — structured, no raise
            return exc.to_result()
        except KeyError as exc:  # missing required arg — structured, no raise
            return _state_error(f"Missing required argument for {kind}: {exc.args[0]}")
        # Carry the CANONICAL resolved header through the result (BULK-02
        # bank run 2026-10-17): the change-set recorder resolved the raw op
        # against the POST-apply state, where a just-commented
        # '[gcode_macro M109]' is invisible to the resolver — the row was
        # recorded as bare 'M109' and the prefix-filtered coverage criterion
        # saw 2 of 15 commented macros. The pre-apply resolution is the
        # only place the canonical name still exists.
        if (isinstance(outcome, dict) and outcome.get('status') == 'ok'
                and str(resolved_op.get('section') or '')):
            outcome['resolvedSection'] = (
                str(resolved_op.get('section')).strip().strip('[]'))
        return outcome

    def _resolve_op_section(self, op: dict) -> dict:
        """Rewrite op['section'] / op['file'] to the real header and key
        they refer to (live report 2026-09-27, extended 2026-09-28; see
        :func:`_resolve_section_ref` and :func:`_resolve_file_ref`). Applied
        centrally so EVERY section op — set_param, patch_section, rename,
        delete, replace, and add_section's duplicate check — resolves a
        bare macro name, a wrong-cased header and a wrong-cased filename
        identically; per-handler fixing left the loop's second guesses
        scattered.

        Spaced headers are no longer skipped: that early-return was why a
        case-only mismatch ('Gcode_Macro level_bed') hard-failed while the
        read side resolved it. No-op when the section/file is missing or
        doesn't resolve (the handler's own error paths, incl. the cross-file
        and ambiguity hints, then fire unchanged)."""
        section = (op.get('section') or '').strip().strip('[]').strip()
        filename = op.get('file')
        if not section or not filename:
            return op
        real_file = _resolve_file_ref(str(filename), self.files)
        if real_file is None:
            return op
        resolved = _resolve_section_ref(section, _split_lines(self.files[real_file]))
        if resolved == section and real_file == filename:
            return op
        new_op = dict(op)
        new_op['section'] = resolved
        # Carry the resolved key: the op must act on the EXISTING file, not
        # create a case-variant sibling of it.
        new_op['file'] = real_file
        return new_op

    def _require_file(self, filename: str | None) -> str:
        if not filename:
            raise _OpError(
                'Missing required argument: file (the project file to '
                "edit, e.g. 'printer.cfg')")
        resolved = _resolve_file_ref(str(filename), self.files)
        if resolved is None:
            known = ', '.join(sorted(self.files)) or '(none)'
            raise _OpError(f"File '{filename}' is not in the project. Known files: {known}.")
        return resolved

    @staticmethod
    def _require_header(op: dict) -> str:
        section = (op.get('section') or '').strip()
        if not section:
            raise _OpError(
                'Missing required argument: section (section header '
                "without brackets, e.g. 'idle_timeout')")
        header = section.strip('[]').strip()
        # Include-shaped section (live KAMP trace family 2026-09-20):
        # models pass section='include' or 'include ./x.cfg' to
        # set_param/replace_section/delete_section as their second guess
        # at editing an include line. The generic 'section not found'
        # reads as a capability gap; name the include ops instead.
        if header == 'include' or header.startswith('include '):
            raise _OpError(
                "'[include ...]' lines are not a section — to disable one "
                "use op='comment_include' (keeps it as '#[include ...]'), "
                "to delete it op='remove_include'; both take "
                "target_file=<path inside the include brackets>.")
        return header


    # -- sections ----------------------------------------------------------

    @staticmethod
    def _top_level_keys(body_lines: list[str]) -> set[str]:
        """Param keys at the body's BASE indent (active lines only).

        Key lines sit at the body's base indent — which varies by file
        style ('timeout: 300' vs '    timeout: 300') — while multi-line
        value continuations are always indented deeper, so the base is
        the MINIMUM indent among param-looking lines. Comments/blank
        lines are ignored, so moving a param into a comment counts as a
        drop and warns. Best-effort heuristic for a warning path;
        sloppy mixed-indent files may under-report, never over-block."""
        matches = []
        for line in body_lines:
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            match = RE_PARAM_LINE.match(line)
            if match:
                matches.append((len(match.group(1)), match.group(2)))
        if not matches:
            return set()
        base = min(indent for indent, _ in matches)
        return {key for indent, key in matches if indent == base}


    # -- patch_section -----------------------------------------------------

    # -- comment_section / uncomment_section -------------------------------

    @staticmethod
    def _find_commented_section(lines: list[str],
                                header: str) -> tuple[int, int] | None:
        """(header_index, end) for a '#'-prefixed section header whose
        inner name matches `header` (e.g. '#[gcode_macro T3]' matches
        'gcode_macro T3'). Symmetric with _find_section: the block runs
        to the next ACTIVE or commented header, bounded by SAVE_CONFIG.

        Needed because RE_SECTION_HEADER never matches commented headers,
        so uncomment requests looked 'impossible' to every section op
        (Clifford's comment/uncomment toolset request, 2026-09-28)."""
        re_commented = re.compile(r'^\s*#+\s*\[([^\]]+)\]\s*$')
        header_index = -1
        for i, line in enumerate(lines):
            match = re_commented.match(line)
            if match and match.group(1).strip() == header:
                header_index = i
                break
        if header_index == -1:
            return None
        end = _save_config_start(lines)
        for scan in range(header_index + 1, end):
            if RE_SECTION_HEADER.match(lines[scan]) \
                    or re_commented.match(lines[scan]):
                end = scan
                break
        return header_index, end


    @staticmethod
    def _commented_top_level_keys(body_lines: list[str]) -> set[str]:
        """Param keys present ONLY in '#'-commented form at the body's
        base indent — the shape a deliberate comment-out produces."""
        matches = []
        for line in body_lines:
            if not line.strip() or not line.lstrip().startswith('#'):
                continue
            match = RE_COMMENTED_PARAM_LINE.match(line)
            if match:
                matches.append((len(match.group(1)), match.group(2)))
        if not matches:
            return set()
        base = min(indent for indent, _ in matches)
        return {key for indent, key in matches if indent == base}

    @staticmethod
    def _drop_warning(old_body_lines: list[str],
                      new_body_lines: list[str]) -> str:
        """Suffix naming top-level params that a patch/replace removed.

        Same hazard as the replace_section warning (tnf-s1 r2): models
        ANCHOR patches on an existing param line (often the only body
        line, e.g. 'timeout: 1800' in [idle_timeout]) and forget to
        re-include it in new_text when their intent was to ADD lines —
        the string replace then silently deletes the anchor. Applied-as-
        told semantics stay; the success output makes the loss visible
        so the next turn can fix it. (Sir's live diff report 2026-09-19:
        approval gate showed patch_section dropping timeout: 1800.)

        Comment-out exemption (2026-09-28): keys that survive the edit in
        '#'-commented form are DISABLED, not lost — the text is still on
        the card and the red/green diff shows it. Without this exemption
        every deliberate comment via patch_section screamed 'key is GONE,
        resend', pushing models to undo correct edits. A key commented
        at a DEEPER indent than the body base is still treated as lost
        (buried in a multi-line value = the original hazard)."""
        lost = sorted(ProjectState._top_level_keys(old_body_lines)
                      - ProjectState._top_level_keys(new_body_lines)
                      - ProjectState._commented_top_level_keys(new_body_lines))
        if not lost:
            return ''
        return (
            f" — WARNING: {[k for k in lost]} existed in the section "
            f"before this edit and is GONE from the result. If you meant "
            f"to ADD lines rather than delete them, include the quoted "
            f"anchor lines inside new_text and resend.")


# ── helpers ─────────────────────────────────────────────────────────────

_COMMENT_MARKERS = (' #', '\t#', ' ;', '\t;')


def _extract_trailing_comment(rest: str) -> str:
    """Return the trailing comment (incl. marker) of a param value tail,
    respecting quoted strings minimally (Klipper cfg rarely quotes)."""
    for marker in _COMMENT_MARKERS:
        idx = rest.find(marker)
        if idx != -1:
            return rest[idx:]
    stripped = rest.lstrip()
    if stripped.startswith('#') or stripped.startswith(';'):
        return ' ' + stripped
    return ''


def _count_substring_occurrences(haystack: str, needle: str) -> int:
    count = 0
    start = haystack.find(needle)
    while start != -1:
        count += 1
        start = haystack.find(needle, start + len(needle))
    return count


def _find_indent_tolerant(section_lines: list[str], old_text: str) -> tuple[int, int] | None:
    """Find a contiguous run of section lines matching old_text line-by-line
    with leading-whitespace tolerance. Returns (start, stop) or None."""
    wanted = [ln.strip() for ln in old_text.split('\n')]
    # ignore a single trailing empty line from a stray newline in the arg
    while len(wanted) > 1 and wanted[-1] == '':
        wanted.pop()
    if not wanted:
        return None
    for start in range(0, len(section_lines) - len(wanted) + 1):
        ok = True
        for offset, want in enumerate(wanted):
            have = section_lines[start + offset].strip()
            # Final-pass review 2026-09-29: this loop used to SKIP the
            # equality check whenever a wanted line was a bare '#', making
            # it a wildcard that matched any line. An anchor quoting a '#'
            # that did not exist was 'applied' by silently replacing an
            # unrelated line (probe: dropped max_z_velocity from
            # [printer]). Indentation tolerance needs only the strip()s;
            # every quoted line must match for real, '#' included.
            if have != want:
                ok = False
                break
        if ok:
            return start, start + len(wanted)
    return None


def _reindent_like(new_text: str, like_line: str) -> list[str]:
    indent = re.match(r'^\s*', like_line).group(0)
    out: list[str] = []
    for ln in new_text.split('\n'):
        if not ln.strip():
            out.append('')
        else:
            out.append(f"{indent}{ln.strip()}")
    return out
