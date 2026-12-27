"""ProjectState write-ops mixin for the AI draft pipeline (LF-B6 split).

Split out of ``services/ai_draft_project.py``: the ``_op_*`` family that
``ProjectState._apply_raw`` dispatches. ``ProjectState`` inherits this mixin
(``class ProjectState(DraftOpsMixin)``); method bodies are move-only, byte-
identical apart from helper references gained through the owner module
object: the file/section helpers, ``RE_*`` tables and ``_OpError`` /
``_state_error`` stay in ``ai_draft_project`` and are reached as
``_draft.<name>``, so patches on their owner stay live.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath


class DraftOpsMixin:
    """The ``_op_*`` ProjectState methods (moved verbatim)."""

    # -- set_param ---------------------------------------------------------

    def _op_set_param(self, op: dict) -> dict:
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        key = (op.get('key') or '').strip()
        if not key:
            return _draft._state_error(
                'Missing required argument: key — set_param needs '
                'file, op, section, key, value (value is ONE LINE; multi-line '
                'bodies use replace_section)')
        if 'value' not in op:
            return _draft._state_error(
                "Missing required argument: value — set_param needs "
                "file, op, section, key, value (the new value goes in the "
                "'value' field; if you put it in 'new_text' instead, resend "
                "with value). Multi-line bodies use replace_section")
        value = str(op['value'])

        lines = _draft._split_lines(self.files[filename])
        found = _draft._find_section(lines, header)
        if found is None:
            return _draft._state_error(
                f"Section '[{header}]' not found in {filename}."
                + _draft._ambiguous_section_hint(header, lines)
                + _draft._missing_section_hint(self.files, header, filename)
                + " Read the file first or use add_section for a new section."
            )
        header_index, end = found
        body_indent = _draft._default_body_indent(lines, header_index, end)

        active_matches = []
        commented_matches = []
        for scan in range(header_index + 1, end):
            match = _draft.RE_PARAM_LINE.match(lines[scan])
            if match and match.group(2) == key:
                active_matches.append((scan, match))
                continue
            cmatch = _draft.RE_COMMENTED_PARAM_LINE.match(lines[scan])
            if cmatch and cmatch.group(2) == key:
                commented_matches.append((scan, cmatch))

        if active_matches:
            scan, match = active_matches[0]
            indent, sep = match.group(1), match.group(3)
            rest = match.group(4)
            trailing = _draft._extract_trailing_comment(rest)
            value_lines = value.split('\n')
            rendered = [f"{indent}{key}{sep} {value_lines[0]}{trailing}"]
            cont_indent = indent + '    '
            for extra in value_lines[1:]:
                rendered.append(f"{cont_indent}{extra}" if extra else '')
            lines[scan:scan + 1] = rendered
            self.files[filename] = '\n'.join(lines)
            return {'status': 'ok', 'file': filename,
                    'summary': f"set [{header}] {key} = {value_lines[0]}"}

        if commented_matches:
            # A commented-only param is set by uncommenting the line IN
            # PLACE (2026-09-20: the old refusal forced a prose ask-before-
            # edit dance; the approval-card diff is the confirmation now —
            # the user sees the red commented line turn green). Inserting
            # a fresh active line instead would leave a duplicate dormant
            # key behind, so rewrite the commented line itself.
            scan, cmatch = commented_matches[0]
            indent = cmatch.group(1)
            value_lines = value.split('\n')
            rendered = [f"{indent}{key}: {value_lines[0]}"]
            for extra in value_lines[1:]:
                rendered.append(f"{indent}    {extra}" if extra else '')
            lines[scan:scan + 1] = rendered
            self.files[filename] = '\n'.join(lines)
            return {'status': 'ok', 'file': filename,
                    'summary': f"set [{header}] {key} = {value_lines[0]} "
                    "(this uncommented the parameter — it was commented "
                    "out before)"}

        # Insert: after the last real param line of the section body,
        # before trailing comments/blanks.
        insert_at = header_index + 1
        for scan in range(header_index + 1, end):
            match = _draft.RE_PARAM_LINE.match(lines[scan])
            if match and not lines[scan].lstrip().startswith('#'):
                insert_at = scan + 1
        value_lines = value.split('\n')
        rendered = [f"{body_indent}{key}: {value_lines[0]}"]
        for extra in value_lines[1:]:
            rendered.append(f"{body_indent}    {extra}" if extra else '')
        lines[insert_at:insert_at] = rendered
        self.files[filename] = '\n'.join(lines)
        return {'status': 'ok', 'file': filename,
                'summary': f"added [{header}] {key} = {value_lines[0]}"}

    def _op_add_section(self, op: dict) -> dict:
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        body = op.get('text')
        if body is None:
            return _draft._state_error(
                f"add_section needs the section body in 'text' "
                f"(no empty sections -- [{header}] with no parameters does "
                "nothing)."
            )
        if not isinstance(body, str):
            return _draft._state_error('Argument text must be a string')
        if _draft._find_section(self.files[filename].split('\n'), header) is not None:
            return _draft._state_error(
                f"Section '[{header}]' already exists in {filename}. "
                "Use replace_section or set_param to change it."
            )
        # Header-line guard (BULK-04 bank re-run 2026-10-17, same law as
        # replace_section/patch_section): the 'text' of add_section is the
        # BODY of exactly ONE section. A header line inside it — whether
        # the section's own header re-pasted (old duplicate check) or a
        # FOREIGN one — makes Klipper's parser split the file there.
        # Gemma crammed each '[tmc2209 stepper_X]' inside its stepper's
        # 'text': the file survived (Klipper splits on any header), but
        # the changeSet recorded 3 rows for 6 sections, the review pane
        # attributed drivers to steppers, and the honest trace-based
        # coverage criterion counted 3 of 6. One op, one section: extra
        # sections belong in their own ops[] entry.
        for line in body.split('\n'):
            match = _draft.RE_HEADER_LINE.match(line)
            if match:
                found = match.group(1).strip()
                if found == header:
                    return _draft._state_error(
                        f"Argument text must be the section BODY only "
                        f"(no '[{header}]' header line)."
                    )
                return _draft._state_error(
                    f"Argument text must be the body of [{header}] only — "
                    f"it contains a section header line '[{found}]'. "
                    "To add several sections, send one add_section op per "
                    "section in the ops array."
                )
        # New-section TYPE token gate (bug 2026-10-07: an op created
        # '[bed_mesh_calibrate]' — a gcode COMMAND name used as a section
        # header). Klipper resolves a section's type token to a module
        # FILENAME (extras/<token>.py), so a bare unrecognized token can
        # never load; the validator only WARNS about it (genuine plugin
        # sections are KWC's documented blind spot), so the add staged a
        # config that cannot start. Only NEW unrecognized TOKENS are
        # refused: a known type (any WRONG-CASE spelling is left to the
        # validator's section_type_case gate) and a section the project
        # already uses stay legal.
        token = header.split(' ', 1)[0] if header else header
        if token and _draft.get_section_def(token) is None \
                and _draft.get_section_def(token.lower()) is None \
                and not _draft._section_token_is_loadable(token) \
                and not _draft._section_exists_in_project(self.files, header):
            return _draft._state_error(_draft._unknown_section_type_error(token))
        block = [f'[{header}]']
        if body.strip():
            block.extend(body.strip('\n').split('\n'))
        self.files[filename] = _draft._insert_above_save_config(
            self.files[filename], block)
        return {'status': 'ok', 'file': filename, 'summary': f"added section [{header}] to {filename}"}

    def _op_replace_section(self, op: dict) -> dict:
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        body = op.get('text')
        if body is None:
            # A missing 'text' used to default to '' -- a SILENT SECTION
            # WIPE (fullbank edit-tools run 2026-09-14: gemma passed
            # patch-style old_text/new_text with op=replace_section; the
            # handler read only 'text', replaced the body with nothing,
            # and an empty section validates clean, so the corruption
            # reached staging). Emptying a section IS a legitimate
            # move -- but only when the caller says so explicitly.
            return _draft._state_error(
                f"replace_section needs the full new body of [{header}] in "
                "'text' (pass text: \"\" to intentionally empty it). To edit "
                "part of the body, use op=patch_section with old_text/new_text."
            )
        if not isinstance(body, str):
            return _draft._state_error('Argument text must be a string')
        lines = _draft._split_lines(self.files[filename])
        found = _draft._find_section(lines, header)
        if found is None:
            return _draft._state_error(
                f"Section '[{header}]' not found in {filename}."
                + _draft._ambiguous_section_hint(header, lines)
                + _draft._missing_section_hint(self.files, header, filename)
                + " Read the file first."
            )
        header_index, end = found
        # Keep the section's trailing blank-line gutter before the next header.
        tail: list[str] = []
        scan = end
        while scan - 1 > header_index and not lines[scan - 1].strip():
            tail.insert(0, lines[scan - 1])
            scan -= 1
        inner_end = scan
        body_stripped = body.strip('\n')
        # Header guard (BULK bank run 2026-10-17): ANY header line in the
        # body corrupts the file. A FOREIGN header nests a new section
        # inside this one; a repeat of the section's OWN header splits it
        # in two, and both raw parsers merge the halves last-wins
        # (Klipper is strict=False) — so the damaged file can even
        # validate clean while silently re-ordering definitions (BULK-01
        # staged 6 duplicated [header] lines this way, e.g.
        # text='# purpose\n[printer]\nkinematics:...' whose second
        # '[printer]' survived because only the FIRST line is stripped).
        # The own-header exemption below therefore applies ONLY to the
        # leading line.
        body_lines_pre = body_stripped.split('\n')
        for pos, line in enumerate(body_lines_pre):
            match = _draft.RE_HEADER_LINE.match(line)
            if not match:
                continue
            found_hdr = match.group(1).strip()
            if found_hdr == header and pos == 0:
                continue  # leading own header: stripped below, as models habitually send it
            return _draft._state_error(
                f"Argument text must contain only the body of [{header}] "
                f"(found header line '[{found_hdr}]' at body line {pos + 1}"
                + (f" — a repeated '[{header}]' makes both parsers MERGE the two "
                   f"halves and the first one's params are silently shadowed. "
                   f"Send the body exactly ONCE with NO header line (a purpose "
                   f"comment as the first body line is fine); "
                   f"op='add_section' creates new sections, not "
                   f"replace_section."
                   if found_hdr == header else
                   f"). op='add_section' creates new sections — never embed "
                   f"a '[...]' header inside another section's body.")
            )
        # A text that OPENS with the section's own header (models habitually
        # include it) is the body-plus-header shape, not body-only. Strip
        # one leading header line -- without this, keeping the header in the
        # body duplicates '[header]' in the file, and the FIRST duplicate
        # swallows the section at validate time, so the real content
        # silently disappears (r2 TRIDENT-15: staged [idle_timeout] read
        # back empty and validation stayed silent).
        if new_body_pre := body_stripped:
            first = _draft.RE_SECTION_HEADER.match(new_body_pre.split('\n')[0])
            if first and first.group(1).strip() == header:
                rest_lines = new_body_pre.split('\n')[1:]
                body_stripped = '\n'.join(rest_lines).strip('\n')
        new_body = body_stripped.split('\n') if body_stripped else []
        # (2026-09-20: the comment-boundary refusal was removed — comment
        # status flips are applied as-told and surface in the approval-
        # card diff, which is the user's confirmation.)
        old_body_lines = lines[header_index + 1:inner_end]
        lines[header_index + 1:inner_end] = new_body
        self.files[filename] = '\n'.join(lines)
        summary = f"replaced body of [{header}] in {filename}"
        # Dropped-parameter warning (tnf-s1 r2 2026-09-19): replace_section
        # owns the ENTIRE body, so a model that writes a partial body (the
        # gcode: block alone) silently wipes every other param it had
        # staged or that existed — timeout: 300 vanished right after
        # set_param had staged it, with zero feedback. Semantics stay
        # as-told; the success output now names what disappeared so the
        # model can resend a full body on the next turn (intentional
        # deletions: the user just sees it in the diff anyway).
        old_top = self._top_level_keys(old_body_lines)
        new_top = self._top_level_keys(new_body)
        lost = sorted(old_top - new_top)
        if lost:
            summary += (
                f" — WARNING: {[k for k in lost]} existed in the previous "
                f"body and is GONE from your replacement. If unintentional, "
                f"resend replace_section with the FULL new body including "
                f"them.")
        return {'status': 'ok', 'file': filename, 'summary': summary}

    def _op_delete_section(self, op: dict) -> dict:
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        lines = _draft._split_lines(self.files[filename])
        found = _draft._find_section(lines, header)
        if found is None:
            return _draft._state_error(
                f"Section '[{header}]' not found in {filename}."
                + _draft._ambiguous_section_hint(header, lines)
                + _draft._missing_section_hint(self.files, header, filename))
        header_index, end = found
        while end > header_index + 1 and not lines[end - 1].strip():
            end -= 1
        del lines[header_index:end]
        # Cap the blank run left at the splice point at the file's own
        # separator style (was: file-wide blank-line collapse, which
        # squashed blanks in sections this op never touched).
        _draft._splice_blank_gutter(lines, header_index)
        self.files[filename] = '\n'.join(lines)
        return {'status': 'ok', 'file': filename, 'summary': f"deleted section [{header}] from {filename}"}

    def _op_move_section(self, op: dict) -> dict:
        """Move ONE section, body byte-exact, from this file into to_file.

        ``rename_section`` taught the lesson: a composite intent expressed
        as delete + re-add forces the MODEL to retype the body, and models
        drop comments, commented-out blocks and whitespace, and can finish
        one half while confabulating the other. Live probe 2026-10-20
        (qwen3.8-27b, "move all my fans"): it copied
        [fan_generic Aux_Fan] into the new file, never staged the delete
        from aux_fan.cfg, silently dropped two commented blocks, and
        reported success. Here the SERVER carries the text, so both halves
        are exact and land together — or neither does.

        Target: an existing project file (resolved case-insensitively, like
        every other file ref) or a NEW file created here, in which case the
        include directive rides out exactly as ``new_file``'s does
        (2026-10-12 law: a file nothing includes is silently dead). A
        target that already has the section is refused — Klipper will not
        load duplicate sections, which is what a half-applied copy leaves.
        """
        src = self._require_file(op.get('file'))
        header = self._require_header(op)
        to_raw = str(op.get('to_file') or '').strip()
        if not to_raw:
            raise _draft._OpError(
                "Missing required argument: to_file — the file the section "
                "moves INTO (created if it does not exist), e.g. 'fans.cfg'")
        dst = _draft._resolve_file_ref(to_raw, self.files)
        created = dst is None
        if created:
            dst = str(PurePosixPath(to_raw.replace('\\', '/')))
            if not dst or dst.endswith('/'):
                return _draft._state_error(f"to_file '{to_raw}' is not a file name")
        if dst == src:
            return _draft._state_error(
                f"move_section: '{src}' is both source and target — use "
                "rename_section to rename a section in place.")
        src_lines = _draft._split_lines(self.files[src])
        found = _draft._find_section(src_lines, header)
        if found is None:
            return _draft._state_error(
                f"Section '[{header}]' not found in {src}."
                + _draft._ambiguous_section_hint(header, src_lines)
                + _draft._missing_section_hint(self.files, header, src))
        header_index, end = found
        # Same gutter trim as delete_section: the block is the section's own
        # lines, byte-exact, without the blank run that separated it.
        while end > header_index + 1 and not src_lines[end - 1].strip():
            end -= 1
        block = list(src_lines[header_index:end])
        dst_text = self.files.get(dst, '')
        # Case-folded (round-1 review 2026-10-25, L6): every other
        # existence test in the module folds case (_resolve_section_ref,
        # _section_exists_in_project, _resolve_file_ref), and the engine's
        # section resolution is case-insensitive — so a dst holding
        # [FAN_GENERIC first_fan] IS this section and must refuse the
        # move, not duplicate it into a twin resolution can no longer tell
        # apart. _find_section stays strict for placement scans.
        if not created and any(
                (hm := _draft.RE_SECTION_HEADER.match(line))
                and hm.group(1).strip().casefold() == header.casefold()
                for line in _draft._split_lines(dst_text)):
            return _draft._state_error(
                f"Section '[{header}]' already exists in {dst} — moving it "
                "would duplicate the section, and Klipper refuses to load "
                "duplicate sections.")
        # Remove from the source …
        del src_lines[header_index:end]
        _draft._splice_blank_gutter(src_lines, header_index)
        self.files[src] = '\n'.join(src_lines)
        # … and place it in the target.
        if created:
            self.files[dst] = '\n'.join(block) + '\n'
        else:
            self.files[dst] = _draft._insert_above_save_config(dst_text, block)
        outcome = {'status': 'ok', 'file': dst, 'move_from': src,
                   'created': created,
                   'summary': f"moved section [{header}] from {src} to {dst}"}
        if created:
            already = False
            for other in sorted(self.files):
                if other == dst:
                    continue
                for _, path in _draft._include_lines(_draft._split_lines(self.files[other])):
                    if _draft._include_resolves_to(path, other, dst):
                        outcome['summary'] += (
                            f" — [include {path}] already present in {other}")
                        already = True
                        break
                if already:
                    break
            if not already:
                outcome['needs_include'] = dst
        return outcome

    def _op_rename_section(self, op: dict) -> dict:
        """Rewrite a section's HEADER line, body untouched (byte-stable).

        Rename requests (macro or section) previously required the model
        to improvise delete+re-add — two approval cards, re-typed body
        (dropped params, mangled indentation), and a dangling-reference
        window between the cards. This op is the single-call path: only
        the header line changes, so the body survives exactly as-is and
        the whole rename rides ONE card.

        Family-prefix inheritance (live report 2026-09-26): asked to
        "rename the gcode macro Level_Bed to level_bed1", the model sends
        new_section='level_bed1' — the NAME only, not a header — and the
        op happily wrote '[level_bed1]', a section Klipper knows nothing
        about. A Klipper header is 'family' or 'family name' (the family
        is the first token, e.g. 'gcode_macro' in 'gcode_macro Level_Bed').
        So when new_section carries no space (no family of its own) and
        the SOURCE header has one, the source family is prefixed to the
        new name; the user's casing for the name part is preserved
        exactly as typed. A full header in new_section is honored
        verbatim (family switches included) — pass the full header to
        override. Headers without a family stay bare: no family is ever
        invented.
        """
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        new_raw = (op.get('new_section') or '').strip()
        if not new_raw:
            return _draft._state_error(
                "Missing required argument: new_section — the new header "
                "without brackets, e.g. 'gcode_macro PRINT_START'")
        new_header = new_raw.strip('[]').strip()
        if not new_header:
            return _draft._state_error(
                f"new_section '{new_raw}' is not a section header")
        # Inherit the source header's family for a bare new name (see
        # docstring). Everything below — include guard, no-op, duplicate
        # lookup, written header, summary — works on this FINAL header.
        inherited_family = False
        if ' ' not in new_header and ' ' in header:
            new_header = f"{header.split(' ', 1)[0]} {new_header}"
            inherited_family = True
        if new_header == 'include' or new_header.startswith('include '):
            return _draft._state_error(
                "Cannot rename a section to '[include ...]' — include "
                "lines are managed with add_include / remove_include / "
                "comment_include.")
        if new_header == header:
            return _draft._state_error(
                f"Section '[{header}]' is already named '[{new_header}]'.")
        lines = _draft._split_lines(self.files[filename])
        found = _draft._find_section(lines, header)
        if found is None:
            return _draft._state_error(
                f"Section '[{header}]' not found in {filename}."
                + _draft._ambiguous_section_hint(header, lines)
                + _draft._missing_section_hint(self.files, header, filename))
        if _draft._find_section(lines, new_header) is not None:
            return _draft._state_error(
                f"Section '[{new_header}]' already exists in {filename} — "
                "rename would create a duplicate. Delete or rename that "
                "section first, or use replace_section on it instead.")
        header_index, _end = found
        # RE_SECTION_HEADER anchors ']' to EOL, so a matched header line
        # carries no trailing comment — replacing the whole line is safe.
        lines[header_index] = f'[{new_header}]'
        self.files[filename] = '\n'.join(lines)
        summary = (f"renamed section '[{header}]' to '[{new_header}]' "
                   f"in {filename}")
        if inherited_family:
            # Tells the model what header it actually created, so the
            # next turn reasons about the real section name.
            summary += ' (inherited family prefix from the original section)'
        return {'status': 'ok', 'file': filename, 'summary': summary,
                # Structured keys for the chat layer: a macro rename
                # leaves STALE CALLERS behind (unknown_gcode advisories);
                # ai_edit_tools uses these to append the fix-them
                # directive without parsing prose.
                'renamed_from': header, 'renamed_to': new_header}

    def _op_comment_section(self, op: dict) -> dict:
        """Disable a whole section: '#' the [header] line and every
        non-blank body line in ONE staged card (2026-09-28 toolset gap:
        patch_section could only comment the BODY, leaving an active
        header over a dead block, and the [header] line itself was out
        of reach — Klipper still parses '[foo]' + commented body as a
        (zero-param, usually invalid) section).

        Blank lines stay blank. Lines that are already comments gain a
        second '#' — that is intentional: uncomment_section reverses
        exactly one '#' level, so a comment/uncomment round trip is
        lossless."""
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        lines = _draft._split_lines(self.files[filename])
        found = _draft._find_section(lines, header)
        if found is None:
            commented = self._find_commented_section(lines, header)
            if commented is not None:
                return _draft._state_error(
                    f"Section '[{header}]' in {filename} is ALREADY "
                    "commented out. To restore it use "
                    "op='uncomment_section'.")
            return _draft._state_error(
                f"Section '[{header}]' not found in {filename}."
                + _draft._ambiguous_section_hint(header, lines)
                + _draft._missing_section_hint(self.files, header, filename))
        header_index, end = found
        # Boundary clamp: _find_section's end stops only at ACTIVE headers,
        # so a dormant '#[other]' block directly below would get swallowed
        # and double-#'-d (and uncomment_section's own boundary scan would
        # then strand it). Never touch another section's commented block.
        re_other_commented = re.compile(r'^#\s*\[([^\]]+)\]')
        for scan in range(header_index + 1, end):
            m = re_other_commented.match(lines[scan])
            if m and m.group(1).strip() != header:
                end = scan
                break
        count = 0
        for scan in range(header_index, end):
            if lines[scan].strip():
                lines[scan] = '#' + lines[scan]
                count += 1
        self.files[filename] = '\n'.join(lines)
        return {'status': 'ok', 'file': filename,
                'summary': f"commented out section '[{header}]' in "
                           f"{filename} ({count} lines, header included)"}

    def _op_uncomment_section(self, op: dict) -> dict:
        """Re-enable a commented-out section: strip ONE leading '#' from
        the '#[header]' line and each non-blank body line (mirrors
        comment_section exactly). A body line that was a plain comment
        before the block was commented ('## old note') correctly becomes
        '# old note' again. Refuses when the block contains no commented
        content to strip and the section is already active."""
        filename = self._require_file(op.get('file'))
        header = self._require_header(op)
        lines = _draft._split_lines(self.files[filename])
        found = self._find_commented_section(lines, header)
        if found is None:
            active = _draft._find_section(lines, header)
            if active is not None:
                return _draft._state_error(
                    f"Section '[{header}]' in {filename} is not "
                    "commented out — it is already active.")
            return _draft._state_error(
                f"No commented-out section '[{header}]' found in "
                f"{filename}." + _draft._missing_section_hint(self.files, header,
                                                       filename))
        header_index, end = found
        # Strip EXACTLY one leading '#' (no space-eating): comment_section
        # prepends bare '#', so '#    G28' must restore to '    G28' with
        # its original indent, and '## old note' to '# old note'. Eating
        # an optional space here shifted every restored line one column
        # left (round-trip lossiness caught by unit test, 2026-09-28).
        re_strip = re.compile(r'^(\s*)#(.*)$')
        count = 0
        for scan in range(header_index, end):
            if not lines[scan].strip():
                continue
            match = re_strip.match(lines[scan])
            if match:
                lines[scan] = match.group(1) + match.group(2)
                count += 1
        # Guard: a section whose header lost its '#' but whose body had
        # no commented content would silently keep dead params; the
        # re-parse below cannot happen here, so assert the header is now
        # a plain header line.
        if not _draft.RE_SECTION_HEADER.match(lines[header_index]):
            return _draft._state_error(
                f"uncomment_section could not restore '[{header}]' in "
                f"{filename} — the header line is not a section header "
                "after stripping '#'.")
        self.files[filename] = '\n'.join(lines)
        return {'status': 'ok', 'file': filename,
                'summary': f"uncommented section '[{header}]' in "
                           f"{filename} ({count} lines restored)"}

    def _op_patch_section(self, op: dict) -> dict:
        filename = self._require_file(op.get('file'))
        # Include-line misroute (live KAMP trace 2026-09-20): models
        # delete/comment top-of-file '[include ...]' lines by calling
        # patch_section with an empty section — which has no named section
        # to anchor on. A generic 'missing section' error reads as "the
        # tools can't do this"; name the right op instead. Fires ONLY
        # on an empty section: an old_text that merely contains
        # '[include' inside a real named section stays patchable (macro
        # text quoting that string is legal).
        old_probe = op.get('old_text') or ''
        if not (op.get('section') or '').strip() and isinstance(old_probe, str) \
                and '[include' in old_probe:
            return _draft._state_error(
                "patch_section edits inside a named section; '[include ...]' "
                "lines live outside sections. To disable an include line "
                "use op='comment_include' (keeps it as '#[include ...]'), "
                "to delete it use op='remove_include' — both take "
                "target_file=<path inside the include brackets>. One op "
                "per include line.")
        # Commented-HEADER misroute (COMMENT-02 gemma trace 2026-09-28):
        # asked to restore '#[temperature_sensor Raspberry_Pi]', the model
        # anchored the whole commented block as old_text inside an ACTIVE
        # section — where it can never match (a '#[...]' block is its own
        # dormant section, invisible to _find_section). The generic
        # anchor-miss dumped the WRONG section's body and the loop died.
        # A commented header can never be patch body: name the dedicated
        # ops instead (same correction pattern as the include misroute).
        # Scoped (2026-09-28 review): fires only when the anchored
        # '#[header]' actually EXISTS commented-out in this file — a
        # macro body legitimately containing a literal '#[...]' comment
        # line stays patchable when no such dormant section exists.
        first_line = old_probe.lstrip('\n \t')
        if first_line.startswith('#['):
            hdr_m = re.match(r'#+\s*\[([^\]]+)\]', first_line)
            hdr = hdr_m.group(1).strip() if hdr_m else ''
            if hdr and self._find_commented_section(
                    _draft._split_lines(self.files[filename]), hdr):
                return _draft._state_error(
                    f"patch_section cannot edit the commented-out header "
                    f"'#[{hdr}]' — a commented section is not part of any "
                    f"section's body. To restore the whole block use "
                    f"op='uncomment_section' with section='{hdr}'; to keep "
                    f"it disabled leave it as-is. Individual commented "
                    f"lines are only patchable after the block is "
                    f"uncommented.")
        header = self._require_header(op)
        old_text = op.get('old_text')
        new_text = op.get('new_text')
        if not isinstance(old_text, str) or not old_text:
            return _draft._state_error('Missing required argument: old_text (quote lines exactly as read returned them)')
        if not isinstance(new_text, str):
            return _draft._state_error('Missing required argument: new_text')
        # Header guard (BULK-04 bank run 2026-10-17): new_text smuggled
        # SIX new '[stepper_x]...[tmc2209 stepper_z]' sections inside
        # [printer]'s body and the op reported success. A raw column-0
        # '[...]' line can never legally exist inside a section's body
        # scope (the parser would have ended the section there), so any
        # header line in new_text is corruption by construction.
        # Own-header ANCHOR exemption (BULK-05 bank autopsies
        # 2026-10-24): the bulk comment-sweep re-emits the section's own
        # header because there is nothing body-anchored to quote — and
        # for body-less sections ([pause_resume]) the header is the ONLY
        # anchor that exists. When old_text IS exactly the own header
        # line, the op is an unambiguous insert after the header (same
        # habit replace_section already strips), so the remainder of
        # new_text (header itself optional) is inserted directly after
        # it. A FOREIGN header line anywhere, or the own header at a
        # non-leading position, stays refused (BULK-04/BULK-01
        # corruption classes unchanged).
        old_stripped = old_text.strip()
        old_hdr_m = _draft.RE_SECTION_HEADER.match(old_stripped)
        old_is_own_header = bool(
            old_hdr_m and old_hdr_m.group(1).strip() == header)
        if old_hdr_m and not old_is_own_header:
            # Anchor is a header but names a DIFFERENT section than the
            # op — patching it into [{header}] would duplicate the
            # anchor header inside this body (BULK-01 merge class).
            # Name the mismatch instead of the generic new_text guard.
            return _draft._state_error(
                f"old_text anchor '[{old_hdr_m.group(1).strip()}]' is the "
                f"header of a different section, not [{header}] — "
                f"patch_section edits INSIDE [{header}] only. Re-send the "
                f"op with section='{old_hdr_m.group(1).strip()}' to edit "
                f"that section, or anchor on its body lines.")
        if old_is_own_header and old_text == new_text:
            return _draft._state_error(
                f"patch_section made NO change: old_text and new_text are "
                f"identical. To add a comment after the header, new_text "
                f"must be the header line PLUS the new comment line(s).")
        if old_is_own_header and old_text != new_text:
            # The anchor line itself is replaced, so own-header lines in
            # new_text cannot duplicate it — only FOREIGN headers can
            # corrupt. Own headers pass anywhere; foreign -> the guard.
            # Detection is parser-aligned (RE_HEADER_LINE, L3): an
            # indented or trailing-commented header splits the file just
            # the same, so it must be judged here too.
            new_lines_pre = new_text.split('\n')
            if not any(
                    (m := _draft.RE_HEADER_LINE.match(l))
                    and m.group(1).strip() != header
                    for l in new_lines_pre):
                insert_body = [l for l in new_lines_pre
                               if not ((hm := _draft.RE_HEADER_LINE.match(l))
                                       and hm.group(1).strip() == header)]
                if not any(s.strip() for s in insert_body):
                    # L5: new_text was ONLY header lines — after dropping
                    # them nothing would be inserted, yet the branch below
                    # would report 'patched' on a byte-identical file. A
                    # patch that changes nothing must say so (same law as
                    # the old_text == new_text no-op above).
                    return _draft._state_error(
                        f"patch_section made NO change: new_text contains "
                        f"only section-header line(s) — nothing would be "
                        f"inserted into [{header}]. Add the comment or body "
                        f"line(s) you actually want after the header.")
                lines = _draft._split_lines(self.files[filename])
                found = _draft._find_section(lines, header)
                if found is None:
                    return _draft._state_error(
                        f"Section '[{header}]' not found in {filename}."
                        + _draft._ambiguous_section_hint(header, lines)
                        + _draft._missing_section_hint(self.files, header, filename)
                        + " Read the file first."
                    )
                header_index, end = found
                section_lines = lines[header_index + 1:end]
                lines[header_index + 1:end] = insert_body + section_lines
                self.files[filename] = '\n'.join(lines)
                return {'status': 'ok', 'file': filename,
                        'summary': f"patched [{header}] in {filename}"}
        for line in new_text.split('\n'):
            m_hdr = _draft.RE_HEADER_LINE.match(line)
            if m_hdr:
                return _draft._state_error(
                    f"new_text must not contain a section header "
                    f"('[{m_hdr.group(1).strip()}]') — patch_section edits "
                    f"INSIDE [{header}] only. To create a new section use "
                    f"op='add_section' (one per section, or list them in one "
                    f"ops=[...] batch).")

        lines = _draft._split_lines(self.files[filename])
        found = _draft._find_section(lines, header)
        if found is None:
            return _draft._state_error(
                f"Section '[{header}]' not found in {filename}."
                + _draft._ambiguous_section_hint(header, lines)
                + _draft._missing_section_hint(self.files, header, filename)
                + " Read the file first."
            )
        # No-op guard (live report 2026-09-26): a rename attempt landed as
        # patch_section with old_text == new_text; the string replace
        # "succeeded" and the op reported 'patched [...]' while the file
        # stayed byte-identical — a FALSE success the model relayed to
        # the user ("patched [controller_fan _stepper_fan]" for a rename
        # that never happened). A patch that changes nothing must say so,
        # and name the real tool for the most common no-op shape.
        if old_text == new_text:
            # COMMENT-06 gemma r3 trace 2026-10-12: when the identical
            # text is a '#'-prefixed line, the model's real intent was
            # almost certainly an UNCOMMENT and the rename_section
            # pointer misdirected it (3 identical retries, then it told
            # the user the commented line was "preserved"). Name the
            # uncomment shape directly instead of the rename pointer.
            if old_text.lstrip().startswith('#'):
                return _draft._state_error(
                    f"patch_section made NO change: old_text and new_text "
                    f"are identical. If you meant to UNCOMMENT the line, "
                    f"new_text must be old_text WITHOUT the leading '#' "
                    f"(keep everything else the same, including leading "
                    f"whitespace). Call again with new_text = the line "
                    f"minus the '#'."
                )
            return _draft._state_error(
                f"patch_section made NO change: old_text and new_text are "
                f"identical. To rename the section itself use "
                f"op='rename_section' with new_section=<new header>; "
                f"otherwise quote the lines you actually want to change."
            )
        header_index, end = found
        section_lines = lines[header_index + 1:end]
        section_text = '\n'.join(section_lines)
        # (2026-09-20: the comment-boundary refusals — anchoring inside a
        # commented param line, and '#' status crossings between
        # old_text/new_text — were removed. Comment flips and dormant-
        # text edits are applied as-told; the approval-card diff shows
        # the red commented line turning green, and the user's approval
        # is the confirmation. The old two-step refusal pushed the model
        # into prose asks with no tool call, which read as a broken
        # edit flow.)
        occurrences = _draft._count_substring_occurrences(section_text, old_text)
        if occurrences == 1:
            patched = section_text.replace(old_text, new_text, 1)
        elif occurrences > 1:
            return _draft._state_error(
                f"old_text matches {occurrences} places in [{header}] — quote MORE "
                "context lines so the target is unique.",
                sectionText=section_text,
            )
        else:
            # Indent-tolerant line-anchored fallback: the model's quote
            # matched modulo leading whitespace (one round-trip cheaper).
            match_range = _draft._find_indent_tolerant(section_lines, old_text)
            if match_range is None:
                return _draft._state_error(
                    f"old_text not found in [{header}] of {filename}. The section's "
                    "CURRENT text follows — quote lines exactly as they appear here:\n"
                    f"---\n{section_text}\n---",
                    sectionText=section_text,
                )
            start, stop = match_range
            new_lines = _draft._reindent_like(new_text, section_lines[start])
            lines[header_index + 1 + start:header_index + 1 + stop] = new_lines
            self.files[filename] = '\n'.join(lines)
            found2 = _draft._find_section(lines, header)
            new_body = lines[found2[0] + 1:found2[1]] if found2 else []
            return {'status': 'ok', 'file': filename,
                    'summary': f"patched [{header}] in {filename}"
                    + self._drop_warning(section_lines, new_body)}
        patched_lines = patched.split('\n')
        lines[header_index + 1:end] = patched_lines
        self.files[filename] = '\n'.join(lines)
        return {'status': 'ok', 'file': filename,
                'summary': f"patched [{header}] in {filename}"
                + self._drop_warning(section_lines, patched_lines)}

    # -- files & includes ---------------------------------------------------

    def _op_new_file(self, op: dict) -> dict:
        filename = (op.get('file') or '').strip()
        if not filename:
            return _draft._state_error('Missing required argument: file')
        # Final-pass review 2026-09-29 + rounds 2/3: existence keys on the
        # NORMALIZED full relative path (backslashes folded, '.' segments
        # dropped, casefolded), so case variants ('Printer.cfg') and path
        # aliases ('./printer.cfg', './/printer.cfg', '.\\printer.cfg')
        # all land on the real key and refuse instead of staging a
        # sibling. A BARE request whose name matches an existing file's
        # basename is refused too — every other op would resolve it there
        # via _resolve_file_ref, so creating a second spelling is never
        # the move. Two DIFFERENT directories with the same basename are
        # two files (round-3: _resolve_file_ref's basename fallback
        # over-reached and refused 'other/park.cfg' because
        # 'macros/park.cfg' existed).
        def _norm(p: str) -> str:
            return str(PurePosixPath(p.replace('\\', '/'))).casefold()

        wanted = _norm(filename)
        same_path = [f for f in self.files if _norm(f) == wanted]
        bare_wanted = '/' not in wanted
        same_base = ([] if not bare_wanted else
                     [f for f in self.files
                      if PurePosixPath(_norm(f)).name == wanted])
        existing = same_path or same_base
        if existing:
            real = sorted(existing)[0]
            return _draft._state_error(
                f"File '{filename}' already exists"
                + (f" as '{real}'" if real != filename else '')
                + ". config_write creates NEW files only; "
                "edit existing files with set_param/patch_section/replace_section."
            )
        content = op.get('content', '')
        if not isinstance(content, str):
            return _draft._state_error('Argument content must be a string')
        self.files[filename] = content if content.endswith('\n') or not content else content + '\n'
        # Include nudge (Sir 2026-10-12): a created file with no
        # [include] line is a silently dead file — Klipper never reads
        # it, and the validator does NOT flag orphan files (same class
        # as dangling includes). Tool RESULTS move local models far more
        # than tool descriptions (which already mention add_include and
        # demonstrably don't get followed), so the model-facing result
        # carries an imperative directive. It rides as a structured
        # field — rendered ONLY in the model-facing content paths
        # (_lean_success_content / format_approval_result), never in the
        # UI summary — exactly like the rename stale-caller directive.
        for other in sorted(self.files):
            if other == filename:
                continue
            for _, path in _draft._include_lines(_draft._split_lines(self.files[other])):
                if _draft._include_resolves_to(path, other, filename):
                    return {'status': 'ok', 'file': filename, 'created': True,
                            'summary': f"created new file {filename} — "
                                       f"[include {path}] is already present "
                                       f"in {other}, no include needed"}
        return {'status': 'ok', 'file': filename, 'created': True,
                'summary': f"created new file {filename}",
                'needs_include': filename}

    def _op_delete_file(self, op: dict) -> dict:
        filename = self._require_file(op.get('file'))
        if filename.lower() == 'printer.cfg':
            return _draft._state_error("printer.cfg is the root config and cannot be deleted.")
        # Dangling-include guard (audit 2026-09-20): deleting an included
        # file left '[include <file>]' behind in the includer, and the
        # validator does NOT flag dangling includes — the staged config
        # would not even start Klipper, with nothing naming the cause.
        # Match by basename: includes are relative paths and the project
        # store keys files by name.
        for other in sorted(self.files):
            if other == filename:
                continue
            for _, path in _draft._include_lines(_draft._split_lines(self.files[other])):
                if path == filename or PurePosixPath(path).name == filename:
                    return _draft._state_error(
                        f"Cannot delete {filename}: it is still included "
                        f"([include {path}] in {other}). Remove the "
                        "include first: config_edit op='remove_include', "
                        f"file='{other}', target_file='{path}' (or "
                        "op='comment_include' to keep the line disabled).")
        del self.files[filename]
        return {'status': 'ok', 'file': filename, 'summary': f"deleted file {filename}"}

    def _op_add_include(self, op: dict) -> dict:
        target = (op.get('target_file') or '').strip()
        if not target:
            return _draft._state_error('Missing required argument: target_file')
        in_file = self._require_file(op.get('file') or 'printer.cfg')
        if target == in_file:
            # Klipper resolves includes into one namespace; a file
            # including itself is a circular load error the validator
            # does NOT flag (live 9b r2 finding: model passed
            # target_file=printer.cfg and the op accepted it).
            return _draft._state_error(
                f"A file cannot include itself ({in_file}). Include the NEW "
                f"file's name (e.g. target_file='park_macros.cfg'), not the "
                f"file the include line is written into."
            )
        lines = _draft._split_lines(self.files[in_file])
        header = f"include {target}"
        # Duplicate guard: './x' and 'x' resolve to the SAME file in
        # Klipper (includes are config-dir relative), so an exact-string
        # check let a double-load slip past when the existing line was
        # e.g. '[include ./KAMP/x.cfg]' (KAMP writes that shape).
        # Basename is NOT folded here: same-named files in different
        # dirs are genuinely distinct for an add.
        target_norm = target.removeprefix('./')
        for _, path in _draft._include_lines(lines):
            if path == target or path.removeprefix('./') == target_norm:
                return _draft._state_error(
                    f"[include {path}] already present in {in_file}.")
        # Placement convention (Sir dogfood 2026-09-25): the old code
        # reused the SECTION inserter (EOF / above-banner), dropping the
        # line at the very bottom of printer.cfg. Klipper convention puts
        # includes at the top, together.
        banner = _draft._save_config_start(lines)
        active_includes = [t for t in _draft._include_lines(lines) if t[0] < banner]
        if not self.files[in_file].strip():
            # Empty/whitespace-only file: replace the (empty) line list.
            # Review fix 2026-09-26: this branch used to write
            # self.files directly, but the join at the end of the method
            # rebuilt the text from the PRE-edit `lines` and silently
            # reverted the include while still reporting status 'ok'.
            lines = [f'[{header}]']
        elif active_includes:
            # Join the existing block: directly after the last include.
            idx = active_includes[-1][0] + 1
            lines[idx:idx] = [f'[{header}]']
        else:
            # No includes yet: top of file, after any leading
            # header comments/blank lines, before the first real
            # section — and never at/below the SAVE_CONFIG banner.
            idx = 0
            while idx < banner:
                stripped = lines[idx].strip()
                if stripped and not stripped.startswith('#'):
                    break
                idx += 1
            lines[idx:idx] = [f'[{header}]', '']
        self.files[in_file] = '\n'.join(lines)
        return {'status': 'ok', 'file': in_file, 'summary': f"added [include {target}] to {in_file}"}

    def _op_comment_include(self, op: dict) -> dict:
        """Disable an include WITHOUT deleting it: [include x.cfg] ->
        #[include x.cfg]. The comment-out idiom Klipper users ask for
        ('stop loading sensorless.cfg') -- delete would destroy the line
        and its re-enable hint (fullbank ON run 2026-09-14 TRIDENT-04:
        with no op for this the model honestly reported the gap)."""
        target = (op.get('target_file') or '').strip()
        if not target:
            return _draft._state_error('Missing required argument: target_file')
        in_file = self._require_file(op.get('file') or 'printer.cfg')
        if target == in_file:
            return _draft._state_error(
                f"A file cannot include (or comment) itself ({in_file}). "
                f"Pass the INCLUDED file's name in target_file.")
        lines = _draft._split_lines(self.files[in_file])
        idx, path, err = _draft._find_include_target(lines, target, in_file)
        if err is not None:
            # A commented-out '#[include x.cfg]' is invisible to the
            # resolver (it scans active headers only) — report it as
            # already commented rather than 'not present'.
            for line in lines:
                stripped = line.strip()
                if stripped.startswith('#') and _draft._include_target_matches(
                        target, stripped.lstrip('#').strip()
                        .removeprefix('[').removesuffix(']')
                        .removeprefix('include ').strip()):
                    return _draft._state_error(
                        f"[include {target}] is already commented out in "
                        f"{in_file}.")
            return err
        assert idx is not None and path is not None
        lines[idx] = '#' + lines[idx].lstrip()
        self.files[in_file] = '\n'.join(lines)
        return {'status': 'ok', 'file': in_file,
                'summary': f"commented out [include {path}] in {in_file}"}

    def _op_remove_include(self, op: dict) -> dict:
        target = (op.get('target_file') or '').strip()
        if not target:
            return _draft._state_error('Missing required argument: target_file')
        in_file = self._require_file(op.get('file') or 'printer.cfg')
        if target == in_file:
            return _draft._state_error(
                f"A file cannot include (or un-include) itself ({in_file}). "
                f"Pass the INCLUDED file's name in target_file.")
        lines = _draft._split_lines(self.files[in_file])
        idx, path, err = _draft._find_include_target(lines, target, in_file)
        if err is not None:
            return err
        assert idx is not None and path is not None
        # Delete via the resolver index: _find_section uses the
        # EOL-anchored header regex and misses the trailing-comment
        # shape ('[include x] # ...'), so it could not locate a line the
        # resolver just found. Drop the line plus its trailing blanks.
        end = idx + 1
        while end < len(lines) and not lines[end].strip():
            end += 1
        del lines[idx:end]
        # Splice-scoped gutter trim (same fix class as delete_section:
        # the old file-wide \\n{3,} collapse edited sections and lines
        # this op never touched).
        _draft._splice_blank_gutter(lines, idx)
        self.files[in_file] = '\n'.join(lines)
        return {'status': 'ok', 'file': in_file,
                'summary': f"removed [include {path}] from {in_file}"}


# Late binding of the owner module: ``ai_draft_project`` imports THIS module
# to build ``ProjectState``, so ``_draft`` is bound AFTER the class body
# (import-order-safe both ways); every reference resolves at call time, when
# the module object is always fully initialized.
from services import ai_draft_project as _draft  # noqa: E402
