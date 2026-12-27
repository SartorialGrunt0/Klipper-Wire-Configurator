"""
Embedded Model Context Protocol (MCP) server for Klipper-Wire-Configurator.

Provides AI agents with tools to search/read Klipper documentation, validate
config snippets, look up section schemas, detect boards, and more.

Two usage modes:
  1. Embedded inside the FastAPI process (default) — zero extra RAM.
     Call handle_jsonrpc() directly or post to /api/mcp.
  2. Standalone stdio server for external MCP clients:
         python -m backend.mcp_server
     (Claude Desktop, pi, VS Code, etc. connect via subprocess.)

No extra dependencies. No ML. No git clone. Docs are read from the bundled
reference directory.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import sys
from collections import Counter
from contextvars import ContextVar
from pathlib import Path
from typing import Any

# ── Paths ────────────────────────────────────────────────────────────

# The imports below are flat (`from klipper_paths import ...`), so this file's
# own directory must be on sys.path. That holds when the app imports it with
# cwd=backend and when mcp_wrapper.py runs it — but NOT for the standalone
# entry point documented at the top of this module (`python -m
# backend.mcp_server`), which used to die with ModuleNotFoundError right here
# and never reach run_stdio()'s platform guard. Bootstrap it so the documented
# command works.
_BACKEND_DIR = str(Path(__file__).resolve().parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

# Hard-failover resolution: installed Klipper repo when present (docs track
# the installed firmware), bundled copies otherwise. KWC-authored docs load
# alongside from reference/kwc_docs/ (see klipper_paths.py).
from klipper_paths import (  # noqa: E402
    BACKEND_DIR,
    CONFIG_EXAMPLES_DIR,
    DOC_SOURCE,
    KLIPPER_DOCS_DIR,
    KWC_CUSTOM_DOCS_DIR,
    REFERENCE_DIR,
    resolve_config_path,
)
from services.native_services import iter_user_config_files  # noqa: E402

DOC_CATALOG_PATH = KLIPPER_DOCS_DIR
# Scratch store scanned by the user-config tools alongside the system path.
# Nothing writes here any more (the browser-mode Save endpoint is gone), so it
# is normally empty — kept because the tools are part of the advertised
# surface and a host that still has files from an older install keeps them.
LOCAL_CONFIGS_DIR = BACKEND_DIR / "user_configs"

# ── chat working-state overlay (live bug report 2026-09-27) ───────────
# The /ai/chat edit flow stages changes in a WORKING state (the frontend's
# unsaved drafts + this request's approved edits), while the user-config
# read tools below read DISK. After a rename or draft edit the model read
# the stale disk copy, "found" the OLD section again, and chased ghosts
# (Sir's live report: searched level_bed after staging level_bed1 — still
# found the old macro; mixed signals between disk-reading and session-
# reading tools). The chat dispatch sets this contextvar around its tool
# execution; asyncio.to_thread copies the context, so the overlay reaches
# the off-thread handlers WITHOUT leaking into other requests or the
# non-chat MCP surface. Working content always wins over disk.
_CHAT_WORKING_FILES: ContextVar[dict[str, str] | None] = ContextVar(
    "kwc_chat_working_files", default=None)


def set_chat_working_files(files: "dict[str, str] | None") -> None:
    """Install the working-state overlay for the current request context.

    Called by the /ai/chat dispatch before executing MCP read tools when
    an EditSession exists; pass None to clear. Keys are config paths as
    the session knows them (bare filenames / include-relative paths).
    """
    _CHAT_WORKING_FILES.set(files or None)


def _chat_working_overlay() -> dict[str, str]:
    files = _CHAT_WORKING_FILES.get()
    return files or {}


def _overlay_content(name: str) -> "tuple[str, bool]":
    """Working-state content for `name`, falling back to '' / not-found.

    Returns (content, found_in_overlay).
    """
    overlay = _chat_working_overlay()
    if not overlay:
        return "", False
    if name in overlay:
        return overlay[name], True
    lowered = {k.lower(): v for k, v in overlay.items()}
    key = lowered.get(name.lower()) or lowered.get(Path(name).name.lower())
    return (key, True) if key is not None else ("", False)


def _working_scan_items() -> "list[tuple[str, str]]":
    """(path, content) pairs of the working-state overlay for scan-style
    tools. Bare session keys double as relative paths (user configs are
    addressed by bare name in the common case)."""
    return list(_chat_working_overlay().items())


# ── overlay dirtiness: "in the overlay" ≠ "unsaved" ────────────────────
# The overlay means "this is the request's working state", NOT "this file
# has unsaved changes". The chat session is seeded from the app's unsaved
# drafts AND (TRIDENT-16) from the backend's disk mirror whenever the
# client sends no contextFiles, so a pristine project lands in the overlay
# too — on a fresh load every file does. Labelling all of them "unsaved"
# told the model to distrust bytes that ARE the saved file, and left the
# warning unable to flag the case it exists for (live report 2026-09-30:
# fresh load, no edits, all 16 files marked unsaved; the label was
# byte-identical whether or not anything was actually dirty).
# The label is now earned: a file keeps it only when its working text
# provably differs from the file on disk.


def _normalize_config_eol(text: str) -> str:
    """CRLF/CR → LF. The frontend's own dirty test normalises the same way
    (utils/chatContext.ts), so a line-ending-only difference never reads as
    an unsaved edit."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _disk_exact_user_config(rel: str) -> "Path | None":
    """Exact (case-insensitive) on-disk match for a bare filename or a
    nested relative path, or None when nothing matches.

    Deliberately NOT `_resolve_user_config_file`: that one fuzzy-matches,
    and a fuzzy hit on a session-only draft could pair it with an unrelated
    file and call it clean. Precedence mirrors the resolver (local dir,
    then system) so the compared file is the one a read would serve.
    """
    wanted = rel.strip().lower()
    if not wanted:
        return None
    for cfg_file, rel_path, _label in iter_user_config_files(
        scan_dir=LOCAL_CONFIGS_DIR, system_path=_system_config_path(),
    ):
        if cfg_file.name.lower() == wanted or rel_path.lower() == wanted:
            return cfg_file
    return None


