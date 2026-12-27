"""Tool-call parsing ladder (LF-B1 split from api.ai_routes).

Every text shape a model may emit for a tool call (fenced JSON, pythonic,
bracket, DSML/XML, template leakage) plus the embedded MCP server instance.
"""

import json
import logging
import re
from mcp_server import McpServer
from services.ai_edit_tools import EDIT_TOOL_NAMES
from api import ai_prompts  # owner modules (late-bound cross calls)
logger = logging.getLogger("kwc.ai")  # same singleton logger object as api.ai_routes



# ── Embedded MCP server for tool access ──
_mcp_server = McpServer()



# Match fenced code blocks tagged ```tool ... ```
# Captures the JSON payload which we parse with json.loads
MCP_TOOL_BLOCK_RE = re.compile(
    # The closing fence may sit on the SAME line as the JSON
    # (`{"name": ...}```) — qwen3.5-4b does this constantly (observed live
    # 2026-09-09 accuracy bank, LIVE-06/07). Requiring a newline before the
    # closer made such calls undetectable AND un-strippable: raw markup
    # reached the chat bubble. Consumers strip() the group themselves.
    r"```tool\s*\n(.+?)```",
    re.DOTALL,
)


# Alternative tool call formats emitted by models that use native
# function-calling special tokens instead of the fenced ```tool block.
# This matches <|tool_call|>, <tool_call>, and similar wrappers around
# JSON or natural-language tool call text.
# Note: \n is included as a boundary so the regex doesn't eat text
# that follows the tool call on subsequent lines.
ALT_TOOL_CALL_CONTENT_RE = re.compile(
    r"<\|?tool_call\|?>\s*(.*?)(?:</?\|?tool_call\|?>|\n|$)",
    re.DOTALL,
)


# Matches "call tool_name{...}" or "tool_name{...}" for non-JSON tool call text.
# Also accepts the llama.cpp/Qwen-style "call:tool_call:tool_name{...}" prefix
# emitted inside <|tool_call|> tokens by models with native tool templates.
# Guarded against Klipper macro syntax: the brace must NOT be a Jinja tag
# ({% / {{) and the args must contain a key-value signature (':' or '=') —
# otherwise legit macro content like "G28\n    {% endif %}" or
# "{action_respond_info(...)}" is misparsed as a tool call and the final
# cleanup strips it from the visible reply (2026-08-02: this was eating
# BED_MESH_CALIBRATE + {% endif %} and G28 + {% else %} out of correct
# model replies).
# Key-signature lookahead (`(?=[^}]*[:=])`): the args must contain a ':' or
# '=' before the first '}'. Klipper macro bodies contain the idiom
# `RESUME_BASE {get_params}` — a macro call followed by a Jinja dict — and
# without this guard it extracted a phantom zero-arg RESUME_BASE tool call
# inside a correct macro-move answer (AMBI-02 r3b run 2026-09-15). Real
# text-protocol calls always carry key=value or key: value.
CALL_SYNTAX_RE = re.compile(
    r"(?:^|\n)\s*(?:call[\s:]?\s*)?(?:tool_call[\s:]*)?(\w+)\s*\{(?!%|\{)"
    r"(?=[^}]*[:=])(.+)\}",
    re.DOTALL,
)


# Matches Python-style "function_name(arg1=\"val1\", arg2=123)" or
# "function_name(arg1: \"val1\")" without curly braces
FUNC_CALL_RE = re.compile(
    r"(?:^|\n)\s*(?:call[\s:]?\s*)?(?:tool_call[\s:]*)?(\w+)\s*\(" +
    r"(.+?)" +
    r"\)\s*(?:\n|$)",
    re.DOTALL,
)


# Cleanup regexes for stripping bare function call text from output.
# These match on line boundaries to avoid mangling prose.
# Same Jinja/key-value guards as CALL_SYNTAX_RE so Klipper macro bodies
# (G-code lines followed by {% ... %} or {action_respond_info(...)}) are
# never stripped from the visible reply.
CALL_SYNTAX_CLEANUP_RE = re.compile(
    r"(?:^|\n)\s*(?:call[\s:]?\s*)?(?:tool_call[\s:]*)?\w+\s*\{(?!%|\{)[^}]*[:=][^}]*\}\s*(?=\n|$)",
    re.DOTALL,
)


FUNC_CALL_CLEANUP_RE = re.compile(
    r"(?:^|\n)\s*(?:call[\s:]?\s*)?(?:tool_call[\s:]*)?\w+\s*\([^)]*\)\s*(?=\n|$)",
    re.DOTALL,
)


# Bracket-wrapped Python-style calls: [tool_name(arg1="val1", arg2=val2)].
# Emitted as plain text by models that know the OpenAI-style [tool(args)]
# rendering but not the configured protocol (observed 2026-08 on local
# models: [read_user_config(filename=Hotkey.cfg)] leaked into chat because
# FUNC_CALL_RE is line-anchored and the '[' defeats it). Extraction and
# cleanup are gated on KNOWN tool names so config headers ([probe]) and
# prose with parens are never treated as calls.
BRACKET_CALL_RE = re.compile(
    r"\[\s*(\w+)\s*\(\s*(.+?)\s*\)\s*\]",
    re.DOTALL,
)


# DeepSeek DSML (Data Structure Markup Language) native tool-call markup.
# DeepSeek V3.2/V4 models emit tool calls as:
#   <||DSML||tool_calls>
#   <||DSML||invoke name="search_klipper_docs">
#   <||DSML||parameter name="limit" string="false">10</||DSML||parameter>
#   <||DSML||parameter name="query" string="true">bed_mesh adaptive</||DSML||parameter>
#   </||DSML||invoke>
#   </||DSML||tool_calls>
# Some serving stacks (vLLM/sglang bugs, plain-text content mode) return this
# markup inside message.content instead of structured tool_calls, so KWC must
# parse it from text. Tolerates both ||DSML|| and |DSML| delimiters and stray
# whitespace around the pipes.
DSML_INVOKE_RE = re.compile(
    r"<\|{1,2}\s*DSML\s*\|{1,2}\s*invoke\s+name=\"([^\"]*)\"[^>]*>(.*?)"
    r"</\|{1,2}\s*DSML\s*\|{1,2}\s*invoke\s*>",
    re.DOTALL,
)


