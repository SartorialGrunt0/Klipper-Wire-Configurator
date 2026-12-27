"""Config validation + user-config MCP handlers (mixin for McpServer).

Split out of mcp_server.py (LF-B2). Methods are byte-identical except that
references to mcp_server module globals go through _mcp.<name>, so test
monkeypatches on mcp_server stay live (no compat re-exports).
"""
from __future__ import annotations

from typing import Any

import json
import re
from pathlib import Path

import mcp_server as _mcp


class McpConfigHandlers:
    def _handle_validate(self, args: dict[str, Any]) -> str:
        config_text = args.get("config_text", "").strip()
        filename = args.get("filename", "printer.cfg")

        if not config_text:
            return "Please provide config text to validate."

        # Use the app's parser/validator if available, otherwise do basic analysis
        try:
            from parser.config_parser import parse_config
            from parser.validator import validate_config

            parsed = parse_config(config_text, filename)
            # AI-loop surface: the gcode command registry scan stays OFF
            # here until the edit-tools branch wires it deliberately.
            validation = validate_config(parsed, gcode_registry=False)

            lines: list[str] = [f"Validation result for: {filename}\n"]

            if validation.errors:
                errors = [e for e in validation.errors if getattr(e, 'severity', 'error') == 'error' or not hasattr(e, 'severity')]
                warnings = [e for e in validation.errors if getattr(e, 'severity', '') == 'warning']

                if errors:
                    lines.append(f"## Errors ({len(errors)})")
                    for err in errors:
                        location = f"[{err.section}] {err.param}" if err.param else f"[{err.section}]"
                        lines.append(f"- {location}: {err.message}")
                    lines.append("")

                if warnings:
                    lines.append(f"## Warnings ({len(warnings)})")
                    for warn in warnings:
                        location = f"[{warn.section}] {warn.param}" if warn.param else f"[{warn.section}]"
                        lines.append(f"- {location}: {warn.message}")
                    lines.append("")

            if not validation.errors:
                lines.append("✅ Config is valid — no errors or warnings.\n")

            sections = parsed if hasattr(parsed, 'sections') else getattr(parsed, 'config', parsed)
            # Show parsed section summary
            if hasattr(parsed, 'sections') and parsed.sections:
                lines.append(f"## Sections ({len(parsed.sections)})")
                for s in parsed.sections:
                    alias_note = f" = {s.section_type}" if hasattr(s, 'section_type') and s.section_type != s.full_header else ""
                    param_count = len(s.params) if hasattr(s, 'params') else 0
                    lines.append(f"- {s.full_header}{alias_note} ({param_count} parameters)")
                lines.append("")

            if hasattr(parsed, 'includes') and parsed.includes:
                lines.append(f"Includes: {', '.join(parsed.includes)}")

            return "\n".join(lines)

        except ImportError:
            # Fallback: basic section/param extraction without parser
            return self._basic_parse(config_text, filename)

    def _basic_parse(self, config_text: str, filename: str) -> str:
        """Simple fallback parse when the full parser is unavailable."""
        lines = config_text.split("\n")
        sections_found: list[str] = []
        current_section: str | None = None
        errors: list[str] = []

        for i, line in enumerate(lines):
            stripped = line.strip()
            # Skip comments and blank lines
            if not stripped or stripped.startswith("#"):
                continue
            # Section header
            m = re.match(r"^\s*\[([^\]]+)\]\s*$", stripped)
            if m:
                current_section = m.group(1).strip()
                sections_found.append(f"[{current_section}]")
                continue
            # Parameter line
            if current_section and "=" in stripped or ":" in stripped:
                continue
            # Lines outside a section before any section is found
            if current_section is None and stripped:
                # Could be a header comment or include
                if stripped.startswith("[include"):
                    sections_found.append(stripped)
                    continue
                errors.append(f"Line {i+1}: content before any section header: {stripped[:60]}")

        result: list[str] = [f"Basic analysis for: {filename}\n"]
        if sections_found:
            result.append(f"Sections found: {', '.join(sections_found)}")
        if errors:
            result.append(f"\nNotes ({len(errors)}):")
            for e in errors:
                result.append(f"- {e}")
        if not sections_found and not errors:
            result.append("No recognizable Klipper sections found.")

        return "\n".join(result)


    def _score_user_config_text(
        self, rel_path: str, text: str, query_terms: list[str],
        occ_terms: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Score one config file (name first, content fallback) for
        search_user_configs. Returns the result dict or None on no match.

        Shared by the disk scan and the chat working-state overlay so both
        surfaces rank identically (live report 2026-09-27: staged drafts
        were invisible to search, so the model kept 'finding' the pre-edit
        content).

        ``occ_terms`` (raw query words, NOT synonym-expanded) drive the
        occurrence checklist: every line containing a word-bounded
        occurrence of the query, with its enclosing section. Without it,
        "rename every reference to Level_Bed" reliably missed references
        living outside the first matched section — e.g.
        ``RESPOND TYPE=error MSG='Level_Bed'`` — because the tool showed
        only one enclosing section and a file-head snippet (live report
        2026-10-12)."""
        name_part = rel_path.rsplit("/", 1)[-1]
        stem = name_part.rsplit(".", 1)[0] if "." in name_part else name_part
        search_text = f"{stem} {name_part} {rel_path}".lower().replace("-", " ")
        score = sum(1 for term in query_terms if term in search_text)

        if score == 0:
            # Also check content for keyword matches
            content_lower = text.lower()
            content_score = sum(1 for term in query_terms if term in content_lower)
            if content_score == 0:
                return None
            score = content_score * 0.5

        # Locate the first content match so results can be
        # annotated with their enclosing [section] (or
        # "(top of file)" for preamble matches).
        content_lower = text.lower()
        match_pos = -1
        for term in query_terms:
            idx = content_lower.find(term)
            if idx >= 0 and (match_pos < 0 or idx < match_pos):
                match_pos = idx
        section = None
        if match_pos >= 0:
            section = self._enclosing_user_config_section(text, match_pos)

        # Enumeration support: when the query matches section
        # NAMES, list EVERY such header in the file. The
        # enclosing-section label alone hides class members
        # (e.g. search 'neopixel' labeled Hotkey.cfg at the
        # first hit's macro section, hiding [neopixel
        # hotkey_leds] further down — "all my LEDs" edits then
        # silently miss it).
        matched_headers: list[str] = []
        for hm in _mcp.CONFIG_ALIAS_RE.finditer(text):
            header_name = hm.group(1).strip()
            if header_name.lower().startswith("include "):
                continue
            if any(term in header_name.lower() for term in query_terms):
                if header_name not in matched_headers:
                    matched_headers.append(header_name)

        (occurrences, occurrence_total, occurrence_sec_totals,
         occurrence_capped, occurrence_term_totals) = (
            self._find_user_config_occurrences(text, occ_terms or []))

        lines_list = text.split("\n")
        snippet = self._user_config_snippet(lines_list, match_pos)

        return {
            "filename": rel_path,
            "score": round(score, 1),
            "snippet": snippet,
            "match_pos": match_pos,
            "section": section,
            "matched_headers": matched_headers,
            "occurrences": occurrences,
            "occurrence_total": occurrence_total,
            "occurrence_sec_totals": occurrence_sec_totals,
            "occurrence_capped": occurrence_capped,
            "occurrence_term_totals": occurrence_term_totals,
        }

    @staticmethod
    def _user_config_snippet(lines: list[str], match_pos: int,
                             radius: int = 2, cap: int = 220) -> str:
        """Preview snippet for one search hit: lines AROUND the first
        content match (1 before + match + `radius` after). The old
        snippet was the first 5 lines of the whole file — in printer.cfg
        always the [include ...] block, so every search returned the same
        useless preview (live report 2026-10-12). Filename-only matches
        (no content match_pos) fall back to the file head."""
        if match_pos < 0:
            head = [
                l.strip() for l in lines
                if l.strip() and not l.strip().startswith("#")
            ]
            return " ".join(head[:5])[:cap]
        char_count = 0
        match_line = 0
        for i, line in enumerate(lines):
            if char_count + len(line) + 1 > match_pos:
                match_line = i
                break
            char_count += len(line) + 1
        start = max(0, match_line - 1)
        end = min(len(lines), match_line + radius + 1)
        window = [l.strip() for l in lines[start:end] if l.strip()]
        return " ".join(window)[:cap]

    @staticmethod
    def _find_user_config_occurrences(
        text: str, occ_terms: list[str], max_lines: int = _mcp.MAX_SEARCH_OCCURRENCE_LINES,
    ) -> tuple[list[dict[str, Any]], int, dict[str, int], bool, dict[str, int]]:
        """Every line with a word-bounded, case-insensitive occurrence of
        any occ_term, labelled with its enclosing [section] (None = top of
        file). '_' is a word char, so query 'level_bed' does NOT count
        'level_bed1' — the total doubles as the rename done-check.
        Section-header lines are excluded: the header enumeration
        ('matching sections here') already reports them, and the checklist's
        job is the easy-to-miss references inside section bodies. Include
        directives DO count — renaming a file means fixing its [include]
        lines. The SAVE_CONFIG tail is skipped entirely (R6-C2): Klipper
        owns that block and the user may not edit it.
        Returns (listed_lines, total_occurrences, per_section_totals,
        capped, per_term_totals) — per_section_totals counts ALL hits
        (listed or capped-out), keyed by section name ('' = top of file);
        `capped` is True only when matching LINES were actually withheld
        (R6-C1: the old 'total > listed_lines' comparison mixed an
        occurrence count with a line count, so a triple-hit line claimed
        a phantom '2 more not listed' remainder). per_term_totals counts
        ALL hits per keyword (multi-keyword sweep accounting, 2026-10-16:
        a bulk rename like 'rename Level_Bed and old_probe_home' needs a
        per-name done-count, not one merged total)."""
        terms = sorted({t for t in occ_terms if len(t) >= 2}, key=len, reverse=True)
        if not terms:
            return [], 0, {}, False, {}
        try:
            # Named groups so each hit attributes to its keyword:
            # longer terms first keeps 'level_bed' winning over 'bed'
            # inside 'level_bed' (same alternation order as before).
            pattern = re.compile(
                "|".join(rf"(?P<k{i}>\b{re.escape(t)}\b)"
                         for i, t in enumerate(terms)), re.IGNORECASE)
        except re.error:
            return [], 0, {}, False, {}
        # Header lines -> enclosing-section map, walking the same rules as
        # _enclosing_user_config_section (include directives are preamble).
        header_by_line: dict[int, str | None] = {}
        header_lines = sorted(
            text[:m.start()].count("\n") + 1
            for m in _mcp.CONFIG_ALIAS_RE.finditer(text))
        header_names = [
            m.group(1).strip() for m in _mcp.CONFIG_ALIAS_RE.finditer(text)
        ]
        current: str | None = None
        for line_no, name in zip(header_lines, header_names):
            if not name.lower().startswith("include "):
                current = name
            header_by_line[line_no] = current
        results: list[dict[str, Any]] = []
        total = 0
        capped = False
        sec_totals: dict[str, int] = {}
        term_totals: dict[str, int] = {t: 0 for t in terms}
        current_section: str | None = None
        # Round-6 review (R6-C2): the '#*# <...SAVE_CONFIG...>' tail is
        # Klipper's own block — the banner says DO NOT EDIT THIS BLOCK OR
        # BELOW, so its lines are not rename targets and counting them
        # made the done-check unreachable (a sweep can never drive the
        # count to 0 by editing legal lines).
        from parser.config_parser import SAVE_CONFIG_BANNER_RE
        for line_no, line in enumerate(text.split("\n"), 1):
            if SAVE_CONFIG_BANNER_RE.match(line.strip()):
                break
            is_header = line_no in header_by_line
            if is_header:
                current_section = header_by_line[line_no]
            hits = list(pattern.finditer(line))
            if not hits:
                continue
            stripped = line.strip()
            if (is_header and not stripped[len("["):].strip().lower()
                    .startswith("include ")):
                continue
            total += len(hits)
            sec_key = current_section or ""
            sec_totals[sec_key] = sec_totals.get(sec_key, 0) + len(hits)
            for h in hits:
                kw = terms[int(h.lastgroup[1:])]
                term_totals[kw] += 1
            if len(results) < max_lines:
                results.append({
                    "line_no": line_no,
                    "section": current_section,
                    "line": stripped[:140],
                })
            else:
                capped = True
        return results, total, sec_totals, capped, term_totals

    @staticmethod
    def _parse_keyword_list(raw: Any) -> list[str]:
        """keywords=[...] arg with the same stringified recovery as the
        edit batch envelope (2026-10-16): small models emit array args as
        a JSON string ('["a","b"]') or a comma list. Returns lowercased
        names, input order, deduped."""
        if raw is None or raw == "":
            return []
        parsed = raw
        if isinstance(parsed, str):
            s = parsed.strip()
            if s.startswith("["):
                try:
                    parsed = json.loads(s)
                except ValueError:
                    parsed = re.split(r"[,\n]", s.strip("[]"))
            else:
                parsed = re.split(r"[,\n]", s)
        if not isinstance(parsed, (list, tuple)):
            parsed = [parsed]
        return list(dict.fromkeys(
            str(k).strip().lower() for k in parsed if str(k).strip()))

    def _handle_search_user_configs(self, args: dict[str, Any]) -> str:
        query = args.get("query", "").strip().lower()
        limit = min(int(args.get("limit", 10)), 30)

        # Multi-keyword sweep (2026-10-16, BULK family): keywords=[...]
        # carries SEVERAL raw names in one call — "rename Level_Bed and
        # old_probe_home everywhere" must produce a per-name checklist,
        # not one merged total. query stays the prose/ranking fallback.
        keywords = self._parse_keyword_list(args.get("keywords"))
        if not query and keywords:
            query = " ".join(keywords)

        if not query:
            return ("Please provide a search query or keywords "
                    "(keywords=['level_bed', 'old_probe_home']).")

        results: list[dict[str, Any]] = []
        # Shared tokenizer: folds plurals and applies ALIAS_MAP synonyms so
        # natural-language queries match config terms (same as docs search).
        # Each keyword is tokenized for RANKING too — a keyword's file must
        # match to appear at all.
        query_terms = list(dict.fromkeys(
            t for q in [query, *keywords] for t in _mcp._expand_query_terms(q)))
        # Occurrence checklist terms: RAW words with underscores kept
        # intact (tokenizer would split 'level_bed' into 'level'+'bed', and
        # bare 'bed' hits — [heater_bed], unrelated prose — were exactly
        # the noise that made the first-match section label misleading).
        # Keywords contribute WHOLE names verbatim.
        occ_terms = list(dict.fromkeys(
            w for q in [query, *keywords]
            for w in re.findall(r"[a-z0-9_]+", q) if not w.isdigit()))
        seen_filenames: set[str] = set()

        # Working-state files FIRST (chat overlay): staged drafts/approved
        # edits win over disk so a staged rename cannot resurface the OLD
        # section (live report 2026-09-27). Same scoring as disk files.
        for rel_path, text in _mcp._working_scan_items():
            if rel_path in seen_filenames:
                continue
            seen_filenames.add(rel_path)
            hit = self._score_user_config_text(rel_path, text, query_terms, occ_terms)
            if hit is None:
                continue
            # Only a genuinely-unsaved file carries the warning (see
            # _overlay_is_dirty); a clean overlay file is the saved file.
            hit["working"] = _mcp._overlay_is_dirty(rel_path, text)
            results.append(hit)

        # Collect config files (canonical inventory: imported local dir
        # first, then the system config path — same precedence a read serves).
        for cfg_file, rel_path, _label in _mcp.iter_user_config_files(
            scan_dir=_mcp.LOCAL_CONFIGS_DIR, system_path=_mcp._system_config_path(),
        ):
            if cfg_file.name in seen_filenames:
                continue
            seen_filenames.add(cfg_file.name)

            try:
                text = cfg_file.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                continue

            hit = self._score_user_config_text(rel_path, text, query_terms, occ_terms)
            if hit is None:
                continue
            results.append(hit)

        if not results:
            return (
                f'No user configs matching "{query}". Try different keywords '
                "or use list_user_configs to browse available files."
            )

        results.sort(key=lambda r: (-r["score"], r["filename"]))

        lines: list[str] = [f"User configs matching: {query}\n"]
        for r in results[:limit]:
            label = r["filename"]
            if r.get("section"):
                label = f"{r['filename']} [{r['section']}]"
            elif r.get("match_pos", -1) >= 0:
                # Content matched before the first [section] — includes,
                # header comments, or other preamble.
                label = f"{r['filename']} (top of file)"
            if r.get("working"):
                label += "  (WORKING copy — unsaved drafts/approved edits)"
            lines.append(f"## {label}")
            extra = [h for h in r.get("matched_headers") or [] if h != r.get("section")]
            if extra:
                lines.append(
                    "matching sections here: "
                    + ", ".join(f"[{h}]" for h in extra)
                )
            occurrences = r.get("occurrences") or []
            if occurrences or r.get("occurrence_total"):
                # Rename checklist: EVERY body reference to the raw query,
                # grouped by enclosing section with line numbers. The model
                # edits from this list and re-searches to confirm 0 left
                # (live report 2026-10-12: RESPOND TYPE=error MSG='Level_Bed'
                # was invisible because only the first match's section and a
                # file-head snippet were shown).
                total = r.get("occurrence_total", 0)
                term_totals = r.get("occurrence_term_totals") or {}
                if keywords and len(keywords) > 1:
                    # Per-name done-counts: the sweep re-searches until
                    # EVERY name reads 0 (one merged total hides which
                    # rename is still open).
                    counts = ", ".join(
                        f"'{k}' x{term_totals.get(k, 0)}" for k in keywords)
                    lines.append(
                        f"references in this file — {counts}"
                        f" (total {total})")
                else:
                    label = keywords[0] if keywords else query
                    lines.append(
                        f"references to '{label}' in this file: {total}")
                sec_totals = r.get("occurrence_sec_totals") or {}
                for occ in occurrences:
                    sec = f"[{occ['section']}]" if occ["section"] else "(top of file)"
                    lines.append(
                        f"  {sec} x{sec_totals.get(occ['section'] or '', 1)}"
                        f" (L{occ['line_no']}): {occ['line']}"
                    )
                if r.get("occurrence_capped"):
                    # Only claim a remainder when lines were ACTUALLY
                    # withheld (R6-C1): total-vs-listed-lines mixed
                    # occurrence counts with line counts.
                    lines.append(
                        f"  ... more matching lines not listed "
                        f"(re-search after editing to confirm {total} -> 0)"
                    )
                lines.append("")
            if r["snippet"]:
                lines.append(f"> {r['snippet']}\n")
        lines.append(f"\n{len(results)} match(es) total. Use read_user_config to read the full file.")

        return "\n".join(lines)

    @staticmethod
    def _enclosing_user_config_section(text: str, pos: int) -> str | None:
        """Return the Klipper [section] header enclosing ``pos``.

        Walks the ``[name]`` header lines and returns the last one that
        starts at or before the given character offset, or None when the
        offset falls before the first section (file preamble). Include
        directives (``[include file.cfg]``) are not sections and are
        skipped, so a match inside an include list is treated as preamble.
        """
        last: str | None = None
        for m in _mcp.CONFIG_ALIAS_RE.finditer(text):
            name = m.group(1).strip()
            if name.lower().startswith("include "):
                continue
            if m.start() > pos:
                break
            last = name
        return last

    def _handle_list_user_configs(self, args: dict[str, Any]) -> str:
        """List user config files from both the system path and local fallback.

        Recurses into subfolders (Klipper supports includes like
        configs/my_extra_configs/config.cfg). Displays the path relative to
        the scanned root so nested files are addressable by read_user_config.
        """
        system_path = _mcp._system_config_path()
        seen: dict[str, str] = {}
        # Working-state overlay first (chat): staged drafts — including
        # files that exist ONLY in the session (config_write) — join the
        # listing so add_include/read see them (live report 2026-09-25/27).
        # The "unsaved" label is EARNED (live report 2026-09-30): the
        # overlay also carries clean files whenever the session was seeded
        # from the disk mirror, and calling those unsaved was both false
        # and, because it was unconditional, useless as a signal. A file
        # whose working text matches disk gets the disk label instead —
        # identical to the listing with no chat session at all.
        for rel, content in _mcp._chat_working_overlay().items():
            on_disk = _mcp._disk_exact_user_config(rel)
            if on_disk is not None and _mcp._config_text_matches(on_disk, content):
                seen.setdefault(rel, _mcp._config_label_for_path(on_disk))
            else:
                seen.setdefault(rel, "working copy (unsaved)")
        local_label = "pi-native" if _mcp.LOCAL_CONFIGS_DIR == system_path else "imported"
        for _cfg_file, rel, label in _mcp.iter_user_config_files(
            scan_dir=_mcp.LOCAL_CONFIGS_DIR, system_path=system_path,
            label=local_label,
        ):
            if rel not in seen:
                seen[rel] = label

        if not seen:
            return "No user config files found."

        lines: list[str] = [f"# User config files ({len(seen)})\n"]
        for rel in sorted(seen):
            lines.append(f"- {rel}  ({seen[rel]})")
        lines.append(
            "\nUse read_user_config (filename=...) to read one. "
            "Use search_user_configs to find files by keyword."
        )
        return "\n".join(lines)

    def _handle_list_user_config_sections(self, args: dict[str, Any]) -> str:
        """List the section headers inside one user config file."""
        raw = str(args.get("filename") or args.get("file") or "").strip()
        if not raw:
            return "Please provide a config filename (filename='printer.cfg')."
        ov_content, ov_found = _mcp._overlay_content(raw)
        if ov_found and _mcp._overlay_is_dirty(raw, ov_content):
            headers = self._list_config_sections(ov_content)
            label = ("  (WORKING copy — unsaved drafts/approved edits; "
                     "NOT the saved file)")
            if not headers:
                return f"# {raw}{label}\n# No sections detected."
            lines = [
                f"# {raw}{label}  (section index; file content not attached)",
                "# Sections in this file — read one with "
                "read_user_config(filename=..., section='<name>').\n",
            ]
            lines.extend(f"[{header}]" for header in headers)
            return "\n".join(lines)
        candidate = self._resolve_user_config_file(raw)
        if candidate is None:
            return (
                f'User config file "{raw}" not found. Use list_user_configs to '
                "see available files, or search_user_configs to find them."
            )
        try:
            content = candidate.read_bytes().decode("utf-8", errors="replace")
        except OSError as exc:
            return f"Error reading {candidate.name}: {exc}"
        headers = self._list_config_sections(content)
        if not headers:
            return f"# {candidate.name}  (User Config)\n# No sections detected."
        lines = [
            f"# {candidate.name}  (section index; file content not attached)",
            "# Sections in this file — read one with "
            "read_user_config(filename=..., section='<name>').\n",
        ]
        lines.extend(f"[{header}]" for header in headers)
        return "\n".join(lines)

    def _resolve_user_config_file(self, raw: str) -> Path | None:
        """Resolve a user config filename (exact, then fuzzy) across the local
        and system config directories. Returns the file path or None."""
        stem = Path(raw).stem.lower()

        # Canonical inventory: imported local dir first, then system path.
        files = list(_mcp.iter_user_config_files(
            scan_dir=_mcp.LOCAL_CONFIGS_DIR, system_path=_mcp._system_config_path(),
        ))

        # First try exact match (basename or relative path like
        # configs/my_extra_configs/config.cfg)
        for cfg_file, rel, _label in files:
            if cfg_file.name.lower() == raw.lower() or rel.lower() == raw.lower():
                return cfg_file

        # If no exact match, try fuzzy match
        query_tokens = set(stem.replace("-", " ").replace("_", " ").split())
        for cfg_file, _rel, _label in files:
            file_tokens = set(
                cfg_file.stem.lower().replace("-", " ").replace("_", " ").split()
            )
            if query_tokens and query_tokens <= file_tokens:
                return cfg_file
        return None

    def _handle_read_user_config(self, args: dict[str, Any]) -> str:
        # Accept `file` as an alias — small local models guess the shorter
        # key when the prompt snippet carries only `filename=`.
        raw = str(args.get("filename") or args.get("file") or "").strip()

        # Batch whole-file mode: `files` = list of filenames to read in ONE
        # call (or a comma/newline/JSON-array string in the text protocol).
        files_raw = args.get("files")
        if files_raw:
            names = self._coerce_name_list(files_raw)
            parts: list[str] = []
            missing: list[str] = []
            for name in names:
                ov_content, ov_found = _mcp._overlay_content(name)
                if ov_found and _mcp._overlay_is_dirty(name, ov_content):
                    parts.append(
                        f"# {name}  (WORKING copy — unsaved drafts/"
                        f"approved edits; NOT the saved file)\n"
                        f"# {len(ov_content)} bytes\n\n" + _mcp._cap_whole_file(ov_content)
                    )
                    continue
                candidate = self._resolve_user_config_file(name)
                if candidate is None:
                    missing.append(name)
                    continue
                try:
                    content = candidate.read_bytes().decode("utf-8", errors="replace")
                except OSError as exc:
                    parts.append(f"Error reading {candidate.name}: {exc}")
                    continue
                parts.append(
                    f"# {candidate.name}  (User Config - whole file)\n"
                    f"# {len(content)} bytes\n\n" + _mcp._cap_whole_file(content)
                )
            if missing:
                parts.append(
                    f"User config files not found: {', '.join(missing)}. "
                    "Use list_user_configs to see all files."
                )
            if not parts:
                return (
                    "No user config files matched. Use list_user_configs to see "
                    "all files, or search_user_configs to find them."
                )
            return "\n\n".join(parts)

        if not raw:
            return "Please provide a config filename (filename='printer.cfg')."

        # Working-state overlay first (see module header): during a chat
        # request the staged/approved content is the truth the edit tools
        # just wrote; disk is stale until the user saves. The "unsaved"
        # label is earned — a clean overlay file is the saved file, and
        # serving it through the overlay is byte-identical anyway (live
        # report 2026-09-30).
        ov_content, ov_found = _mcp._overlay_content(raw)
        if ov_found:
            return self._read_user_config_from_text(
                raw, ov_content, args,
                working=_mcp._overlay_is_dirty(raw, ov_content))

        candidate = self._resolve_user_config_file(raw)
        if candidate is None:
            return f'User config file "{raw}" not found. Use search_user_configs to find matching files.'

        try:
            content = candidate.read_bytes().decode("utf-8", errors="replace")
        except OSError as exc:
            return f"Error reading {candidate.name}: {exc}"

        return self._read_user_config_from_text(candidate.name, content, args)

    def _read_user_config_from_text(
        self, display_name: str, content: str, args: dict[str, Any],
        working: bool = False,
    ) -> str:
        """Format one user-config read (section/sections/list/whole modes)
        from already-resolved `content`. `working=True` labels the output
        as the unsaved working copy (chat overlay) instead of the saved
        file (live report 2026-09-27: mixed disk/draft signals sent the
        model chasing renamed-away sections)."""
        list_sections = bool(args.get("list_sections", False))
        section = args.get("section", "").strip()
        whole_file = bool(args.get("whole_file", False))
        sections_raw = args.get("sections")
        src = ("  (WORKING copy — unsaved drafts/approved edits; "
               "NOT the saved file)") if working else ""

        if list_sections:
            headers = self._list_config_sections(content)
            if not headers:
                return f"# {display_name}{src}\n# No sections detected."
            return (
                f"# {display_name}{src}  (section index; file content not attached)\n\n"
                + "\n".join(f"[{header}]" for header in headers)
                + "\n\nRead a section with: read_user_config(filename='<name>', "
                + f"section='{headers[0]}') — or another header above."
            )

        if section:
            section_text = self._extract_config_section(content, section)
            if section_text is None:
                _, candidates = self._locate_config_section(content, section)
                if candidates:
                    # Bare-name fallback was ambiguous (live report 2026-09-27):
                    # list the headers so the model picks one instead of
                    # retrying the same bare name forever.
                    listed = ", ".join(f"[{c}]" for c in candidates)
                    return (
                        f'Multiple sections match "{section}" in '
                        f"{display_name}{src} — read one of: {listed}."
                    )
                bare = section.strip().strip("[]").strip()
                return (
                    f'Section "{section}" not found in {display_name}{src}. '
                    "Use search_user_configs to find the exact filename, or omit "
                    "section to read the whole file."
                    f" If this is a macro, the header is gcode_macro {bare}."
                )
            result = (
                f"# {display_name}{src}  (User Config - section [{section}] partial "
                "context; the file may have more sections)\n\n"
            )
            result += section_text
        elif sections_raw:
            # Batch read: accept a list of section names (or a comma/newline
            # separated string — small local models often pass a string).
            section_names = self._coerce_name_list(sections_raw)
            parts: list[str] = []
            missing: list[str] = []
            ambiguous: list[str] = []
            for name in section_names:
                section_text = self._extract_config_section(content, name)
                if section_text is None:
                    # Round-2 review 2026-09-29: a case-variant collision
                    # resolves to None too — report it as ambiguous with
                    # its candidates, like the single-section path, not
                    # under 'not found' (the retry-loop shape live report
                    # 2026-09-27 added the ambiguity message to stop).
                    _idx, candidates = self._locate_config_section(content, name)
                    if candidates:
                        listed = ", ".join(f"[{c}]" for c in candidates)
                        ambiguous.append(
                            f'Multiple sections match "{name}" — read one of: {listed}'
                        )
                    else:
                        missing.append(name)
                else:
                    parts.append(
                        f"# {display_name}{src} (User Config - section [{name}] partial "
                        "context; the file may have more sections)\n\n" + section_text
                    )
            parts.extend(ambiguous)
            if missing:
                parts.append(
                    f"Sections not found in {display_name}{src}: {', '.join(missing)}. "
                    "Use list_sections: true to see all headers."
                )
            if not parts:
                return (
                    f'No sections matched in {display_name}{src}. '
                    "Use search_user_configs to find the exact filename, or "
                    "list_sections: true to see the headers."
                )
            result = "\n\n".join(parts)
        elif whole_file:
            # Explicit whole-file read (vs the legacy omit-everything default).
            result = (
                f"# {display_name}{src}  (User Config - whole file)\n"
                f"# {len(content)} bytes\n\n"
            )
            result += _mcp._cap_whole_file(content)
        else:
            result = f"# {display_name}{src}  (User Config)\n# {len(content)} bytes\n\n"
            result += _mcp._cap_whole_file(content)

        # Append validation results if available (filtered to the requested
        # section when reading partial context).
        try:
            from parser.config_parser import parse_config
            from parser.validator import validate_config

            parsed = parse_config(content, display_name)
            # AI-loop surface (see _handle_validate): registry scan OFF.
            validation = validate_config(parsed, gcode_registry=False)

            if hasattr(validation, 'errors') and validation.errors:
                wanted = section.strip().strip("[]").lower() if section else None
                all_issues = list(validation.errors)
                if wanted:
                    all_issues = [
                        e for e in all_issues
                        if str(getattr(e, 'section', '')).strip().strip('[]').lower() == wanted
                    ]
                errors = [
                    e for e in all_issues
                    if getattr(e, 'severity', 'error') == 'error' or not hasattr(e, 'severity')
                ]
                warnings = [
                    e for e in all_issues
                    if getattr(e, 'severity', '') == 'warning'
                ]

                parts = []
                if errors:
                    parts.append(f"## Validation Errors ({len(errors)})")
                    for err in errors:
                        loc = f"[{err.section}]" + (f" {err.param}" if err.param else "")
                        parts.append(f"- {loc}: {err.message}")
                if warnings:
                    parts.append(f"## Validation Warnings ({len(warnings)})")
                    for warn in warnings:
                        loc = f"[{warn.section}]" + (f" {warn.param}" if warn.param else "")
                        parts.append(f"- {loc}: {warn.message}")
                if errors or warnings:
                    result += "\n\n---\n" + "\n".join(parts)
        except ImportError:
            pass  # Parser not available

        return result

    def _list_config_sections(self, content: str) -> list[str]:
        """Return all section header names (e.g. 'printer', 'gcode_macro Level_Bed')
        in file order, deduplicated. Mirrors the frontend's findSectionHeaders."""
        headers: list[str] = []
        seen: set[str] = set()
        for line in content.splitlines():
            m = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
            if m:
                header = m.group(1).strip()
                key = header.lower()
                if key not in seen:
                    seen.add(key)
                    headers.append(header)
        return headers

    def _locate_config_section(
        self, content: str, section_name: str
    ) -> tuple[int | None, list[str]]:
        """Resolve a section request to a header line index.

        Returns ``(header_index, [])`` on a unique hit and ``(None, [])``
        when nothing matched. On an *ambiguous* hit it returns
        ``(None, candidates)`` where ``candidates`` holds the distinct full
        headers that matched, so callers can tell 'ambiguous' from 'absent'.

        An EXACT-spelling full-header request wins outright. A wrong-case
        full-header request resolves only when the case-insensitive match
        is unique — a case-variant pair is ambiguity, same rule as the
        edit side's ``_resolve_section_ref`` and the bare-name fallback
        below (final-pass review 2026-09-29: this used to return the first
        hit silently, and read output feeds the model's patch anchors, so
        the surfaces must agree on what an identifier means).
        """
        branch_raw = section_name.strip().strip("[]").strip()
        branch = branch_raw.lower()
        lines = content.splitlines()
        headers: list[str] = []
        for line in lines:
            m = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
            headers.append(m.group(1).strip() if m else "")

        # Full-header comparison: exact spelling first, then a UNIQUE
        # case-insensitive SPELLING (round-2 review 2026-09-29: uniqueness
        # counts distinct spellings like the edit side, not line indices —
        # two verbatim-identical headers are one spelling and resolve).
        for i, header in enumerate(headers):
            if header and header == branch_raw:
                return i, []
        ci_hits = [(i, h) for i, h in enumerate(headers)
                   if h and h.lower() == branch]
        ci_distinct = list(dict.fromkeys(h for _, h in ci_hits))
        if len(ci_distinct) == 1:
            return ci_hits[0][0], []
        if len(ci_distinct) > 1:
            return None, ci_distinct

        # Bare-name fallback (live report 2026-09-27): the chat model addresses
        # a macro by its bare name ('Level_Bed') instead of the full header
        # ('gcode_macro Level_Bed') and then loops on the not-found error.
        # Match the request against each header's LAST whitespace token (the
        # family keyword for '[printer]' is the header itself), casefolded.
        # Resolve ONLY when exactly one section matches — never silently pick
        # one of several.
        if not branch:
            return None, []
        matched: list[tuple[int, str]] = []
        for i, header in enumerate(headers):
            if header and header.split()[-1].casefold() == branch.casefold():
                matched.append((i, header))
        matched_distinct = list(dict.fromkeys(h for _, h in matched))
        if len(matched_distinct) == 1:
            return matched[0][0], []
        return None, matched_distinct

    def _extract_config_section(self, content: str, section_name: str) -> str | None:
        """Return the raw text of one config section: banner comments above the
        header through the last line before the next section header.

        Case-insensitive; accepts 'name' or '[name]'. Mirrors the frontend's
        extractSectionText so tool reads and edit-path section targeting agree.
        Falls back to a unique bare-name match (live report 2026-09-27);
        ambiguous bare names return None rather than guessing.
        """
        header_index, _candidates = self._locate_config_section(content, section_name)
        if header_index is None:
            return None
        lines = content.splitlines()

        end_index = len(lines)
        for i in range(header_index + 1, len(lines)):
            if re.match(r"^\s*\[([^\]]+)\]\s*$", lines[i]):
                end_index = i
                break

        # Walk back over blank + comment lines above the header (banner
        # comments and separators belong to the section visually).
        start_index = header_index
        while start_index > 0:
            previous = lines[start_index - 1].strip()
            if previous == "" or previous.startswith("#"):
                start_index -= 1
            else:
                break

        return "\n".join(lines[start_index:end_index])


    def _handle_validate_config_project(self, args: dict[str, Any]) -> str:
        """Validate the live config project with the full schema engine.

        Mirrors what the app's save-gate sees: seeds come from the native
        config path (or explicit filenames), expands through the shared
        on-disk include closure, then runs validate_project_configs so
        cross-file checks (duplicate singleton sections, TMC header refs)
        and acknowledgement suppression apply exactly as in the UI.
        """
        from services.native_services import (
            load_native_project,
            list_config_files,
        )
        from parser.validator import validate_project_configs

        config_dir = _mcp._system_config_path()
        if not config_dir.is_dir():
            return (
                f"No config directory found at {config_dir} — there are no "
                "config files to validate."
            )

        files_raw = args.get("filenames")
        seed: list[str] = []
        if files_raw:
            names = self._coerce_name_list(files_raw)
            # Resolve through the same fuzzy resolver read_user_config uses,
            # so 'printer' finds printer.cfg the way models expect.
            for name in names:
                resolved = self._resolve_user_config_file(name)
                seed.append(resolved.name if resolved is not None else name)
        else:
            seed = [f["name"] for f in list_config_files(str(config_dir))]

        if not seed:
            return "No config files found to validate."

        try:
            configs, _raw, skipped = load_native_project(config_dir, seed)
        except ValueError as exc:
            return f"Invalid config filename: {exc}"

        if not configs:
            return (
                "None of the requested files exist under "
                f"{config_dir}. Use list_user_configs to see available files."
            )

        # AI-loop surface: registry scan OFF until the edit-tools branch.
        validations = validate_project_configs(configs, gcode_registry=False)

        def _loc(finding: dict) -> str:
            # Findings arrive as to_dict() dicts: keys mirror ValidationError.
            loc = f"[{finding.get('section', '')}]"
            if finding.get("param"):
                loc += f" {finding['param']}"
            if finding.get("line_number"):
                loc += f" (line {finding['line_number']})"
            return loc

        error_files = 0
        warn_files = 0
        parts: list[str] = []
        for filename in sorted(validations):
            result = validations[filename].to_dict()
            findings = result["errors"]
            errs = [f for f in findings if f["severity"] == "error"]
            warns = [f for f in findings if f["severity"] == "warning"]
            infos = [f for f in findings if f["severity"] == "info"]
            if errs:
                error_files += 1
            if warns:
                warn_files += 1
            parts.append(f"## {filename}")
            if not findings:
                parts.append("✅ No active errors, warnings, or info findings.")
            for label, group in (("Errors", errs), ("Warnings", warns), ("Info", infos)):
                if not group:
                    continue
                parts.append(f"### {label} ({len(group)})")
                for f_item in group:
                    parts.append(f"- {_loc(f_item)}: {f_item['message']}")
            parts.append("")

        parts.append(
            f"Project summary: {len(validations)} file(s) validated, "
            f"{error_files} with errors, {warn_files} with warnings."
        )
        if skipped:
            parts.append(
                "Include specs skipped (glob/escaping/missing on disk): "
                + ", ".join(sorted(set(skipped)))
            )
        return "\n".join(parts)