def _config_text_matches(path: Path, content: str) -> bool:
    """True when `content` is equivalent (EOL-normalised) to `path`."""
    try:
        disk = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    return _normalize_config_eol(disk) == _normalize_config_eol(content)


def _config_label_for_path(path: Path) -> str:
    """The label list_user_configs gives this disk file: "pi-native" under
    the system config dir, "imported" otherwise."""
    try:
        path.relative_to(_system_config_path())
        return "pi-native"
    except ValueError:
        return "imported"


def _overlay_is_dirty(rel: str, content: str) -> bool:
    """True when the working-state text genuinely differs from the saved
    file — i.e. the "unsaved" warning is factually true.

    Conservative by design: a file that exists only in the session
    (config_write draft), an unreadable one, or any text difference is
    dirty. Only a proven match loses the label.
    """
    target = _disk_exact_user_config(rel)
    return target is None or not _config_text_matches(target, content)


def _system_config_path() -> Path:
    """Resolve the system config dir per call so a path change made in the
    frontend ("Open from Host" → PUT /native/settings) takes effect without a
    backend restart.
    """
    return resolve_config_path()


# ── Constants ─────────────────────────────────────────────────────────

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "klipper-wire-configurator"
SERVER_VERSION = "1.0.0"
MAX_SEARCH_RESULTS = 10
MAX_READ_CHARS = 16_000
# Whole-file user-config reads are capped generously — the real Trident
# printer.cfg is ~20K chars (~5-6K tokens, ~17% of a 32K window) and whole-
# file reads have passed the harness (AMBI-02 move-macros), so the cap only
# guards pathological multi-file dumps. The truncation notice nudges the
# model to targeted section reads instead of dumping huge files into context.
MAX_USER_CONFIG_READ_CHARS = 32_000
# Cap on per-file occurrence lines listed by search_user_configs (the
# total count is always reported, so a rename sweep knows what the cap
# hid). Live report 2026-10-12.
MAX_SEARCH_OCCURRENCE_LINES = 12
SNIPPET_CHARS = 300
STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "cfg",
    "config", "configuration", "do", "for", "from", "has", "have",
    "help", "how", "i", "if", "in", "is", "it", "its", "klipper",
    "me", "my", "not", "of", "on", "or", "please", "printer", "set",
    "settings", "show", "so", "tell", "that", "the", "this", "to",
    "use", "was", "what", "when", "where", "which", "who", "will",
    "with", "would", "you", "your",
})

