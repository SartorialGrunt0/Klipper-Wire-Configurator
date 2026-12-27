"""Klipper documentation / example-reading MCP handlers (mixin for McpServer).

Split out of mcp_server.py (LF-B2). Methods are byte-identical except that
references to mcp_server module globals go through _mcp.<name>, so test
monkeypatches on mcp_server stay live (no compat re-exports).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import mcp_server as _mcp


class McpDocsHandlers:
    def _handle_search(self, args: dict[str, Any]) -> str:
        query = args.get("query", "").strip()
        limit = min(int(args.get("limit", _mcp.MAX_SEARCH_RESULTS)), 20)

        if not query:
            return "Please provide a search query."

        results = self.index.search(query, limit=limit)
        if not results:
            return f'No results found for "{query}". Try different keywords or use list_klipper_docs to browse available files.'

        lines: list[str] = [f"Search results for: {query}\n"]
        for r in results:
            label = r["filename"]
            if r.get("section"):
                label = f"{r['filename']} [{r['section']}]"
            elif r.get("match_pos", -1) >= 0 and r["filename"] == "Config_Reference.md":
                # Match landed in the Config_Reference preamble — no section yet.
                label = f"{r['filename']} (top of file)"
            lines.append(f"## {label}  (score: {r['score']})")
            lines.append(f"{r['snippet']}\n")

        return "\n".join(lines)

    def _handle_read(self, args: dict[str, Any]) -> str:
        raw = args.get("filename", "").strip()
        if not raw:
            return "Please provide a filename."

        stem = Path(raw).stem  # strips .md if present
        offset = int(args.get("offset", 0))
        limit = min(int(args.get("limit", _mcp.MAX_READ_CHARS)), 64_000)

        result = self.index.read_doc(stem, offset=offset, limit=limit)
        if result is None:
            # Try a partial match
            matches = [s for s in self.index._docs if stem.lower() in s.lower()]
            if not matches:
                return f'Document "{raw}" not found. Use list_klipper_docs to see available files.'
            result = self.index.read_doc(matches[0], offset=offset, limit=limit)
            if result is None:
                return f'Document not found.'

        header = f"# {result['filename']}\n"
        if result['offset'] > 0:
            header += f"(characters {result['offset']}-{result['offset'] + len(result['content'])} of {result['total_chars']})\n"
        else:
            header += f"({result['total_chars']} total characters)\n"

        content = header + "\n" + result["content"]

        if result["truncated"]:
            content += f"\n\n[... Content truncated. Use offset={result['offset'] + limit}&limit={limit} to read the next section.]"

        return content

    def _handle_list_docs(self, args: dict[str, Any]) -> str:
        docs = self.index.list_docs()
        if not docs:
            return "No documentation files found."

        lines: list[str] = [
            f"# Klipper Documentation ({len(docs)} files)",
            f"# Source: {_mcp.DOC_SOURCE}\n",
        ]
        for d in docs:
            config_tag = " [has config sections]" if d["has_config_sections"] else ""
            heading_count = len(d["headings"])
            lines.append(
                f"- **{d['filename']}**  ({d['size_bytes']:,} bytes, {heading_count} headings){config_tag}"
            )

        return "\n".join(lines)

    def _handle_list_config_reference_sections(self, args: dict[str, Any]) -> str:
        """List every section header in Config_Reference.md (lean manifest).

        Mirrors list_user_config_sections: the model discovers what the
        reference SUPPORTS before picking one to read with
        get_config_reference_section(section_name=...). Additions/setup
        requests should start here rather than guessing a section name or
        searching the whole 200K-char doc.
        """
        sections = self.index.list_config_reference_sections()
        if not sections:
            return "No config reference sections found."
        lines = [
            f"# Config Reference sections ({len(sections)})",
            "# Klipper config sections supported by this version — pick the exact "
            "section name, then read it with get_config_reference_section(section_name=...).\n",
        ]
        lines.extend(f"[{name}]" for name in sections)
        return "\n".join(lines)

    def _handle_config_section(self, args: dict[str, Any]) -> str:
        # Accept both `section` and `section_name` — small local models often
        # guess the shorter key when the prompt only carries a one-line snippet.
        section = str(args.get("section_name") or args.get("section") or "").strip()

        # Lean index mode: `list_sections: true` returns ONLY the section
        # headers of Config_Reference.md (mirrors read_user_config), so the
        # model can see what is available before asking for one section.
        if args.get("list_sections"):
            headers = self.index.list_config_reference_sections()
            if not headers:
                return "# Config_Reference.md\n# No config sections detected."
            return (
                f"# Config_Reference.md  ({len(headers)} config sections; "
                "content not attached)\n\n"
                + "\n".join(f"[{h}]" for h in headers)
                + "\n\nRead a section with: get_config_reference_section("
                f"section_name='{headers[0]}') — or another header above."
            )

        # Batch mode: `sections` = list of section names (or a comma/newline/
        # JSON-array string in the text protocol) to fetch in ONE call.
        sections_raw = args.get("sections")
        if sections_raw:
            names = self._coerce_name_list(sections_raw)
            parts: list[str] = []
            missing: list[str] = []
            for name in names:
                result = self.index.get_config_reference_section(name)
                if result is None:
                    missing.append(name)
                    continue
                content = result["content"]
                aliases = result["aliases"]
                alias_line = (
                    f"Also known as: {', '.join(a for a in aliases if a != result['section'])}"
                    if len(aliases) > 1
                    else ""
                )
                parts.append(
                    f"# [{result['section']}]\n{alias_line}\n\n{content}"
                    if alias_line
                    else f"# [{result['section']}]\n\n{content}"
                )
            if missing:
                parts.append(
                    f"Sections not found in Config_Reference.md: {', '.join(missing)}. "
                    "Use search_klipper_docs to find relevant documentation, or "
                    "list_sections=true to see what the reference supports."
                )
            if not parts:
                return (
                    f'No sections matched in Config_Reference.md. '
                    f"Use search_klipper_docs to find relevant documentation, or "
                    f"list_sections=true to see the section headers."
                )
            return "\n\n".join(parts)

        if not section:
            return "Please provide a section name."

        result = self.index.get_config_reference_section(section)
        if result is None:
            # Fall back to search
            results = self.index.search(f"[{section}]", limit=3)
            if results:
                return (
                    f"Section '[{section}]' not found in Config_Reference.md. "
                    f"Related documents found:\n\n"
                    + "\n\n".join(
                        f"**{r['filename']}** (score {r['score']})\n{r['snippet']}"
                        for r in results
                    )
                )
            return (
                f'Section "[{section}]" not found in Config_Reference.md. '
                f"Use search_klipper_docs to find relevant documentation, or "
                f"list_sections=true to see the section headers."
            )

        content = result["content"]
        aliases = result["aliases"]
        alias_line = f"Also known as: {', '.join(a for a in aliases if a != result['section'])}" if len(aliases) > 1 else ""

        return f"# [{result['section']}]\n{alias_line}\n\n{content}" if alias_line else f"# [{result['section']}]\n\n{content}"


    def _handle_search_examples(self, args: dict[str, Any]) -> str:
        query = args.get("query", "").strip().lower()
        limit = min(int(args.get("limit", 10)), 30)

        examples_dir = _mcp.CONFIG_EXAMPLES_DIR
        if not examples_dir.is_dir():
            return "Example config directory not found."

        # Scan all .cfg files in the config examples tree. An empty query is a
        # browse: list everything (capped at limit) instead of erroring.
        results: list[dict[str, Any]] = []
        query_terms = query.replace("-", " ").split()

        for cat_dir in sorted(examples_dir.iterdir()):
            if not cat_dir.is_dir():
                continue
            category = cat_dir.name
            for cfg_file in sorted(cat_dir.glob("*.cfg")):
                name = cfg_file.stem
                # Create a searchable text from the file path and name
                search_text = f"{category} {name} {cat_dir.name}".lower().replace("-", " ")
                # Score by number of matching query terms
                score = sum(1 for term in query_terms if term in search_text)
                if query_terms and score == 0:
                    continue

                # Read first few non-comment lines for a preview snippet
                snippet = ""
                try:
                    text = cfg_file.read_text(encoding="utf-8", errors="replace")
                    content_lines = [
                        l.strip() for l in text.split("\n")
                        if l.strip() and not l.strip().startswith("#")
                    ]
                    snippet = " ".join(content_lines[:5])[:200]
                except OSError:
                    pass

                results.append({
                    "category": category,
                    "filename": cfg_file.name,
                    "score": score,
                    "snippet": snippet,
                    "subcategory": "generic" if name.startswith("generic-") else (
                        "printer" if name.startswith("printer-") or name.startswith("kit-") else "sample"
                    ),
                })

        if not results:
            return f'No example configs matching "{query}". Try different keywords (board name, printer model, etc.).'

        # Sort by score descending, then alphabetically
        results.sort(key=lambda r: (-r["score"], r["category"], r["filename"]))

        heading = f"Example configs matching: {query}" if query else "All example configs:"
        lines: list[str] = [heading]
        for r in results[:limit]:
            lines.append(f"## {r['filename']}  [{r['category']}/{r['subcategory']}]")
            if r["snippet"]:
                lines.append(f"> {r['snippet']}\n")
        lines.append(f"\n{len(results)} match(es) total. Use read_example_config to read the full file.")

        return "\n".join(lines)

    def _handle_read_example_config(self, args: dict[str, Any]) -> str:
        raw = args.get("filename", "").strip()
        if not raw:
            return "Please provide a config filename."

        stem = Path(raw).stem.lower()

        examples_dir = _mcp.CONFIG_EXAMPLES_DIR
        if not examples_dir.is_dir():
            return "Example config directory not found."

        # Search all .cfg files in the tree
        candidates: list[Path] = []
        for cat_dir in examples_dir.iterdir():
            if not cat_dir.is_dir():
                continue
            for cfg_file in cat_dir.glob("*.cfg"):
                if cfg_file.stem.lower() == stem or cfg_file.name.lower() == raw.lower():
                    candidates.append(cfg_file)

        if not candidates:
            # Try partial match — require ALL query tokens to be present in filename tokens
            query_tokens = set(stem.replace("-", " ").replace("_", " ").split())
            for cat_dir in examples_dir.iterdir():
                if not cat_dir.is_dir():
                    continue
                for cfg_file in cat_dir.glob("*.cfg"):
                    file_tokens = set(cfg_file.stem.lower().replace("-", " ").replace("_", " ").split())
                    if query_tokens and query_tokens <= file_tokens:
                        candidates.append(cfg_file)

        if not candidates:
            return f'Config file "{raw}" not found. Use search_example_configs to find matching files.'

        if len(candidates) > 1:
            names = "\n".join(f"  - {c.name}  [{c.parent.name}]" for c in candidates[:10])
            return f'Multiple configs match "{raw}":\n{names}\n\nPlease specify the exact filename.'

        path = candidates[0]
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"Error reading {path.name}: {exc}"

        header = f"# {path.name}  ({path.parent.name})\n# {len(content)} bytes\n\n"
        return header + content
