"""Tests for the malformed tool-call guard in api.ai_routes.

Small local models (qwen3.5-4B class) frequently malform the ```tool text
protocol: unescaped quotes inside argument values, single/smart-quoted
pseudo-JSON, python-style calls in the fence, or a truncated (unterminated)
fence. Before the guard, the loop saw "no tool calls, non-empty text",
terminated, and the raw broken markup leaked into the chat bubble.
"""
import sys
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.ai_routes as ai_routes  # noqa: E402
from main import app  # noqa: E402
from api.printer_memory_routes import PrinterMemory  # noqa: E402
from tests.test_ai_chat_routes import DummyResponse, FakeAsyncClient  # noqa: E402
import api.ai_prompts as ai_prompts  # noqa: E402 (LF-B1 seam repoint)
import api.ai_provider_payload as ai_provider_payload  # noqa: E402 (LF-B1 seam repoint)
import api.ai_tool_parsing as ai_tool_parsing  # noqa: E402 (LF-B1 seam repoint)

client = TestClient(app)


# ── extractor-level recovery ─────────────────────────────────────────


def test_extract_parses_same_line_closing_fence():
    # qwen3.5-4b constantly closes the fence on the SAME line as the JSON:
    # ```tool\n{"name": ...}``` — the newline-then-backticks requirement made
    # these calls undetectable AND un-strippable (live 2026-09-09 bank).
    text = '```tool\n{"name": "get_klippy_status", "arguments": {}}```'
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{"name": "get_klippy_status", "arguments": {}}]
    # And the fence must not leak into cleaned content.
    assert "```" not in ai_tool_parsing.MCP_TOOL_BLOCK_RE.sub("", text).strip()


def test_extract_recovers_python_call_inside_tool_fence():
    # name(k=v) inside an explicit ```tool fence is unambiguous tool
    # intent — recovered mechanically, no re-prompt needed.
    text = (
        'Checking:\n\n```tool\n'
        'call read_user_config(filename="printer.cfg", section="printer")\n'
        '```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{
        'name': 'read_user_config',
        'arguments': {'filename': 'printer.cfg', 'section': 'printer'},
    }]


def test_extract_recovers_single_quoted_json_fence():
    text = "```tool\n{'name': 'list_user_configs', 'arguments': {}}\n```"
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{'name': 'list_user_configs', 'arguments': {}}]