DSML_PARAM_RE = re.compile(
    r"<\|{1,2}\s*DSML\s*\|{1,2}\s*parameter\s+name=\"([^\"]*)\"[^>]*>(.*?)"
    r"</\|{1,2}\s*DSML\s*\|{1,2}\s*parameter\s*>",
    re.DOTALL,
)


# Full DSML tool_calls block; used to strip leaked markup from final content.
DSML_CLEANUP_RE = re.compile(
    r"<\|{1,2}\s*DSML\s*\|{1,2}\s*tool_calls\s*>.*?</\|{1,2}\s*DSML\s*\|{1,2}\s*tool_calls\s*>",
    re.DOTALL,
)



# Bare XML tool-call blocks (Anthropic/DeepSeek style) emitted as plain
# text when the model cannot use native tool_calls (e.g. an empty-reprompt
# sent without the tools parameter). DeepSeek V3.2/V4 "flash" models ignore
# the no-tools instruction and emit:
#   <tool_calls>
#   <invoke name="search_example_configs">
#   <parameter name="query" string="true">PC2 PB9 PC3</parameter>
#   </invoke>
#   </tool_calls>
XML_INVOKE_RE = re.compile(
    r"<invoke\s+name=\"([^\"]*)\"[^>]*>(.*?)</invoke>",
    re.DOTALL,
)


XML_PARAM_RE = re.compile(
    r"<parameter\s+name=\"([^\"]*)\"[^>]*>(.*?)</parameter>",
    re.DOTALL,
)


# Full <tool_calls>...</tool_calls> wrapper; stripped from visible content.
XML_TOOL_CALLS_CLEANUP_RE = re.compile(
    r"<tool_calls>.*?</tool_calls>",
    re.DOTALL,
)



# Orphan tool-call RESIDUE — the TAIL of a native call whose opening tokens
# the parser already consumed. Every cleanup regex above is anchored on a
# call OPENER, so a tail-only fragment survived into the chat bubble.
# Observed live 2026-09-29 (bank106-r1 sweep), three shapes:
#   * the WHOLE reply was "<parameter=filename>\nprinter.cfg\n</parameter>\n
#     </function>\n</tool_call>"            (qwen3.5-4b AMBI-07)
#   * the same block appended after prose   (qwen3.6-35B-A3B AMBI-02)
#   * a bare trailing "</tool_call>"        (qwen3.5-9b RENAME-03)
# These shapes cannot occur in Klipper config, macro, or G-code text, so the
# strip is unconditional — but the residue keeps its '<name=' form, so a
# documentation quote like "<parameter name=\"x\">" is left alone.
TOOL_RESIDUE_RE = re.compile(
    r"<parameter\s*=\s*[^>]*>.*?</parameter\s*>"
    r"|<parameter\s*=\s*[^>]*/?>"
    r"|<function\s*=\s*[^>]*/?>"
    r"|</?\|?(?:tool_calls?|function)\|?>"
    r"|<\|?tool_calls?\|?>",
    re.IGNORECASE | re.DOTALL,
)




# _edit_tools_enabled() was REMOVED by the Phase-6 flag removal
# (2026-09-24): tool-mediated editing is unconditional product behavior
# (the prose draft path died with the Phase-4 ratchet, so the write tools
# are the ONLY edit path). The per-request ChatRequest.editTools override
# remains as the harness A/B knob; chat_proxy arms the session unless the
# request explicitly forces the read-only arm (editTools=False).


# PYTHONIC native tool template leaked as plain text by llama.cpp when the
# SERVED model's chat template has native tool tokens (observed 2026-09 on
# gemma-4-12b @ 192.168.1.135 — the shape comes from the model's training,
# NOT from our advertised text protocol, so no prompt-side format change can
# prevent it; same reason formats 5-6 exist for DSML/XML):
#   <|tool_call>call:NAME{content:<|"|>...multiline value...<|"|>,file: 'macros.cfg'}
#   plus terminator tokens like <tool_call|> / <|tool_call|> around the region.
# The head pipe placement varies (leading-only seen in live traffic). The
# <|"|> sentinel NEVER occurs in legit Klipper/prose text, so sentinel-gated
# regions are deterministic. Fullbank ON run 2026-09-14 AMBI-02: a correct
# config_write with a full macro-file body was lost — ALT_TOOL_CALL_CONTENT_RE
# stops the content group at the first newline, the value is multi-line, and
# the line-bounded cleanup then ATE the visible reply up to the first '}' in
# the body.
TEMPLATE_CALL_HEAD_RE = re.compile(
    r"<\|?tool_call\|?>\s*call:(?:tool_call[\s:]*)?([\w-]+)\s*\{")


TEMPLATE_SENTINEL = '<|"|>'


TEMPLATE_TERM_RE = re.compile(r"</?\|?tool_call\|?>")


# Non-sentineled variant of the same template: call:tool_call:NAME{k: "v"}
# with NO sentinel anywhere. Extraction of the single-line shape already
# works via Format 2/4 (values survive); this regex only removes the leaked
# head/tail tokens from the visible reply. Key-signature guarded like
# CALL_SYNTAX_CLEANUP_RE so macro bodies are never stripped.
TEMPLATE_CALL_CLEANUP_RE = re.compile(
    r"<\|?tool_call\|?>\s*call:(?:tool_call[\s:]*)?[\w-]+\s*\{"
    r"(?!%|\{)[^{}]*[:=][^{}]*\}\s*(?:</?\|?tool_call\|?>)?",
    re.DOTALL,
)