CONFIG_SECTION_HEADER_RE = re.compile(r"^### \[([^\]]+)\]\s*$", re.MULTILINE)
CONFIG_ALIAS_RE = re.compile(r"^\[([^\]]+)\]\s*$", re.MULTILINE)
HEADING_RE = re.compile(r"^##?\s+(.+)$", re.MULTILINE)

# Word-level synonyms mapping common human spellings to canonical config
# terms. Applied symmetrically at index + query time so both directions
# converge (a doc containing "end_stop" and a query "endstop" both emit
# [end, stop]). Keep entries minimal and justify each from a real gap.
ALIAS_MAP: dict[str, tuple[str, ...]] = {
    "endstop": ("end_stop", "end-stop", "end stop"),
    "bltouch": ("bl_touch", "bl-touch", "bl touch"),
    "zoff": ("z_offset", "z-offset", "z offset"),
    "z_off": ("z_offset",),
}

# Common irregular plurals that naive suffix-stripping gets wrong.
_IRREGULAR_PLURALS = {
    "axes": "axis",
    "feet": "foot",
    "teeth": "tooth",
}


def _fold_plural(word: str) -> str:
    """Best-effort singular form for retrieval (symmetric, ranking-only)."""
    if len(word) < 5:
        return word
    if word in _IRREGULAR_PLURALS:
        return _IRREGULAR_PLURALS[word]
    if word.endswith("ies") and len(word) > 5:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _expand_query_terms(text: str) -> list[str]:
    """Tokenize a query/doc term, adding folded plurals and alias variants.

    Shared by the docs index and user-config search so natural-language
    queries match joined config terms (e.g. "probe offset" -> probe_offset).
    """
    tokens: list[str] = []
    for t in re.findall(r"[a-z0-9]{2,}", text.lower()):
        if t in STOP_WORDS or t.isdigit():
            continue
        tokens.append(t)
        folded = _fold_plural(t)
        if folded != t:
            tokens.append(folded)
        for alias in ALIAS_MAP.get(t, ()):
            tokens.extend(
                a for a in re.findall(r"[a-z0-9]{2,}", alias.lower())
                if a not in STOP_WORDS and not a.isdigit()
            )
    return tokens


def _cap_whole_file(content: str, cap: int = MAX_USER_CONFIG_READ_CHARS) -> str:
    """Cap whole-file content injected into context, with a targeted-read nudge."""
    if len(content) <= cap:
        return content
    return (
        content[:cap]
        + "\n\n# [truncated at "
        + str(cap)
        + " chars; use section='...' or list_sections=true to read targeted parts]"
    )


# ══════════════════════════════════════════════════════════════════════
#  Search Engine
# ══════════════════════════════════════════════════════════════════════