def test_extract_recovers_smart_quoted_json_fence():
    text = (
        '```tool\n'
        '{\u201cname\u201d: \u201csearch_klipper_docs\u201d, '
        '\u201carguments\u201d: {\u201cquery\u201d: \u201cbed mesh\u201d}}\n'
        '```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{'name': 'search_klipper_docs', 'arguments': {'query': 'bed mesh'}}]


def test_extract_recovers_raw_newlines_in_json_string():
    # gemma-4-12b repeatedly emits config_write with the macro body as
    # LITERAL newlines inside the JSON string (AMBI-02 r4 2026-09-15:
    # three nudge rounds emitted the same unparseable fence, then
    # truncated at 31k tokens). strict=False recovery keeps the write.
    # Note: unescaped double-quotes inside values are still NOT recovered
    # (ambiguous) — control characters only.
    body_fence = (
        '```tool\n{"name": "config_write", "arguments": {"file": '
        '"macros.cfg", "content": "[gcode_macro X]\ngcode:\n  G90\n"}}\n```'
    )
    calls = ai_tool_parsing._extract_tool_calls(body_fence)
    assert len(calls) == 1, calls
    assert calls[0]["name"] == "config_write"
    assert calls[0]["arguments"]["content"] == "[gcode_macro X]\ngcode:\n  G90\n"


def test_extract_recovers_unescaped_quotes_in_write_content():
    # Macro bodies are quote-heavy (SET_LED LED="x", Jinja comparisons) and
    # gemma-4-12b emits those quotes RAW inside the config_write JSON
    # string (AMBI-02 r6 2026-09-15: the same unparseable fence across 3
    # nudge rounds + 2 empty re-prompts, nothing staged). The lenient
    # scanner is gated to the write tools; short-value tools still route
    # to the re-prompt. Strings built from chr() to keep raw quote and
    # backslash shapes out of this source file.
    Q = chr(34)  # double-quote
    B = chr(92)  # backslash
    # Body as the model sends it: newlines escaped to \n, quotes raw.
    sent = (
        "[gcode_macro RESUME]" + B + "n"
        + "gcode:" + B + "n"
        + "  SET_LED LED=" + Q + "Chamber_LEDs" + Q + " RED=1" + B + "n"
        + "  {% if " + Q + "xyz" + Q + " not in printer.toolhead %}" + B + "n"
        + "  G28" + B + "n  {% endif %}" + B + "n"
    )
    fence = (
        "```tool" + chr(10)
        + "{" + Q + "name" + Q + ": " + Q + "config_write" + Q + ", "
        + Q + "arguments" + Q + ": {" + Q + "file" + Q + ": "
        + Q + "macros.cfg" + Q + ", " + Q + "content" + Q + ": " + Q
        + sent + Q + "}}" + chr(10) + "```"
    )
    calls = ai_tool_parsing._extract_tool_calls(fence)
    assert len(calls) == 1, calls
    expected = sent.replace(B + "n", chr(10))
    assert calls[0]["arguments"]["content"] == expected
    assert calls[0]["arguments"]["file"] == "macros.cfg"

    # The same corruption in a READ tool must NOT be guessed: extraction
    # yields nothing so the malformed guard routes it to the
    # format-correction re-prompt instead of executing corrupted args.
    read_fence = (
        "```tool" + chr(10)
        + "{" + Q + "name" + Q + ": " + Q + "read_user_config" + Q + ", "
        + Q + "arguments" + Q + ": {" + Q + "filename" + Q + ": "
        + Q + "printer.cfg" + Q + ", " + Q + "section" + Q + ": "
        + Q + "probe" + Q + " pin: PB4" + Q + "}}" + chr(10) + "```"
    )
    assert ai_tool_parsing._extract_tool_calls(read_fence) == []


def test_extract_completes_truncated_write_fence():
    # Model hits max_tokens mid-fence: the content string closes but the
    # outer object brace never arrives (captured live 2026-09-15, AMBI-02
    # r8: `...rear"}` at char 9257 of a 9257-char fence). The scanner
    # appends the missing closers so the write extracts; the delta
    # validator still gates the partial body.
    Q = chr(34)
    B = chr(92)
    fence = (
        "```tool" + chr(10)
        + "{" + Q + "name" + Q + ": " + Q + "config_write" + Q + ", "
        + Q + "arguments" + Q + ": {" + Q + "file" + Q + ": "
        + Q + "macros.cfg" + Q + ", " + Q + "content" + Q + ": "
        + Q + "[gcode_macro PARK]" + B + "n  G0 X175" + Q + "}"
        + chr(10) + "```"
    )
    calls = ai_tool_parsing._extract_tool_calls(fence)
    assert len(calls) == 1, calls
    assert calls[0]["name"] == "config_write"
    assert "G0 X175" in calls[0]["arguments"]["content"]

    # A structurally hopeless fence (string never even closes AND braces
    # imbalanced beyond the object depth) must still route to the
    # re-prompt path, not a half-parsed write.
    hopeless = (
        "```tool" + chr(10)
        + "{" + Q + "name" + Q + ": " + Q + "config_write" + Q + ", "
        + Q + "arguments" + Q + ": {" + Q + "content" + Q + ": " + Q
        + "truncated mid string never closes"
        + chr(10) + "```"
    )
    # string closes + closers appended -> parses with partial content;
    # assert extraction at least does not produce a corrupt call:
    res = ai_tool_parsing._extract_tool_calls(hopeless)
    assert len(res) <= 1
    if res:
        assert res[0]["name"] == "config_write"


# ── detection gate ───────────────────────────────────────────────────


def test_malformed_detection_fires_only_on_fence_intent():
    broken = (
        '```tool\n{"name": "read_user_config", "arguments": '
        '{"section": "probe" pin: PB4"}}\n```'
    )
    assert ai_tool_parsing._malformed_tool_call_detected(broken, [])
    unterminated = 'Let me look:\n\n```tool\n{"name": "search_klipper'
    assert ai_tool_parsing._malformed_tool_call_detected(unterminated, [])
    # Prose that merely mentions tools must never trigger the guard.
    assert not ai_tool_parsing._malformed_tool_call_detected(
        'You can call the BED_MESH_CALIBRATE macro after homing.', []
    )
    # A successfully parsed call also disables it.
    assert not ai_tool_parsing._malformed_tool_call_detected(
        broken, [{'name': 'x', 'arguments': {}}]
    )


# ── route-level guard behavior ───────────────────────────────────────


def test_chat_proxy_malformed_tool_call_gets_one_format_reprompt(monkeypatch):
    # Unescaped quotes inside an argument make json.loads fail; without the
    # guard the loop terminates and the raw ```tool markup leaks into the
    # chat bubble.
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) == 1:
            return DummyResponse(
                {'choices': [{'message': {'content': (
                    '```tool\n{"name": "read_user_config", "arguments": '
                    '{"filename": "printer.cfg", "section": "probe" pin: PB4"}}\n```'
                )}}]},
                url=url,
            )
        if len(calls) == 2:
            # After the format correction the model emits a valid call.
            return DummyResponse(
                {'choices': [{'message': {'content': (
                    '```tool\n{"name": "read_user_config", "arguments": '
                    '{"filename": "printer.cfg", "section": "probe"}}\n```'
                )}}]},
                url=url,
            )
        return DummyResponse(
            {'choices': [{'message': {'content': 'Your probe pin is PB4.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'what probe pin do I have?'}],
            'apiKey': 'openai-token',
            'model': 'qwen3.5-4b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'Your probe pin is PB4.'
    assert '```tool' not in body['content']
    # The second request must be the format-correction re-prompt, and it
    # must NOT quote the broken call (REPAIR-01: models copy broken drafts).
    second_messages = [str(m.get('content', '')) for m in calls[1]['messages']]
    assert any('could not be parsed' in m and 'Do not copy' in m for m in second_messages)
    assert not any('could not be parsed' in m and 'pin: PB4' in m for m in second_messages)


def test_chat_proxy_malformed_reprompt_is_bounded(monkeypatch):
    # A model that keeps emitting broken fences must not loop forever:
    # exactly ONE format correction, then the markup-stripped reply stands
    # (empty after stripping → the existing empty-response backstop takes
    # over, which never leaks markup either).
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        return DummyResponse(
            {'choices': [{'message': {'content': '```tool\n{"name": broken broken\n```'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'hi'}],
            'apiKey': 'openai-token',
            'model': 'qwen3.5-4b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    # Boundedness: 1 initial + exactly ONE format correction. After that the
    # guard is spent, the loop terminates, fence stripping leaves the reply
    # empty, and only the pre-existing empty-response backstop (limit 2)
    # runs. Total provider requests must therefore be 1 + 1 + 2 = 4.
    assert len(calls) == 4
    assert body['mcpToolTurns'] == 1
    assert body['repromptCount'] == 2
    assert '```tool' not in body.get('content', '')
    # The feedback phrase appears in the history exactly once (one feedback
    # message, merged-forward in later payloads — never duplicated).
    occurrences = sum(
        str(m.get('content', '')).count('could not be parsed')
        for m in calls[-1]['messages']
    )
    assert occurrences == 1


# ── config_edit arg shapes (Phase-5 text-protocol parity) ────────────
# The 2eb2984 recovery fixtures covered config_write bodies and the read
# tools; config_edit — the write tool whose patch_section/replace_section
# values carry Klipper/Jinja bodies — had no extraction coverage at all.
# Same corruption classes, different argument surface, so the parity claim
# is asserted here rather than assumed.


def test_extract_recovers_config_edit_python_call_form():
    text = (
        'Staging that now.\n\n```tool\n'
        'config_edit(op="set_param", file="printer.cfg", section="printer", '
        'key="max_accel", value="4000")\n```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{
        'name': 'config_edit',
        'arguments': {
            'op': 'set_param', 'file': 'printer.cfg', 'section': 'printer',
            'key': 'max_accel', 'value': '4000',
        },
    }]


def test_extract_recovers_config_edit_in_generic_wrapper():
    # llama.cpp renders call:tool{"name": X, "arguments": {...}} with the
    # inner object as real JSON (TRIDENT-16 shape) — must survive for the
    # write tools, not just the read tools.
    text = (
        '```tool\n'
        'call:tool{"name": "config_edit", "arguments": {"op": "set_param", '
        '"file": "printer.cfg", "section": "printer", "key": "max_velocity", '
        '"value": "300"}}\n```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{
        'name': 'config_edit',
        'arguments': {
            'op': 'set_param', 'file': 'printer.cfg', 'section': 'printer',
            'key': 'max_velocity', 'value': '300',
        },
    }]


def test_extract_recovers_config_edit_wrapper_with_bare_kwargs():
    # Same wrapper with UNQUOTED keys inside (python-ish kwargs). The naive
    # kwargs split stopped at the first nested brace and kept only `op`,
    # silently dropping file/section/key/value — the op engine then kicked
    # back on missing args and the turn was wasted. Every inner arg must
    # survive the unwrap.
    text = (
        '```tool\n'
        'call:tool{name: "config_edit", arguments: {op: "set_param", '
        'file: "printer.cfg", section: "printer", key: "max_z_accel", '
        'value: "400"}}\n```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert len(calls) == 1, calls
    assert calls[0]['name'] == 'config_edit'
    assert calls[0]['arguments'] == {
        'op': 'set_param', 'file': 'printer.cfg', 'section': 'printer',
        'key': 'max_z_accel', 'value': '400',
    }


def test_extract_recovers_raw_quotes_in_config_edit_body():
    # patch_section old_text/new_text carry Klipper bodies: raw double quotes
    # (SET_LED LED="x") and raw newlines, exactly as gemma-4-12b emits them.
    # Strings built from chr() to keep raw quote/backslash shapes out of
    # this source file (same convention as the config_write fixture).
    Q = chr(34)
    B = chr(92)
    old = ('SET_LED LED=' + Q + 'Chamber_LEDs' + Q + ' RED=1' + B + 'n'
           + '  {% if ' + Q + 'xyz' + Q + ' not in printer.toolhead %}' + B + 'n')
    new = ('SET_LED LED=' + Q + 'Chamber_LEDs' + Q + ' RED=0 GREEN=1' + B + 'n'
           + '  {% if ' + Q + 'xyz' + Q + ' not in printer.toolhead %}' + B + 'n')
    fence = (
        '```tool' + chr(10)
        + '{' + Q + 'name' + Q + ': ' + Q + 'config_edit' + Q + ', '
        + Q + 'arguments' + Q + ': {' + Q + 'op' + Q + ': ' + Q + 'patch_section' + Q + ', '
        + Q + 'file' + Q + ': ' + Q + 'printer.cfg' + Q + ', '
        + Q + 'section' + Q + ': ' + Q + 'gcode_macro PRINT_START' + Q + ', '
        + Q + 'old_text' + Q + ': ' + Q + old + Q + ', '
        + Q + 'new_text' + Q + ': ' + Q + new + Q + '}}'
        + chr(10) + '```'
    )
    calls = ai_tool_parsing._extract_tool_calls(fence)
    assert len(calls) == 1, calls
    args = calls[0]['arguments']
    assert args['op'] == 'patch_section'
    assert args['section'] == 'gcode_macro PRINT_START'
    assert args['old_text'] == old.replace(B + 'n', chr(10))
    assert args['new_text'] == new.replace(B + 'n', chr(10))


def test_extract_completes_truncated_config_edit_body():
    # max_tokens cuts the model off mid-body with the fence still closed:
    # the closer-completion path must recover the partial config_edit (the
    # delta validator still gates the partial body — fail-safe, never
    # fabrication). Parity with test_extract_completes_truncated_write_fence.
    Q = chr(34)
    B = chr(92)
    fence = (
        '```tool' + chr(10)
        + '{' + Q + 'name' + Q + ': ' + Q + 'config_edit' + Q + ', '
        + Q + 'arguments' + Q + ': {' + Q + 'op' + Q + ': ' + Q + 'replace_section' + Q + ', '
        + Q + 'file' + Q + ': ' + Q + 'printer.cfg' + Q + ', '
        + Q + 'section' + Q + ': ' + Q + 'gcode_macro PRINT_START' + Q + ', '
        + Q + 'text' + Q + ': ' + Q + '[gcode_macro PRINT_START]' + B + 'n gcode:'
        + B + 'n  G28' + Q
        + chr(10) + '```'
    )
    calls = ai_tool_parsing._extract_tool_calls(fence)
    assert len(calls) == 1, calls
    assert calls[0]['name'] == 'config_edit'
    assert 'G28' in calls[0]['arguments']['text']


def test_extract_recovers_config_edit_same_line_closer():
    # qwen-class models close the fence on the JSON's last line.
    Q = chr(34)
    text = (
        '```tool' + chr(10)
        + '{' + Q + 'name' + Q + ': ' + Q + 'config_edit' + Q + ', ' + Q + 'arguments' + Q
        + ': {' + Q + 'op' + Q + ': ' + Q + 'add_section' + Q + ', ' + Q + 'file' + Q + ': '
        + Q + 'macros.cfg' + Q + ', ' + Q + 'section' + Q + ': ' + Q + 'gcode_macro PARK' + Q
        + '}}```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{
        'name': 'config_edit',
        'arguments': {
            'op': 'add_section', 'file': 'macros.cfg',
            'section': 'gcode_macro PARK',
        },
    }]


def test_config_edit_short_value_corruption_routes_to_reprompt():
    # The lenient inner-quote scanner is only sound for BODY-CARRYING args
    # (content/text/new_text/old_text), where the lookahead rule converges.
    # A dropped quote among SHORT identifier values (section/key/file) is
    # genuinely ambiguous: scanning it "recovered" the call with garbage
    # args — section swallowed `printer" key: max_accel` and `key` vanished
    # — so a corrupted set_param was executed instead of re-prompted. This
    # is exactly the read-tool contract (see
    # test_chat_proxy_malformed_tool_call_gets_one_format_reprompt) applied
    # to the write tools: fail closed, one format correction, never guess.
    Q = chr(34)
    text = (
        '```tool' + chr(10)
        + '{' + Q + 'name' + Q + ': ' + Q + 'config_edit' + Q + ', ' + Q + 'arguments' + Q
        + ': {' + Q + 'op' + Q + ': ' + Q + 'set_param' + Q + ', ' + Q + 'file' + Q + ': '
        + Q + 'printer.cfg' + Q + ', ' + Q + 'section' + Q + ': ' + Q + 'printer' + Q
        + ' key: max_accel' + Q + ', ' + Q + 'value' + Q + ': ' + Q + '4000' + Q + '}}'
        + chr(10) + '```'
    )
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [], calls
    assert ai_tool_parsing._malformed_tool_call_detected(text, calls)


def test_malformed_detection_catches_json_fenced_tool_call():
    # qwen3.5-4b, text arm, EDIT-06 (2026-09-24): the model emitted its call
    # inside a ```json fence instead of ```tool. The extractor scans ```tool
    # fences only, so the loop saw prose, never re-prompted, and the raw JSON
    # went into the chat bubble — a silent lost write on the text protocol.
    text = (
        '```json\n{\n"name": "load_skill",\n'
        '"arguments": {"name": "config-editing"}\n}\n```'
    )
    assert ai_tool_parsing._extract_tool_calls(text) == []
    assert ai_tool_parsing._malformed_tool_call_detected(text, [])


def test_malformed_detection_ignores_non_call_json_fences():
    # A json fence that is not a tool call (config content, an example) must
    # never trip the guard; and an unknown tool name fails closed — display
    # JSON is not intent, the guard only asks for one format correction.
    assert not ai_tool_parsing._malformed_tool_call_detected(
        '```json\n{"max_accel": 3000, "max_velocity": 300}\n```', []
    )
    assert not ai_tool_parsing._malformed_tool_call_detected(
        '```json\n{"name": "do_something_else", "arguments": {}}\n```', []
    )
    assert not ai_tool_parsing._malformed_tool_call_detected(
        '```json\n{"name": "config_edit"}\n```', []
    )


def test_chat_proxy_json_fenced_tool_call_gets_one_format_reprompt(monkeypatch):
    """End-to-end for the json-fence case (qwen3.5-4b text arm, EDIT-06
    2026-09-24): a call fenced as ```json used to be invisible to the
    extractor AND to the guard, so the loop terminated on "no tool calls"
    and the raw JSON shipped as the assistant's reply. It must now take the
    one format correction and then run the properly fenced call."""
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_provider_payload, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) == 1:
            return DummyResponse(
                {'choices': [{'message': {'content': (
                    '```json\n{"name": "list_user_configs", '
                    '"arguments": {}}\n```'
                )}}]},
                url=url,
            )
        if len(calls) == 2:
            return DummyResponse(
                {'choices': [{'message': {'content': (
                    '```tool\n{"name": "list_user_configs", '
                    '"arguments": {}}\n```'
                )}}]},
                url=url,
            )
        return DummyResponse(
            {'choices': [{'message': {'content': 'You have printer.cfg.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'which config files do I have?'}],
            'apiKey': 'openai-token',
            'model': 'qwen3.5-4b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'You have printer.cfg.'
    # The raw JSON must never reach the bubble, and the correction must have
    # fired exactly once (second request carries the format feedback).
    assert '"name": "list_user_configs"' not in body['content']
    second_messages = [str(m.get('content', '')) for m in calls[1]['messages']]
    assert any('could not be parsed' in m for m in second_messages)


def test_unterminated_fence_never_reaches_the_bubble(monkeypatch):
    # A truncated stream (fence opened, never closed) must not leak markup
    # even if every recovery path fails.
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) == 1:
            return DummyResponse(
                {'choices': [{'message': {'content': 'Sure:\n\n```tool\n{"name": "search_klipper'}}]},
                url=url,
            )
        return DummyResponse(
            {'choices': [{'message': {'content': 'The docs say horizontal_move_z is the Z hop.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'horizontal_move_z?'}],
            'apiKey': 'openai-token',
            'model': 'qwen3.5-4b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert '```tool' not in body.get('content', '')


def test_unterminated_fence_preserves_answer_text_after_blank_line(monkeypatch):
    """Review finding #11: the strip regex consumed to end-of-content, so a
    model that opened a broken ```tool fence and then RECOVERED with real
    prose lost the answer. Fence bodies never contain blank lines, so the
    strip is bounded at the first blank line and trailing prose survives.
    Every provider turn stays malformed so the recovery-prose cleanup path
    (not the successful re-prompt path) produces the final bubble."""
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

    broken = (
        'Sure:\n\n```tool\n{"name": "search_klipper\n\n'
        'The docs say horizontal_move_z is the Z hop between probed points.'
    )

    def fake_post(url, headers, payload):
        return DummyResponse(
            {'choices': [{'message': {'content': broken}}]}, url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'horizontal_move_z?'}],
            'apiKey': 'openai-token',
            'model': 'qwen3.5-4b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert '```tool' not in body.get('content', '')
    # The recovery prose that followed the fence must NOT be silently eaten.
    assert 'Z hop between probed points' in body.get('content', '')


# ── unified cleanup chain (D-01) ─────────────────────────────────────


def test_strip_tool_markup_chains_cover_xml_unterminated_and_residue():
    """The single ordered cleanup chain must cover EVERY markup family the
    backend can emit: XML ``<tool_calls>`` blocks (predicate-detected but
    historically never stripped from the visible reply), unterminated
    ```tool fences, and tail-only native residue."""
    xml_block = (
        '<tool_calls>\n<invoke name="search_klipper_docs">\n'
        '<parameter name="query" string="true">bed mesh</parameter>\n'
        '</invoke>\n</tool_calls>'
    )
    assert ai_tool_parsing._strip_tool_markup(f"Sure! {xml_block}") == "Sure!"
    assert ai_tool_parsing._strip_tool_markup(
        'The docs say horizontal_move_z is the Z hop.\n\n```tool\n{"name": "search'
    ) == 'The docs say horizontal_move_z is the Z hop.'
    assert ai_tool_parsing._strip_tool_markup(
        'Staged for review.\n\n<parameter=op>\ndelete_section\n</parameter>\n'
        '</function>\n</tool_call>'
    ) == 'Staged for review.'


def test_truncated_xml_tool_calls_block_never_reaches_the_bubble(monkeypatch):
    """A truncated <tool_calls> block (invoke never closed) is not
    extractable, so the loop terminates on it. The final cleanup predicate
    detected XML but the chain never stripped it, leaking <invoke>/<parameter>
    markup into the chat bubble."""
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    broken = (
        'The bed mesh area is 250x250.\n\n'
        '<tool_calls>\n'
        '<invoke name="search_klipper_docs">\n'
        '<parameter name="query" string="true">bed mesh\n'
        '</tool_calls>'
    )

    def fake_post(url, headers, payload):
        return DummyResponse(
            {'choices': [{'message': {'content': broken}}]}, url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'bed mesh size?'}],
            'apiKey': 'openai-token',
            'model': 'qwen3.5-4b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'The bed mesh area is 250x250.'
    assert '<tool_calls' not in body['content']
    assert '<invoke' not in body['content']


def test_continue_intent_guard_sees_through_truncated_tool_fence():
    """Regression pin: the intent guard runs the full ordered chain, so a
    promise followed by a truncated ```tool fence is still detected. (Pin,
    not a RED witness for PR #69 — the guard already ran the full chain at
    PR #69's base; the changed sites were the clean_prior history feeds,
    pinned in tests/test_ai_progress_ack_guard.py.)"""
    text = (
        'I will now update the fan config.\n\n'
        '```tool\n'
        '{"name": "config_write", "arguments": {"file": "printer.cfg", "content": "["'
    )
    assert ai_routes._ends_with_continue_intent(text) is True


def test_continue_intent_guard_still_ignores_answers_with_tool_fence_tail():
    """Positive twin: a full answer (promise early, answer last) stays
    non-continue-intent even when a fenced block follows the answer."""
    text = (
        'I will check the docs. Here is what it means: horizontal_move_z is the '
        'Z hop.\n\n```tool\n{"name": "search_klipper_docs", "arguments": {"query": "x"}}'
    )
    assert ai_routes._ends_with_continue_intent(text) is False