def _parse_pythonic_args(region: str) -> tuple[dict, int]:
    """Parse 'key:<|"|>value<|"|>,key2: raw}' template arguments.

    Scans from the region START so a 'key:' inside a sentineled value
    (gcode: inside a macro body) is consumed as data, never re-read as an
    argument. Non-sentineled values stop at ',' or '}' and are kept only
    when single-line; anything else ends parsing with what was collected.
    Returns (args, consumed_chars).
    """
    args: dict = {}
    pos = 0
    # Optional single/double quotes around the key (JSON-style template
    # rendering: {"file": <S>macros.cfg<S>, "content": <S>...}).
    key_re = re.compile(r"\s*['\"]?(\w+)['\"]?\s*:\s*")
    while pos < len(region):
        rest = region[pos:]
        if rest.startswith(TEMPLATE_SENTINEL):
            # Canonical Hermes joins `,` then re-opens the quote before the
            # key: `...<|"|>,<|"|>content:<|"|>...`. Skip the quoting token.
            pos += len(TEMPLATE_SENTINEL)
            continue
        m = key_re.match(rest)
        if not m:
            break
        key = m.group(1)
        v = pos + m.end()
        if region.startswith(TEMPLATE_SENTINEL, v):
            v += len(TEMPLATE_SENTINEL)
            close = region.find(TEMPLATE_SENTINEL, v)
            if close == -1:
                # Truncated stream: keep the partial value honestly.
                args[key] = region[v:]
                return args, len(region)
            args[key] = region[v:close]
            pos = close + len(TEMPLATE_SENTINEL)
            if pos < len(region) and region[pos] in ",}":
                pos += 1
            continue
        # Non-sentineled value: up to the next ',' or '}' (no braces — a
        # brace here means we ran past the args region).
        end = len(region)
        for i in range(v, len(region)):
            if region[i] in ",}\n":
                end = i
                break
        value = region[v:end].strip()
        if not value:
            break
        args[key] = value.strip("'\"")
        pos = end
        if pos < len(region) and region[pos] in ",}":
            pos += 1
    return args, pos




def _template_call_regions(
    text: str,
) -> list[tuple[int, int, str, dict]]:
    """Locate pythonic template calls: (start, stop, name, args).

    Returns [] unless the literal <|"|> sentinel AND a call head are both
    present — no ordinary text (or a Klipper macro full of {braces}) can
    trigger this path. The region runs from the head through the end of the
    parsed args plus any trailing terminator tokens; if the args can't
    parse at all (prose happened to sit between head and sentinel) the
    region is dropped entirely.
    """
    if TEMPLATE_SENTINEL not in text:
        return []
    regions: list[tuple[int, int, str, dict]] = []
    for head in TEMPLATE_CALL_HEAD_RE.finditer(text):
        name = head.group(1)
        args, consumed = _parse_pythonic_args(text[head.end():])
        if not args:
            continue
        stop = head.end() + consumed
        # Consume trailing terminator tokens (<tool_call|>, <|tool_call|>,
        # </|tool_call|>) and any '}' the parser stopped before.
        while True:
            if stop < len(text) and text[stop] == "}":
                stop += 1
                continue
            m = TEMPLATE_TERM_RE.match(text, stop)
            if m:
                stop = m.end()
                continue
            break
        regions.append((head.start(), stop, name, args))
    return regions




def _strip_template_pythonic_calls(text: str) -> str:
    """Remove template call regions from visible text.

    Sentinel-gated regions (see _template_call_regions) plus the leaked
    head/tail tokens of non-sentineled variants. Regions are code-
    determined — never prose. The generic line-bounded cleanups only ate
    the FIRST line of a region, leaking the rest of a macro body into the
    chat bubble (AMBI-02).
    """
    regions = _template_call_regions(text)
    if regions:
        out: list[str] = []
        cursor = 0
        for start, stop, _name, _args in regions:
            out.append(text[cursor:start])
            cursor = max(cursor, stop)
        out.append(text[cursor:])
        text = "".join(out)
    return TEMPLATE_CALL_CLEANUP_RE.sub("", text)




def _strip_tool_residue(text: str) -> str:
    """Remove orphan tool-call markup (see TOOL_RESIDUE_RE) from visible text.

    A reply that was NOTHING but a fragment must come out empty, so the
    empty-response backstop can act on it instead of raw markup reaching the
    bubble. Blank lines left where a block was removed are collapsed.
    """
    return re.sub(r"\n{3,}", "\n\n", TOOL_RESIDUE_RE.sub("", text)).strip()




def _strip_tool_markup(content: str) -> str:
    """THE ordered cleanup chain for tool-call markup in visible text.

    One helper for EVERY site that strips tool syntax from assistant content
    (final visible reply, narration, follow-up assistant messages, the three
    assistant-history feeds, intent checks) so the chains cannot drift. All
    sites run the FULL chain — the union of the six historical per-site
    chains. The phase-2 review follow-up moved the last three holdouts (the
    edit-nudge, verdict-guard and ack-guard assistant-history feeds, which
    ran MCP_TOOL_BLOCK_RE only) onto this chain; the other sites already
    ran it and are unchanged. Order matters:

    1. template-pythonic regions first — they consume the multi-line bodies
       the line-bounded regexes below would only eat the head of;
    2. the opener-anchored regex families (fenced ```tool, native tokens,
       call/function syntax, bracket calls, DSML, XML <tool_calls>);
    3. the unterminated ```tool fence tail-strip (a truncated broken call);
    4. orphan residue (see TOOL_RESIDUE_RE) — tail-only native fragments with
       no opener for the regexes above to anchor on.

    The regex constants stay importable from ``api.ai_routes`` (tests import
    them directly). Returns the stripped text.
    """
    text = _strip_template_pythonic_calls(content)
    text = MCP_TOOL_BLOCK_RE.sub("", text)
    text = ALT_TOOL_CALL_CONTENT_RE.sub("", text)
    text = CALL_SYNTAX_CLEANUP_RE.sub("", text)
    text = FUNC_CALL_CLEANUP_RE.sub("", text)
    text = _strip_bracket_tool_calls(text)
    text = DSML_CLEANUP_RE.sub("", text)
    text = XML_TOOL_CALLS_CLEANUP_RE.sub("", text)
    text = UNTERMINATED_TOOL_FENCE_RE.sub("", text)
    return _strip_tool_residue(text)




def _empty_content_fallback(edit_session: "EditSession | None") -> str:
    """What to show when the model produced no visible text at all.

    The generic "try rephrasing" line is actively misleading once the tool
    turns have STAGED work: the review card sits right there while the bubble
    says nothing happened. In the bank106-r1 sweep (2026-09-29) that hit 11
    qids in ONE model's run — every one of them with a valid pendingEdits
    payload. Name the staged changes instead; the user's next action is to
    review them, not to rephrase the question.
    """
    edits = list(getattr(edit_session, "pending_edits", None) or [])
    if not edits:
        return ("I wasn't able to generate a response. "
                "Please try rephrasing your question.")
    files: list[str] = []
    for edit in edits:
        name = edit.get("file") if isinstance(edit, dict) else None
        if name and name not in files:
            files.append(name)
    plural = "change" if len(edits) == 1 else "changes"
    where = f" to {', '.join(files)}" if files else ""
    return (
        f"I staged {len(edits)} {plural}{where} for your review, but my "
        "summary didn't come through. Approve or discard the card below — "
        "or ask me to explain the change."
    )