class DocIndex:
    """Lightweight full-text index over bundled Klipper markdown docs."""

    def __init__(self, docs_dir: Path = DOC_CATALOG_PATH) -> None:
        self.docs_dir = docs_dir
        self._docs: dict[str, str] = {}          # filename stem → full content
        self._headings: dict[str, list[str]] = {}  # filename stem → heading texts
        self._inverted: dict[str, list[tuple[str, int]]] = {}  # word → [(stem, count)]
        # Section-level index for Config_Reference.md: stem → list of
        # (section_name, start, end, token Counter). Lets search score and
        # anchor snippets per SECTION instead of over the whole 200K-char doc
        # (a doc-level TF hit in an unrelated section previously produced a
        # misleading snippet + section annotation — e.g. "G2 G3 arcs" anchored
        # in [stepper] via a G28 substring).
        self._section_index: dict[str, list[tuple[str, int, int, Counter]]] = {}
        self._ready = False

    def load(self) -> None:
        """Scan the docs directory and build the index."""
        self._docs.clear()
        self._headings.clear()
        self._inverted.clear()
        self._section_index.clear()

        if not self.docs_dir.is_dir():
            return

        self._load_dir(self.docs_dir)
        self._ready = True

    def load_dir(self, extra_dir: Path) -> None:
        """Merge markdown docs from an extra directory into the index.

        Used for KWC-authored docs (reference/kwc_docs/) which always load
        alongside whichever official docset is active (installed or bundled).
        """
        if not extra_dir.is_dir():
            return
        self._load_dir(extra_dir)

    def _load_dir(self, docs_dir: Path) -> None:
        for path in sorted(docs_dir.glob("*.md")):
            stem = path.stem
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            self._docs[stem] = content

            # Extract headings
            self._headings[stem] = [
                m.group(1).strip() for m in HEADING_RE.finditer(content)
            ]

            # Build inverted index
            tokens = self._tokenize(content)
            for word, count in Counter(tokens).most_common():
                self._inverted.setdefault(word, []).append((stem, count))

            # Build a per-section index for Config_Reference.md (and any
            # doc with `### [section]` headers) so search can score and
            # anchor snippets at section granularity.
            sections = list(CONFIG_SECTION_HEADER_RE.finditer(content))
            if sections:
                section_entries: list[tuple[str, int, int, Counter]] = []
                for idx, match in enumerate(sections):
                    start = match.start()
                    end = sections[idx + 1].start() if idx + 1 < len(sections) else len(content)
                    header_name = match.group(1).strip()
                    section_text = content[start:end]
                    section_entries.append((
                        header_name, start, end, Counter(self._tokenize(section_text)),
                    ))
                self._section_index[stem] = section_entries

        self._ready = True

    def is_ready(self) -> bool:
        return self._ready

    def get_doc_count(self) -> int:
        return len(self._docs)

    def list_docs(self) -> list[dict[str, Any]]:
        """Return metadata for all indexed docs."""
        result: list[dict[str, Any]] = []
        for stem, content in self._docs.items():
            headings = self._headings.get(stem, [])
            result.append({
                "id": stem,
                "filename": f"{stem}.md",
                "headings": headings[:20],
                "size_bytes": len(content),
                "has_config_sections": any(
                    CONFIG_SECTION_HEADER_RE.findall(content)
                ),
            })
        return result

    def get_doc(self, stem: str) -> str | None:
        """Return full doc content by filename stem."""
        return self._docs.get(stem)

    def read_doc(self, stem: str, offset: int = 0, limit: int = MAX_READ_CHARS) -> dict[str, Any] | None:
        """Return a slice of a document."""
        content = self.get_doc(stem)
        if content is None:
            return None
        total = len(content)
        return {
            "id": stem,
            "filename": f"{stem}.md",
            "content": content[offset:offset + limit],
            "offset": offset,
            "total_chars": total,
            "truncated": (offset + limit) < total,
        }

    def search(self, query: str, limit: int = MAX_SEARCH_RESULTS) -> list[dict[str, Any]]:
        """Search indexed docs by query text. Returns ranked results with snippets."""
        if not self._ready or not query.strip():
            return []

        query_tokens = set(self._tokenize(query))
        if not query_tokens:
            return []

        # Score documents by word overlap
        scores: dict[str, float] = {}
        for word in query_tokens:
            for stem, count in self._inverted.get(word, []):
                # log-scaled TF, capped
                scores[stem] = scores.get(stem, 0.0) + min(1.0 + (count / 5.0), 5.0)

        # Per-section scoring: for docs with a section index (Config_Reference),
        # the doc ranks by its BEST-matching section and the snippet anchors
        # inside that section's span. A term that appears in many sections no
        # longer inflates the whole-doc score, and the snippet can't land in
        # an unrelated section (e.g. "G2 G3 arcs" anchoring in [stepper]).
        best_sections: dict[str, tuple[str, int, int]] = {}  # stem -> (name, start, end)
        for stem, entries in self._section_index.items():
            best: tuple[float, str, int, int] | None = None
            for name, start, end, counter in entries:
                section_score = 0.0
                for word in query_tokens:
                    count = counter.get(word, 0)
                    if count:
                        section_score += min(1.0 + (count / 5.0), 5.0)
                if best is None or section_score > best[0]:
                    best = (section_score, name, start, end)
            if best is not None and best[0] > 0:
                best_sections[stem] = (best[1], best[2], best[3])
                # Keep the higher of the whole-doc score and the best-section
                # score for RANKING (a doc may legitimately match in several
                # sections); the section index only decides where the snippet
                # anchors and what the [section] annotation says.
                scores[stem] = max(scores.get(stem, 0.0), best[0])

        # Boost filename matches (exact or substring)
        query_lower = query.lower().replace(" ", "_").replace("-", "_")
        for stem in self._docs:
            stem_lower = stem.lower()
            if stem_lower == query_lower:
                scores[stem] = scores.get(stem, 0.0) + 100.0
            elif query_lower in stem_lower or stem_lower in query_lower:
                scores[stem] = scores.get(stem, 0.0) + 20.0

        # Boost heading matches
        query_words = set(query_lower.split("_"))
        for stem, headings in self._headings.items():
            heading_text = " ".join(headings).lower()
            heading_hits = sum(1 for w in query_words if w in heading_text)
            if heading_hits:
                scores[stem] = scores.get(stem, 0.0) + heading_hits * 10.0

        if not scores:
            return []

        # Sort by score descending
        ranked = sorted(scores.items(), key=lambda x: -x[1])

        results: list[dict[str, Any]] = []
        for stem, score in ranked[:limit]:
            content = self._docs[stem]
            best_hit = best_sections.get(stem)
            if best_hit is not None:
                name, start, end = best_hit
                snippet, match_pos = self._make_snippet(content, query, start, end)
                section = name
            else:
                snippet, match_pos = self._make_snippet(content, query)
                section = None
                if stem == "Config_Reference" and match_pos >= 0:
                    section = self._enclosing_config_reference_section(content, match_pos)
            results.append({
                "id": stem,
                "filename": f"{stem}.md",
                "score": round(score, 1),
                "snippet": snippet,
                "match_pos": match_pos,
                "section": section,
                "size_bytes": len(content),
            })

        return results

    def _enclosing_config_reference_section(self, content: str, pos: int) -> str | None:
        """Return the Config_Reference.md section header enclosing ``pos``.

        Walks the ``### [section]`` headers and returns the last one that
        starts at or before the given character offset, or None when the
        offset falls in the preamble (before the first section).
        """
        last: str | None = None
        for m in CONFIG_SECTION_HEADER_RE.finditer(content):
            if m.start() > pos:
                break
            last = m.group(1).strip()
        return last

    def list_config_reference_sections(self) -> list[str]:
        """Return every config section header found in Config_Reference.md."""
        content = self._docs.get("Config_Reference")
        if content is None:
            return []
        return [m.group(1).strip() for m in CONFIG_SECTION_HEADER_RE.finditer(content)]

    def get_config_reference_section(self, section_name: str) -> dict[str, Any] | None:
        """Extract a named section from Config_Reference.md."""
        content = self._docs.get("Config_Reference")
        if content is None:
            return None

        # Normalise the section name
        name_variants = {
            section_name.lower(),
            section_name.lower().replace("_", " "),
            section_name.lower().replace(" ", "_"),
            section_name.lower().replace("-", "_"),
        }

        sections = list(CONFIG_SECTION_HEADER_RE.finditer(content))
        for idx, match in enumerate(sections):
            header_name = match.group(1).strip()
            if header_name.lower() in name_variants:
                start = match.start()
                end = sections[idx + 1].start() if idx + 1 < len(sections) else len(content)
                section_text = content[start:end].strip()

                # Extract aliases from the section body
                aliases = [header_name]
                aliases.extend(
                    m.group(1).strip()
                    for m in CONFIG_ALIAS_RE.finditer(section_text)
                )
                # The section body often repeats the header as a bare [name]
                # line; dedupe and drop empties so 'Also known as:' stays clean.
                aliases = list(dict.fromkeys(a for a in aliases if a))

                return {
                    "section": header_name,
                    "content": section_text,
                    "aliases": aliases,
                }

        return None

    def _tokenize(self, text: str) -> list[str]:
        """Split text into word tokens (underscores/hyphens become separators),
        adding folded plurals and alias variants so natural-language queries
        match joined config terms (e.g. "probe offset" -> probe_offset)."""
        return _expand_query_terms(text)

    def _make_snippet(
        self,
        content: str,
        query: str,
        start: int = 0,
        end: int | None = None,
    ) -> tuple[str, int]:
        """Extract a relevant snippet around the first query match.

        Anchors at WHOLE-TOKEN matches (word boundaries), never substrings —
        a query token like ``g2`` must not match inside ``G28``. When a
        section span is given (``start``/``end``), the anchor is confined to
        that span and the returned ``match_pos`` is absolute (doc-relative).

        Returns (snippet, match_pos) where match_pos is the character offset
        of the first query term in ``content``, or -1 when nothing matched
        (used to annotate search hits with their enclosing section).
        """
        if end is None:
            end = len(content)
        span = content[start:end]
        span_lower = span.lower()

        pos_rel = span_lower.find(query.lower())
        if pos_rel < 0:
            # Fall back to the first whole-token match (word boundaries only).
            for word in self._tokenize(query):
                pattern = re.compile(
                    rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])",
                    re.IGNORECASE,
                )
                match = pattern.search(span)
                if match:
                    pos_rel = match.start()
                    break

        if pos_rel < 0:
            return (
                content[start:end].strip()[:SNIPPET_CHARS]
                + ("..." if (end - start) > SNIPPET_CHARS else ""),
                -1,
            )

        pos = start + pos_rel
        snippet_start = max(start, pos - SNIPPET_CHARS // 2)
        snippet_end = min(end, pos + len(query) + SNIPPET_CHARS // 2)
        snippet = content[snippet_start:snippet_end].strip()
        if snippet_start > start:
            snippet = "..." + snippet
        if snippet_end < end:
            snippet = snippet + "..."
        return snippet, pos


# ══════════════════════════════════════════════════════════════════════
#  Global index singleton
# ══════════════════════════════════════════════════════════════════════

_index: DocIndex | None = None


def get_index() -> DocIndex:
    """Get or create the shared DocIndex singleton.

    Loads the resolved official docset (installed Klipper docs when present,
    bundled copies otherwise) plus the KWC-authored docs from
    reference/kwc_docs/ so the macro/Jinja summary and other custom docs are
    always available.
    """
    global _index
    if _index is None:
        _index = DocIndex()
        _index.load()
        _index.load_dir(KWC_CUSTOM_DOCS_DIR)
    return _index

# ── Handler mixins + tool schemas (LF-B2) ─────────────────────────────
# Imported AFTER the module globals/DocIndex/get_index above are defined: the
# mixins late-bind mcp_server through `import mcp_server as _mcp`, so every
# handler reads module state — and every test monkeypatch on mcp_server — live.
import sys as _sys  # noqa: E402

# Register this module under its canonical name BEFORE the mixins import it:
# under `python -m backend.mcp_server` the running module is `__main__`, so
# without this alias the mixins' `import mcp_server as _mcp` would re-execute
# a second copy (dual module identity, dead patches). Tests importing
# `mcp_server` directly already satisfy the setdefault as a no-op.
_sys.modules.setdefault("mcp_server", _sys.modules[__name__])
del _sys

from mcp_schemas import tool_schemas  # noqa: E402
from mcp_docs_handlers import McpDocsHandlers  # noqa: E402
from mcp_config_handlers import McpConfigHandlers  # noqa: E402
from mcp_macro_handlers import McpMacroHandlers  # noqa: E402
from mcp_system_handlers import McpSystemHandlers  # noqa: E402


# ══════════════════════════════════════════════════════════════════════
#  MCP Server
# ══════════════════════════════════════════════════════════════════════

class McpServer(McpDocsHandlers, McpConfigHandlers, McpMacroHandlers, McpSystemHandlers):
    """
    Minimal MCP server exposing Klipper documentation and config tools.

    Implements the JSON-RPC 2.0 subset required by the Model Context Protocol.
    """

    def __init__(self, index: DocIndex | None = None) -> None:
        self.index = index or get_index()

    # ── Tool Definitions ──────────────────────────────────────────

    def _list_tools(self) -> list[dict[str, Any]]:
        return tool_schemas(MAX_READ_CHARS)

    # ── Tool Handlers ─────────────────────────────────────────────

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Route a tool call to the appropriate handler."""
        handlers: dict[str, Any] = {
            "search_klipper_docs": self._handle_search,
            "read_klipper_doc": self._handle_read,
            "list_klipper_docs": self._handle_list_docs,
            "list_config_reference_sections": self._handle_list_config_reference_sections,
            "get_config_reference_section": self._handle_config_section,
            "validate_klipper_config": self._handle_validate,
            "search_example_configs": self._handle_search_examples,
            "read_example_config": self._handle_read_example_config,
            "search_user_configs": self._handle_search_user_configs,
            "list_user_configs": self._handle_list_user_configs,
            "list_user_config_sections": self._handle_list_user_config_sections,
            "read_user_config": self._handle_read_user_config,
            "detect_board": self._handle_detect_board,
            "calculate_rotation_distance": self._handle_calculate_rotation_distance,
            "generate_macro_template": self._handle_generate_macro_template,
            "validate_macro": self._handle_validate_macro,
            "simulate_macro": self._handle_simulate_macro,
            "validate_config_project": self._handle_validate_config_project,
            "list_connected_devices": self._handle_list_connected_devices,
            "get_section_schema": self._handle_get_section_schema,
            "get_klippy_status": self._handle_get_klippy_status,
        }

        handler = handlers.get(name)
        if handler is None:
            return self._error(-32601, f"Unknown tool: {name}")

        try:
            result = handler(self._coerce_args(arguments))
            return self._text_result(result)
        except Exception as exc:
            return self._error(-32603, f"Tool '{name}' failed: {exc}")

    def _coerce_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Coerce numeric- and boolean-looking strings to typed values.

        Text-protocol tool calls (```tool JSON blocks, <|tool_call|> native
        tokens) arrive as regex-parsed strings even for numeric parameters.
        Handlers that do arithmetic would otherwise raise TypeError (e.g.
        `'20' <= 0`), and `"false"` would be truthy. Native function-calling
        payloads already carry proper types, so this is a no-op for them.
        """
        coerced: dict[str, Any] = {}
        for key, value in args.items():
            if isinstance(value, str):
                stripped = value.strip()
                if re.fullmatch(r"-?\d+", stripped):
                    coerced[key] = int(stripped)
                elif re.fullmatch(r"-?\d*\.\d+", stripped):
                    coerced[key] = float(stripped)
                elif stripped.lower() in ("true", "false"):
                    coerced[key] = stripped.lower() == "true"
                else:
                    coerced[key] = value
            else:
                coerced[key] = value
        return coerced

    @staticmethod
    def _coerce_name_list(raw: Any) -> list[str]:
        """Normalise a batch name argument into a clean list of names.

        Accepts a real list (native function calling) or a string in the
        text protocol — comma/newline separated, optionally JSON-array
        brackets and quoted entries (small models emit array args as
        strings). Strips whitespace/brackets/quotes and drops empty
        items; preserves input order.
        """
        if isinstance(raw, str):
            return [
                s.strip().strip("[]").strip("\"'")
                for s in re.split(r"[,\n]", raw)
                if s.strip()
            ]
        return [str(s).strip() for s in raw if str(s).strip()]

    # ── JSON-RPC / MCP Protocol ─────────────────────────────────

    def handle_jsonrpc(self, request: dict) -> dict | None:
        """Process a single JSON-RPC request and return the response."""
        method = request.get("method", "")
        params = request.get("params", {})
        req_id = request.get("id")

        # Notifications (no id) don't get a response
        if method == "notifications/initialized":
            return None

        if method == "initialize":
            return self._rpc_response(req_id, {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {},
                    "resources": {},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            })

        if method == "tools/list":
            return self._rpc_response(req_id, {"tools": self._list_tools()})

        if method == "tools/call":
            name = params.get("name", "")
            arguments = params.get("arguments", {})
            result = self._call_tool(name, arguments)
            return self._rpc_response(req_id, result)

        if method == "resources/list":
            docs = self.index.list_docs()
            return self._rpc_response(req_id, {
                "resources": [
                    {
                        "uri": f"kwc://docs/{d['id']}",
                        "name": d["filename"],
                        "description": f"Klipper documentation: {d['filename']}",
                        "mimeType": "text/markdown",
                    }
                    for d in docs[:50]
                ],
            })

        if method == "resources/read":
            uri = params.get("uri", "")
            stem_match = re.match(r"kwc://docs/(.+)", uri)
            if stem_match:
                stem = stem_match.group(1)
                doc = self.index.read_doc(stem)
                if doc:
                    return self._rpc_response(req_id, {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "text/markdown",
                                "text": doc["content"],
                            }
                        ],
                    })
            return self._rpc_response(req_id, {
                "contents": [],
            })

        # Root endpoint check
        if method == "ping":
            return self._rpc_response(req_id, {})

        return self._rpc_error(req_id, -32601, f"Method not found: {method}")

    def _rpc_response(self, req_id: Any, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _rpc_error(self, req_id: Any, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def _text_result(self, text: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}]}

    def _error(self, code: int, message: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": f"Error: {message}"}], "isError": True}


# ══════════════════════════════════════════════════════════════════════
#  Stdio Transport (for external MCP clients)
# ══════════════════════════════════════════════════════════════════════

def run_stdio() -> None:
    """Run the MCP server over stdin/stdout (standard MCP transport)."""
    # Same boot-anywhere contract as backend/main.py: warn, then serve.
    # The warning goes to stderr — stdout is the JSON-RPC channel. Both
    # documented entry points land here: `python -m backend.mcp_server` and
    # backend/mcp_wrapper.py (the one Claude Desktop is configured with).
    from services.native_services import is_native_platform, OFF_HOST_WARNING

    if not is_native_platform():
        sys.stderr.write(f"KWC MCP server: {OFF_HOST_WARNING}\n")

    server = McpServer()
    index = get_index()

    if not index.is_ready():
        print("MCP server: no documentation found at", KLIPPER_DOCS_DIR, file=sys.stderr)
    else:
        print(f"MCP server: {index.get_doc_count()} docs indexed from {KLIPPER_DOCS_DIR}", file=sys.stderr)

    # Readline loop
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            # Respond with parse error
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
            continue

        try:
            response = server.handle_jsonrpc(request)
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": request.get("id"), "error": {"code": -32603, "message": f"Internal error: {exc}"}}

        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio()