def _extract_format0_template_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 0 strategy: pythonic native-template calls inside <|"|>-quoted regions."""
    calls: list[dict] = []

    # Format 0: pythonic native-template calls with <|"|>-quoted values
    # (multi-line macro bodies the line-bounded formats cannot see). Gated
    # on the sentinel AND known tool names — see TEMPLATE_CALL_HEAD_RE.
    tmpl_known = {t["name"] for t in _mcp_server._list_tools()} | set(EDIT_TOOL_NAMES)
    tmpl_known.add(ai_prompts.LOAD_SKILL_SPEC["name"])
    tmpl_known.add(ai_prompts.LIST_HARDWARE_SPEC["name"])
    for _start, _stop, t_name, t_args in _template_call_regions(text):
        if t_name not in tmpl_known:
            continue
        key = repr((t_name, sorted(t_args.items())))
        if key in seen_contents:
            continue
        seen_contents.add(key)
        calls.append({"name": t_name, "arguments": t_args})

    return calls




def _extract_format1_fenced_json_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 1 strategy: fenced ```tool JSON blocks."""
    calls: list[dict] = []

    # Format 1: standard fenced ```tool block
    for match in MCP_TOOL_BLOCK_RE.finditer(text):
        raw_json = match.group(1).strip()
        if not raw_json or raw_json in seen_contents:
            continue
        seen_contents.add(raw_json)
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            parsed = None
        if not isinstance(parsed, dict):
            # Broken JSON inside an explicit tool fence — attempt mechanical
            # recovery (python-call form, smart/single quotes) before giving
            # up. The fence is unambiguous tool intent, not prose.
            recovered_call = _recover_fenced_tool_call(raw_json)
            if recovered_call:
                # Counted so the A/B can separate silent recoveries from
                # re-prompt corrections (only the latter logs a WARNING).
                logger.debug(
                    "Recovered malformed tool fence | name=%s preview=%s",
                    recovered_call["name"], raw_json[:100].replace("\n", " "),
                )
                calls.append(recovered_call)
            continue
        name = parsed.get("name", "")
        arguments = parsed.get("arguments", {})
        if name and isinstance(arguments, dict):
            calls.append({"name": name, "arguments": arguments})

    return calls




def _extract_format2_native_token_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 2 strategy: native function-calling token payloads."""
    calls: list[dict] = []

    # Format 2: <|tool_call|> or <tool_call> native tokens
    for match in ALT_TOOL_CALL_CONTENT_RE.finditer(text):
        content = match.group(1).strip()
        if not content or content in seen_contents:
            continue
        if TEMPLATE_SENTINEL in content:
            # Pythonic template head (Format 0 owns these): this format is
            # line-bounded and would extract a truncated duplicate call
            # from the first line of a multi-line sentinel value.
            continue
        seen_contents.add(content)

        # Try parsing as JSON first
        parsed: dict | None = None
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            pass

        if isinstance(parsed, dict):
            name = parsed.get("name", "")
            arguments = parsed.get("arguments", {})
            if name and isinstance(arguments, dict):
                calls.append({"name": name, "arguments": arguments})
                continue

        # Try parsing "call name{...}" or "name{...}" syntax
        call_match = CALL_SYNTAX_RE.match(content)
        if call_match:
            name = call_match.group(1)
            args_text = call_match.group(2)
            if name:
                recovered = _recover_tool_call(name, args_text)
                if recovered:
                    calls.append({"name": recovered[0], "arguments": recovered[1]})
                    continue
                arguments = _parse_kwargs(args_text)
                calls.append({"name": name, "arguments": arguments})
                continue

        # Try parsing multi-line YAML-style: call:name\nkey: val\nkey2: val2
        # (used by some Gemma variants)
        # ALT_TOOL_CALL_CONTENT_RE only captured first line, so read rest
        # of the tool call from the original text starting after the match.
        name_match = re.match(r"(?:call[\s:]?\s*)?(?:tool_call[\s:]*)?(\w+)", content)
        if name_match and name_match.group(1):
            tool_name = name_match.group(1)
            # Scan subsequent lines in original text for key:value pairs
            remaining = text[match.end():]
            arguments = {}
            for line in remaining.split("\n"):
                line = line.strip()
                if not line:
                    break  # blank line = end of tool call
                kv_match = re.match(r"(\w+)\s*[:=]\s*(.+)", line)
                if kv_match:
                    key = kv_match.group(1)
                    val = kv_match.group(2).strip().strip('"').strip("'")
                    arguments[key] = val
                else:
                    break  # non-key:value line = end of tool call
            if arguments:
                calls.append({"name": tool_name, "arguments": arguments})

    return calls




def _extract_format3_python_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 3 strategy: Python-style name(...) calls without wrapper tokens."""
    calls: list[dict] = []

    # Format 3: Python-style name(arg1="val1", arg2=123) (no wrapper tokens)
    # This is checked on the full text, not inside a tag wrapper.
    for match in FUNC_CALL_RE.finditer(text):
        content = match.group(0).strip()
        if not content or content in seen_contents:
            continue
        seen_contents.add(content)
        name = match.group(1)
        args_text = match.group(2) if match.lastindex and match.lastindex >= 2 else ""
        if name:
            arguments = _parse_kwargs(args_text)
            calls.append({"name": name, "arguments": arguments})

    return calls




def _extract_format4_brace_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 4 strategy: name{...} brace-style calls without wrapper tokens."""
    calls: list[dict] = []

    # Format 4: name{args} or call name{args} (no wrapper tokens)
    # Checked on the full text, not inside a tag wrapper.
    for match in CALL_SYNTAX_RE.finditer(text):
        content = match.group(0).strip()
        if not content or content in seen_contents:
            continue
        seen_contents.add(content)
        name = match.group(1)
        args_text = match.group(2)
        if name:
            recovered = _recover_tool_call(name, args_text)
            if recovered:
                calls.append({"name": recovered[0], "arguments": recovered[1]})
                continue
            arguments = _parse_kwargs(args_text)
            calls.append({"name": name, "arguments": arguments})

    return calls




def _extract_format5_dsml_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 5 strategy: DeepSeek DSML invoke/parameter markup."""
    calls: list[dict] = []

    # Format 5: DeepSeek DSML (Data Structure Markup Language) tool calls.
    # DeepSeek V3.2/V4 native format; some serving stacks return the markup
    # in message.content instead of structured tool_calls.
    for invoke_match in DSML_INVOKE_RE.finditer(text):
        name = invoke_match.group(1).strip()
        body = invoke_match.group(2)
        if not name or body in seen_contents:
            continue
        seen_contents.add(body)
        arguments: dict = {}
        for param_match in DSML_PARAM_RE.finditer(body):
            key = param_match.group(1).strip()
            value = param_match.group(2).strip()
            if key:
                arguments[key] = value
        calls.append({"name": name, "arguments": arguments})

    return calls




def _extract_format6_xml_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 6 strategy: bare XML invoke/parameter markup."""
    calls: list[dict] = []

    # Format 6: bare XML tool-call blocks (Anthropic/DeepSeek style):
    #   <tool_calls><invoke name="name"><parameter name="k">v</parameter>
    #   </invoke></tool_calls>
    # Emitted as plain text by models that ignore the no-tools instruction
    # during an empty-response re-prompt.
    for xml_match in XML_INVOKE_RE.finditer(text):
        name = xml_match.group(1).strip()
        body = xml_match.group(2)
        if not name or body in seen_contents:
            continue
        seen_contents.add(body)
        arguments = {}
        for param_match in XML_PARAM_RE.finditer(body):
            key = param_match.group(1).strip()
            value = param_match.group(2).strip()
            if key:
                arguments[key] = value
        calls.append({"name": name, "arguments": arguments})

    return calls




def _extract_format7_bracket_calls(text: str, seen_contents: set[str]) -> list[dict]:
    """Format 7 strategy: bracket-wrapped calls, gated on known tool names."""
    calls: list[dict] = []

    # Format 7: bracket-wrapped calls [name(k=v, ...)] (see BRACKET_CALL_RE).
    # Gated on known tool names — config headers ([probe]) and prose with
    # parens must never extract as calls.
    known_tool_names = {t["name"] for t in _mcp_server._list_tools()}
    known_tool_names.add(ai_prompts.LIST_HARDWARE_SPEC["name"])
    for bracket_match in BRACKET_CALL_RE.finditer(text):
        content = bracket_match.group(0).strip()
        if not content or content in seen_contents:
            continue
        name = bracket_match.group(1).strip()
        if name not in known_tool_names:
            continue
        seen_contents.add(content)
        arguments = _parse_kwargs(bracket_match.group(2).strip())
        calls.append({"name": name, "arguments": arguments})

    return calls




# Ordered strategy table: the historical Format 0..7 ladder, EXACT same
# order. Each strategy appends its format's calls and mutates the SHARED
# seen_contents dedupe set passed in by _extract_tool_calls, so the first
# format to claim a piece of markup emits it and later formats skip it.
_TOOL_CALL_STRATEGIES = (
    _extract_format0_template_calls,
    _extract_format1_fenced_json_calls,
    _extract_format2_native_token_calls,
    _extract_format3_python_calls,
    _extract_format4_brace_calls,
    _extract_format5_dsml_calls,
    _extract_format6_xml_calls,
    _extract_format7_bracket_calls,
)




def _extract_tool_calls(text: str) -> list[dict]:
    """Extract tool calls from a model's response text.

    Applies _TOOL_CALL_STRATEGIES in order (the historical Format
    0..7 ladder) over the same text, sharing ONE seen_contents dedupe
    set across all formats: the first format to claim a piece of
    markup emits it, later formats skip it.

    Handles several formats:
      0. pythonic native-template calls with <|"|>-quoted values
         (multi-line macro bodies the line-bounded formats cannot see)
      1. ```tool
         {"name": "...", "arguments": {...}}
         ```
      2. <|tool_call|>{"name": "...", "arguments": {...}} or
         <|tool_call|> call name{arg1="val1", arg2="val2"}
         (native function-calling token from DeepSeek, Llama 3.1+, Qwen, etc.)
      3. name(arg1="val1", arg2=123)
         (Python-style function call without wrapper tokens)
      4. name{arg1="val1", arg2="val2"}
         (brace-style call without wrapper tokens)
      5. DeepSeek DSML:
         <||DSML||invoke name="name">
           <||DSML||parameter name="arg1" string="true">val1</||DSML||parameter>
         </||DSML||invoke>
         (DeepSeek V3.2/V4 native format; returned as plain text by some
         serving stacks instead of structured tool_calls)
      6. Bare XML:
         <tool_calls><invoke name="name">
           <parameter name="arg1">val1</parameter>
         </invoke></tool_calls>
         (Anthropic/DeepSeek style, emitted as plain text by models that
         ignore a no-tools re-prompt)
      7. Bracket-wrapped [name(k=v, ...)] calls, gated on known tool
         names (BRACKET_CALL_RE)
    """
    calls: list[dict] = []
    seen_contents: set[str] = set()
    for strategy in _TOOL_CALL_STRATEGIES:
        calls.extend(strategy(text, seen_contents))
    calls = _unwrap_generic_tool_calls(calls)
    if calls:
        names = [c["name"] for c in calls]
        logger.debug("Extracted %d tool call(s): %s", len(calls), names)
    return calls




# Generic wrapper names a template can emit around the REAL call:
#   call:tool{name: "search_klipper_docs", arguments: {...}}
# No real KWC/MCP tool uses any of these names, so seeing one with a
# `name` argument that resolves to a known tool is a literal-shape
# unwrap, not intent inference.
GENERIC_TOOL_WRAPPERS = frozenset({
    "tool", "tool_call", "function", "functions", "call", "invoke",
})




def _balanced_json_object(s: str) -> str | None:
    """Return the first balanced {...} object in s (quote-aware), else None."""
    start = s.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i + 1]
    return None




def _unwrap_generic_tool_calls(calls: list[dict]) -> list[dict]:
    """Unwrap call:tool{name: X, arguments: {...}} to name=X.

    Observed live 2026-09-15 (TRIDENT-16, gemma-4-12b via llama.cpp): the
    served template rendered `call:tool{name: "search_klipper_docs",
    arguments: {...}}`; the line-bounded extractor took `tool` as the
    function name and stringified the inner arguments, so the hallucination
    guard skipped a LEGITIMATE call and the answer degraded to ungrounded
    prose. Only unwraps when the wrapper name is generic AND the inner
    name is a known tool (literal-shape inspection only).
    """
    known = {t["name"] for t in _mcp_server._list_tools()} | set(EDIT_TOOL_NAMES)
    known.add(ai_prompts.LOAD_SKILL_SPEC["name"])
    known.add(ai_prompts.LIST_HARDWARE_SPEC["name"])
    out: list[dict] = []
    for call in calls:
        name = call.get("name", "")
        args = call.get("arguments")
        inner_name = args.get("name") if isinstance(args, dict) else None
        if (
            name in GENERIC_TOOL_WRAPPERS
            and isinstance(inner_name, str)
            and inner_name.strip() in known
        ):
            inner = args.get("arguments", {})
            if isinstance(inner, str):
                obj_text = _balanced_json_object(inner)
                parsed = None
                if obj_text:
                    try:
                        parsed = json.loads(obj_text)
                    except json.JSONDecodeError:
                        parsed = None
                inner = parsed if isinstance(parsed, dict) else _parse_kwargs(inner)
            if not isinstance(inner, dict):
                inner = {}
            call = {"name": inner_name.strip(), "arguments": inner}
        if call not in out:
            out.append(call)
    return out




_KWARG_PAIR_RE = re.compile(r"\s*(\w+)\s*[=:]\s*(.*)$", re.DOTALL)


_KWARG_AHEAD_RE = re.compile(r"\s*\w+\s*[=:]")


# Body-carrying write args. The lenient inner-quote scanner below is only
# sound for these values (Klipper/Jinja bodies are quote-heavy and its
# lookahead rule converges there); among SHORT identifier values a dropped
# quote is genuinely ambiguous and must route to the re-prompt instead of
# being "recovered" into plausible-but-wrong args.
_WRITE_BODY_ARG_RE = re.compile(r'"(?:content|text|new_text|old_text)"\s*:')




def _parse_kwargs(args_text: str) -> dict:
    """Parse keyword arguments from text like 'arg1="val1", arg2=123, key="value"'.

    Handles both colon and equals separators, quoted and unquoted values.
    Splitting is nesting- and quote-aware (Phase-5 text-protocol parity,
    2026-09-24): a value may itself be an object — the llama.cpp wrapper
    renders `call:tool{name: "config_edit", arguments: {op: "set_param",
    file: "printer.cfg", ...}}` with UNQUOTED inner keys, and the old lazy
    regex stopped at the first nested brace, keeping only the opening pair
    and silently dropping every later argument (a write call survived with
    `{"op": "set_param"}` while file/section/key/value vanished). A comma
    separates arguments only at depth 0, outside quotes, and only when what
    follows looks like `key=`/`key:`. An object wrapper around the WHOLE
    text is unwrapped first (the inner fragment arrives braced).
    """
    text = args_text.strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    start = 0
    for i, ch in enumerate(text):
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0 and _KWARG_AHEAD_RE.match(text, i + 1):
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    arguments: dict = {}
    for part in parts:
        arg_match = _KWARG_PAIR_RE.match(part)
        if not arg_match:
            continue
        arg_name = arg_match.group(1)
        arg_value = arg_match.group(2).strip()
        # Strip ONE matched surrounding quote pair. The old .strip('"\'')
        # also ate quotes that belonged to the value itself.
        if len(arg_value) >= 2 and arg_value[0] == arg_value[-1] \
                and arg_value[0] in "\"'":
            arg_value = arg_value[1:-1]
        arguments[arg_name] = arg_value
    return arguments




# Unterminated ```tool fence: the model opened a tool block and the stream
# ended (or it forgot the closing fence). Such a fence is never legitimate
# content. Bounded at the first BLANK line (review finding #11): fence
# bodies never contain blank lines, but qwen-class models sometimes open a
# broken fence and then recover with real prose — consuming to
# end-of-content silently deleted that answer.
UNTERMINATED_TOOL_FENCE_RE = re.compile(
    r"```tool\b(?:[^\n]*\n)?(?:(?!```)[^\n]+\n)*(?:(?!```)[^\n]*$)?"
)


# Python-call form inside a ```tool fence: name(k=v, ...) / call name(...).
_FENCED_PY_CALL_RE = re.compile(
    r"^(?:call[\s:]?\s*)?(\w+)\s*\((.*)\)\s*$",
    re.DOTALL,
)


# Brace-call form inside a ```tool fence: name{k=v, ...} / call name{...}.
_FENCED_BRACE_CALL_RE = re.compile(
    r"^(?:call[\s:]?\s*)?(\w+)\s*\{(.*)\}\s*$",
    re.DOTALL,
)




def _escape_inner_quotes_json(raw_json: str) -> str | None:
    """Normalize a JSON object whose string values contain unescaped
    double quotes.

    Deterministic scanner, fence-scoped only (a ```tool fence is
    explicit tool intent, never prose): inside a string value, a quote
    terminates the string ONLY when the next non-space character is
    one of , : } ] or the input ends; otherwise it is escaped into the
    value. Klipper macro bodies are full of quotes (SET_LED, Jinja
    string comparisons) and gemma-4-12b emits them raw inside
    config_write JSON content strings (AMBI-02 r6 2026-09-15: the same
    unparseable fence reappeared across 3 nudge rounds + 2 empty
    re-prompts, nothing staged). Genuinely ambiguous shapes close
    early, the retry fails, and the existing re-prompt path takes
    over - fail-closed, same as before.
    """
    Q = chr(34)   # double-quote
    B = chr(92)   # backslash
    WS = " " + chr(9) + chr(13) + chr(10)
    CLOSE = ",:}]"
    out: list[str] = []
    in_str = False
    depth = 0
    i = 0
    n = len(raw_json)
    while i < n:
        c = raw_json[i]
        if in_str:
            if c == B and i + 1 < n:
                out.append(c)
                out.append(raw_json[i + 1])
                i += 2
                continue
            if c == Q:
                j = i + 1
                while j < n and raw_json[j] in WS:
                    j += 1
                if j >= n or raw_json[j] in CLOSE:
                    in_str = False
                    out.append(c)
                else:
                    out.append(B + Q)
            else:
                out.append(c)
        else:
            if c == Q:
                in_str = True
            elif c in "{[":
                depth += 1
            elif c in "}]":
                depth -= 1
            out.append(c)
        i += 1
    # Truncated stream (model hit max_tokens mid-fence — observed live:
    # fence ends `...rear"}` with the closing outer brace missing). Close
    # the open string and append the missing closers; the delta validator
    # still gates the result, so a partial body fails honestly instead of
    # the whole write vanishing.
    if in_str:
        out.append(Q)
    if depth < 0 or depth > 2:
        return None
    if depth:
        out.append("}" * depth)
    return "".join(out)




def _recover_fenced_tool_call(raw_json: str) -> dict | None:
    """Recover a tool call from a ```tool fence whose JSON failed to parse.

    A ```tool fence is explicit tool-call intent, so repairs are scoped to
    fence bodies ONLY (never guessed from prose, per the intent law). Small
    models (qwen 4B class) produce three recurring breakage shapes here:
    python-style ``name(k=v)``, single/smart-quoted pseudo-JSON, and
    unescaped quotes inside values. All are mechanically recoverable.
    """
    # 0) Relaxed JSON retry: `strict=False` accepts LITERAL newlines/tabs
    #    inside string values. The config_write/config_edit content values
    #    ARE multi-line files, and gemma-4-12b emits the macro body with
    #    raw newlines instead of \n escapes (AMBI-02 r4 2026-09-15: the
    #    fence was valid-looking, repeated across 3 nudge rounds, burned
    #    31k tokens, then truncated). Fence-boundary only, so prose is
    #    never touched — the fence is explicit tool intent.
    try:
        parsed = json.loads(raw_json, strict=False)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        name = parsed.get("name", "")
        arguments = parsed.get("arguments", {})
        if isinstance(name, str) and name and isinstance(arguments, dict):
            return {"name": name, "arguments": arguments}
    # 1) Smart quotes → ASCII, then plain JSON retry.
    normalized = (
        raw_json.replace("\u201c", '"').replace("\u201d", '"')
        .replace("\u2018", "'").replace("\u2019", "'")
    )
    if normalized != raw_json:
        try:
            parsed = json.loads(normalized)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            name = parsed.get("name", "")
            arguments = parsed.get("arguments", {})
            if isinstance(name, str) and name and isinstance(arguments, dict):
                return {"name": name, "arguments": arguments}
    # 2) Python call form: name(k=v, ...).
    call_match = _FENCED_PY_CALL_RE.match(normalized.strip())
    if call_match and call_match.group(1):
        return {
            "name": call_match.group(1),
            "arguments": _parse_kwargs(call_match.group(2)),
        }
    # 3) Brace call form: name{k=v, ...}. The brace body may itself be
    #    JSON (llama.cpp `call:tool{"name": ..., "arguments": {...}}`
    #    decoration) — try that before treating it as bare kwargs.
    brace_match = _FENCED_BRACE_CALL_RE.match(normalized.strip())
    if brace_match and brace_match.group(1):
        try:
            parsed = json.loads("{" + brace_match.group(2) + "}")
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            name = parsed.get("name", "")
            arguments = parsed.get("arguments", {})
            if isinstance(name, str) and name and isinstance(arguments, dict):
                return {"name": name, "arguments": arguments}
        return {
            "name": brace_match.group(1),
            "arguments": _parse_kwargs(brace_match.group(2)),
        }
    # 4) Single-quoted pseudo-JSON (only when there are no double quotes to
    #    protect): {"name": ...} with ' throughout.
    if "'" in normalized and '"' not in normalized:
        try:
            parsed = json.loads(normalized.replace("'", '"'))
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            name = parsed.get("name", "")
            arguments = parsed.get("arguments", {})
            if isinstance(name, str) and name and isinstance(arguments, dict):
                return {"name": name, "arguments": arguments}
    # 5) Unescaped double quotes inside string VALUES (macro bodies).
    # Gated to the write tools AND to a body-carrying argument: only
    # config_write/config_edit carry file bodies full of quotes, where the
    # lookahead rule converges. For short identifier values (read_user_config
    # etc., and write calls whose only args are op/file/section/key/value),
    # unescaped quotes are genuinely ambiguous and MUST route to the
    # re-prompt instead of executing corrupted args (locked by
    # test_chat_proxy_malformed_tool_call_gets_one_format_reprompt for reads
    # and test_config_edit_short_value_corruption_routes_to_reprompt for
    # writes — the scanner used to run on ANY config_edit fence and
    # "recovered" a corrupted set_param with the section swallowing
    # `printer" key: max_accel`, Phase-5 parity probe 2026-09-24).
    if re.search(r'"name"\s*:\s*"(?:config_write|config_edit)"', normalized) \
            and _WRITE_BODY_ARG_RE.search(normalized):
        escaped = _escape_inner_quotes_json(normalized)
    else:
        escaped = None
    if escaped:
        try:
            parsed = json.loads(escaped, strict=False)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            name = parsed.get("name", "")
            arguments = parsed.get("arguments", {})
            if isinstance(name, str) and name and isinstance(arguments, dict):
                return {"name": name, "arguments": arguments}
    return None




def _known_tool_names() -> set[str]:
    """Every tool name the chat loop can dispatch.

    MCP server tools plus the chat-layer extras: the write tools, `load_skill`
    (the model-triggered skill gate is product behavior) and
    `list_hardware`. Three copies of this
    set used to live inline (extractor, generic-wrapper unwrap, loop) — they are
    ONE surface, so keep them from drifting.
    """
    known = {t["name"] for t in _mcp_server._list_tools()} | set(EDIT_TOOL_NAMES)
    known.add(ai_prompts.LOAD_SKILL_SPEC["name"])
    known.add(ai_prompts.LIST_HARDWARE_SPEC["name"])
    return known




# A ```json-fenced block (models use json/json5/javascript labels) whose body
# is a bare tool call. The ```tool extractor cannot see these, so without the
# malformed guard the loop reads the reply as prose and ships the raw JSON
# into the chat bubble (qwen3.5-4b text arm, EDIT-06, 2026-09-24).
_JSON_FENCE_RE = re.compile(
    r"```(?:json|jsonc|json5|javascript|js)[ \t]*\n(.*?)```", re.DOTALL
)




def _json_fence_tool_call(text: str) -> bool:
    """True when a ```json fence IS a tool call, not display JSON.

    Literal shape only, fail-closed: the fence body must parse as ONE object
    carrying a `name` that is a KNOWN tool plus an `arguments` object. Unknown
    names, config content, and JSON examples in prose are never treated as
    intent — the guard only asks for one format correction (it never executes
    the fenced call; execution stays a ```tool-fence privilege).
    """
    known: set[str] | None = None
    for match in _JSON_FENCE_RE.finditer(text):
        try:
            obj = json.loads(match.group(1).strip(), strict=False)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        name = obj.get("name")
        # `arguments` must be PRESENT and an object: a bare {"name": …} is a
        # fragment (often a prose example), not a call shape.
        if "arguments" not in obj or not isinstance(obj.get("arguments"), dict):
            continue
        if not isinstance(name, str):
            continue
        if known is None:
            known = _known_tool_names()
        if name.strip() in known:
            return True
    return False




def _malformed_tool_call_detected(text: str, calls: list[dict]) -> bool:
    """True when the reply contains tool-call intent that failed to parse.

    Deterministic post-hoc detection over explicit ```tool protocol fences
    only: a fence body that mentions a name/call shape but yielded no call,
    or an unterminated ```tool fence (truncated stream). Prose that merely
    mentions tools never triggers this.
    """
    if calls:
        return False
    if _json_fence_tool_call(text):
        return True
    for fence in MCP_TOOL_BLOCK_RE.finditer(text):
        body = fence.group(1)
        if re.search(r"\bname\b|\bcall\b|\w+\s*[({]", body):
            return True
    return bool(UNTERMINATED_TOOL_FENCE_RE.search(text))




# One protocol-correction re-prompt for a malformed tool call. The broken
# call is NEVER quoted (REPAIR-01: models copy broken drafts verbatim) —
# the model only gets the exact format and a clean path back.
MALFORMED_TOOL_REPROMPT_LIMIT = 1


MALFORMED_TOOL_FORMAT_FEEDBACK = (
    "Your previous response contained a tool call that could not be parsed, "
    "so it was not executed. Do not copy or repeat your previous response. "
    'To call a tool, respond with exactly one fenced block in this format:\n\n'
    "```tool\n"
    '{"name": "<tool_name>", "arguments": {"key": "value"}}\n'
    "```\n\n"
    'Use double quotes around every name and string value, keep the JSON on '
    'valid one-line or multi-line form, and always close the fence. If you '
    "no longer need a tool, answer the user's question directly in text "
    "instead."
)




# ── Repeat-read guard ───────────────────────────────────────────────────
#
# Live flash-next full-bank 2026-09-23: every timeout-class ERROR was a
# tool-loop that stopped CONVERGING and started re-reading — read_user_config
# x10 (LIVE-01), x12 (SKILL-05), x6 (TRIDENT-16); search_klipper_docs x9/x6.
# Identical (name, arguments) calls return identical text, so rounds 2..n
# add tokens and wall-clock but zero information — and the bigger context
# makes each following turn slower, ending at the harness timeout with no
# answer. The guard serves a lean directive instead of re-executing a
# call it already ran THIS request.
#
# Scope is deliberately narrow (intent law): literal (name, canonical-JSON
# args) equality only — never similarity, never intent. Only idempotent
# PURE-READ tools are guarded; validation tools are excluded because a
# re-validate after an edit is a legitimate convergence check, and write
# tools already have their own identical-failure ladder in EditSession.
REPEAT_GUARD_TOOLS = frozenset({
    "read_user_config",
    "list_user_configs",
    "list_user_config_sections",
    "search_user_configs",
    "read_klipper_doc",
    "search_klipper_docs",
    "list_klipper_docs",
    "get_config_reference_section",
    "list_config_reference_sections",
    "read_example_config",
    "search_example_configs",
    "get_section_schema",
})



REPEAT_READ_FEEDBACK = (
    "ALREADY RETRIEVED — this exact call ran earlier in this request and "
    "returned the identical result, which is still in this conversation. "
    "It was not executed again. Repeating identical reads will never add "
    "information: use the result you already have (apply the edit, or "
    "answer the user), or change strategy with a DIFFERENT query."
)




def _repeat_read_key(tool_call: dict) -> str:
    """Literal dedup key: tool name + canonical JSON of its arguments.

    Returns '' for anything outside REPEAT_GUARD_TOOLS so callers can skip
    cheaply. sort_keys makes argument ordering irrelevant; everything else
    is exact.
    """
    name = tool_call.get("name", "")
    if name not in REPEAT_GUARD_TOOLS:
        return ""
    try:
        args = json.dumps(tool_call.get("arguments") or {},
                          sort_keys=True, default=str)
    except (TypeError, ValueError):
        args = repr(tool_call.get("arguments"))
    return f"{name}|{args}"




def _strip_bracket_tool_calls(text: str) -> str:
    """Strip bracket-wrapped tool calls whose name is a REAL tool.

    Name-gated mirror of BRACKET_CALL_RE: only known tool names are removed,
    so config section headers ([probe], [include printer.cfg]) and prose with
    parens survive the cleanup chain.
    """
    known_tool_names = {t["name"] for t in _mcp_server._list_tools()}
    known_tool_names.add(ai_prompts.LIST_HARDWARE_SPEC["name"])
    return BRACKET_CALL_RE.sub(
        lambda m: "" if m.group(1).strip() in known_tool_names else m.group(0),
        text,
    )




# llama.cpp/Gemma text-protocol templates wrap tool calls in decoration
# tokens where the visible name is NOT the tool name:
#   call:tool{"name": "...", "arguments": {...}}   <- real name in JSON body
#   call:tool_use_search_klipper_docs{query: ...}  <- real name in the token
#   tool\n{"name": "...", "arguments": {...}}      <- bare 'tool' token
# The generic parser sees name='tool' / 'tool_use_<NAME>' and the calls get
# discarded by the hallucinated-tool guard, leaving an empty response. Recover
# the real name before that guard runs.
_TOOL_DECORATION_RE = re.compile(r"tool_(?:use|call)_(.+)")




def _recover_tool_call(token: str, args_text: str) -> tuple[str, dict] | None:
    """Recover (name, arguments) from a decorated tool-call token.

    Returns None when the token is a plain tool name — the caller then falls
    back to the generic extraction.
    """
    # 1) The args body is JSON with explicit name + arguments. The generic
    #    CALL_SYNTAX_RE strips the outer braces, so try the fragment both
    #    bare and re-wrapped.
    for candidate in (args_text, "{" + args_text + "}"):
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            name = parsed.get("name")
            arguments = parsed.get("arguments")
            if isinstance(name, str) and name and isinstance(arguments, dict):
                return name, arguments
            break
    # 2) The token embeds the name: tool_use_<NAME> / tool_call_<NAME>.
    m = _TOOL_DECORATION_RE.match(token)
    if m:
        return m.group(1), _parse_kwargs(args_text)
    return None
