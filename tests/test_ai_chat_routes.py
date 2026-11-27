"""Tests for the AI chat routes (api.ai_routes).

The suite was rewritten after the LM Studio-specific MCP integration was
refactored into a native MCP server: it now covers the current provider
payload building, response extraction, and the native tool-calling loop.
The doc/config injection fallbacks and their env gates (KWC_AUTO_SEARCH,
KWC_CONFIG_FALLBACK) were deleted in the Phase-5 gate sweep (2026-09).
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest
import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.ai_routes as ai_routes  # noqa: E402
from main import app  # noqa: E402
from api.printer_memory_routes import PrinterMemory  # noqa: E402


client = TestClient(app)


class DummyResponse:
    def __init__(self, payload, *, status_code=200, method='POST', url='http://example.test', text=''):
        self._payload = payload
        self.status_code = status_code
        self.request = httpx.Request(method, url)
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError('request failed', request=self.request, response=self)

    def json(self):
        return self._payload


class FakeAsyncClient:
    def __init__(self, *, post_handler=None, get_handler=None):
        self._post_handler = post_handler
        self._get_handler = get_handler

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        if self._post_handler is None:
            raise AssertionError('Unexpected POST request')
        return self._post_handler(url, headers or {}, json)

    async def get(self, url, headers=None):
        if self._get_handler is None:
            raise AssertionError('Unexpected GET request')
        return self._get_handler(url, headers or {})


# ── SYSTEM_PROMPT guardrails ────────────────────────────────────────────


def test_system_prompt_includes_config_and_macro_guardrails():
    assert 'Prefer minimal targeted edits. Preserve unrelated settings, comments, and file structure' in ai_routes.SYSTEM_PROMPT
    assert 'If a macro changes motion or extrusion state, preserve or restore it' in ai_routes.SYSTEM_PROMPT
    assert 'If no safe grounded answer is possible, say what must be verified next instead of guessing.' in ai_routes.SYSTEM_PROMPT


def test_system_prompt_no_prose_edit_protocol():
    # Phase-4 ratchet (2026-09-22): the prose fenced-cfg / mini-diff edit
    # protocol is retired. Edits go through config_edit/config_write + the
    # approval card; the system prompt must not advertise the old protocol.
    assert 'mini-diff' not in ai_routes.SYSTEM_PROMPT
    assert '# file:' not in ai_routes.SYSTEM_PROMPT
    assert 'BED_MESH_CALIBRATE ADAPTIVE=1' not in ai_routes.SYSTEM_PROMPT


def test_system_prompt_mentions_tools_are_not_gcode_commands():
    assert 'G28' in ai_routes.SYSTEM_PROMPT
    assert 'never invoke them as tool calls' in ai_routes.SYSTEM_PROMPT


# ── _prepare_messages ───────────────────────────────────────────────────


def _blank_memory(monkeypatch):
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())


# ── _is_edit_request (drives the edit-prose nudge gate) ────────────────


def test_is_edit_request_positive():
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Modify my level_bed macro to call BED_MESH_CALIBRATE in adaptive'},
    ])
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'In printer.cfg change the [printer] max_accel to 12000'},
    ])
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Add a [bed_mesh] section to my config'},
    ])
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Delete the RESET_ACCEL macro'},
    ])


def test_is_edit_request_negative():
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'What does horizontal_move_z do?'},
    ])
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'What is the default value of pressure_advance?'},
    ])
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Help me set up my new printer from scratch'},
    ])


def test_is_edit_request_advice_questions_are_not_edits():
    # Review fix 2026-09-26: the widened verb set (increase/lower/...)
    # made advice questions classify as edit requests, arming the
    # edit-prose nudge + ack guard on pure Q&A. Interrogative shape
    # wins over verb+target.
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Should I increase max_accel to 5000?'},
    ])
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Is it safe to lower the nozzle temperature?'},
    ])
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Can you explain how the probe section works?'},
    ])
    # Polite requests addressed to the assistant ARE edit commands (the
    # exact phrasing shape of the product's multi-change repro flow).
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Can you change my max_accel to 3000'},
    ])
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Could you add a [bed_mesh] section please'},
    ])
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Would you lower the probe speed'},
    ])
    # Imperative commands with the same verbs must STILL be edits.
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Increase max_accel to 5000'},
    ])
    assert ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Lower the probe speed in [probe]'},
    ])


def test_is_edit_request_uses_latest_user_message():
    # The decision is based on the latest user message, not older context.
    assert not ai_routes._is_edit_request([
        {'role': 'user', 'content': 'Change my max_accel'},
        {'role': 'assistant', 'content': 'Done.'},
        {'role': 'user', 'content': 'What is pressure advance?'},
    ])


def test_minimal_prompt_enabled_toggle(monkeypatch):
    monkeypatch.delenv('KWC_MINIMAL_PROMPT', raising=False)
    assert not ai_routes._minimal_prompt_enabled()
    monkeypatch.setenv('KWC_MINIMAL_PROMPT', '1')
    assert ai_routes._minimal_prompt_enabled()


def test_no_system_prompt_enabled_toggle(monkeypatch):
    monkeypatch.delenv('KWC_NO_SYSTEM', raising=False)
    assert not ai_routes._no_system_prompt_enabled()
    monkeypatch.setenv('KWC_NO_SYSTEM', '1')
    assert ai_routes._no_system_prompt_enabled()


def test_prepare_messages_no_system_sends_conversation_only(monkeypatch):
    # Experiment gate: no system content at all — just the conversation.
    monkeypatch.setenv('KWC_NO_SYSTEM', '1')
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    msgs = ai_routes._prepare_messages([{'role': 'user', 'content': 'hello'}])

    assert all(m['role'] != 'system' for m in msgs)
    assert len(msgs) == 1
    assert msgs[0]['content'] == 'hello'


def test_prepare_messages_minimal_prompt_sends_tools_only(monkeypatch):
    # Experiment gate: system message = tool list only, no SYSTEM_PROMPT,
    # no printer memory, no auto-fill, no task anchor.
    monkeypatch.setenv('KWC_MINIMAL_PROMPT', '1')
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    msgs = ai_routes._prepare_messages([{'role': 'user', 'content': 'hello'}])

    system_msgs = [m for m in msgs if m['role'] == 'system']
    assert len(system_msgs) == 1
    system = system_msgs[0]['content']
    assert ai_routes.SYSTEM_PROMPT not in system
    assert 'Available Tools' in system
    assert 'read_user_config' in system
    assert 'Printer Memory' not in system
    assert 'Auto-Fill' not in system
    assert 'current task' not in system


def test_prepare_messages_starts_with_system_and_ends_with_task_anchor(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_routes._prepare_messages([
        {'role': 'user', 'content': 'Explain pressure advance.'},
    ])
    assert prepared[0]['role'] == 'system'
    assert ai_routes.SYSTEM_PROMPT in prepared[0]['content']
    assert '# Available Tools' in prepared[0]['content']
    assert prepared[-1]['role'] == 'system'
    assert 'latest (last) message' in prepared[-1]['content']
    # S3b/C: the conversation (and the blank-memory auto-fill seam) sit
    # between the head and the anchor; the anchor is still the last word.
    last_user = max(i for i, m in enumerate(prepared) if m['role'] == 'user')
    assert prepared[last_user] == {'role': 'user', 'content': 'Explain pressure advance.'}


def test_prepare_messages_includes_blank_memory_auto_fill(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_routes._prepare_messages([{'role': 'user', 'content': 'hi'}])
    # S3b/C: the block rides the trailing seam, not the system head.
    assert 'Printer Memory Auto-Fill' not in prepared[0]['content']
    seam = [m for m in prepared if 'Printer Memory Auto-Fill' in str(m['content'])]
    assert len(seam) == 1
    assert 'printer-memory' in seam[0]['content']


def test_prepare_messages_drops_empty_messages(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_routes._prepare_messages([
        {'role': 'user', 'content': '  '},
        {'role': 'user', 'content': 'Real question'},
    ])
    user_messages = [m for m in prepared if m['role'] == 'user']
    assert user_messages == [{'role': 'user', 'content': 'Real question'}]


def test_prepare_messages_keeps_custom_system_message(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_routes._prepare_messages([
        {'role': 'system', 'content': 'Custom instruction.'},
        {'role': 'user', 'content': 'hi'},
    ])
    assert 'Custom instruction.' in prepared[0]['content']


# ── context_references ──────────────────────────────────────────────────


def _lines_reference(**over):
    ref = {
        'id': 'lines:printer.cfg:120-122',
        'kind': 'lines',
        'file': 'printer.cfg',
        'startLine': 120,
        'endLine': 122,
        'text': 'max_accel: 3000\nsquare_corner_velocity: 5\nmax_velocity: 200',
    }
    ref.update(over)
    return ref


def test_render_context_references_returns_none_when_empty():
    assert ai_routes.render_context_references(None) is None
    assert ai_routes.render_context_references([]) is None
    # Junk-only payloads must not produce an empty scaffold either.
    assert ai_routes.render_context_references(['nope', 7]) is None


def test_render_context_references_names_file_and_numbers_the_excerpt():
    block = ai_routes.render_context_references([_lines_reference()])
    assert 'printer.cfg:120-122' in block
    assert '120| max_accel: 3000' in block
    assert '122| max_velocity: 200' in block


def test_render_context_references_labels_each_kind():
    block = ai_routes.render_context_references([
        {'kind': 'section', 'file': 'macros.cfg', 'section': 'gcode_macro CLEAN_NOZZLE'},
        {'kind': 'param', 'file': 'printer.cfg', 'section': 'stepper_x', 'param': 'enable_pin'},
        {'kind': 'file', 'file': 'sub/printer.cfg'},
        {'kind': 'finding', 'file': 'printer.cfg', 'severity': 'error', 'line': 42},
    ])
    assert '[1] macros.cfg:[gcode_macro CLEAN_NOZZLE]' in block
    assert '[2] printer.cfg:[stepper_x] enable_pin' in block
    # Paths are shown by basename — the model never needs the folder prefix.
    assert '[3] printer.cfg' in block
    assert '[4] error · line 42' in block


def test_render_context_references_renders_findings():
    block = ai_routes.render_context_references([
        _lines_reference(findings=[
            {'severity': 'error', 'line_number': 121, 'message': 'enable_pin is not inverted'},
        ]),
    ])
    assert 'findings in [1]:' in block
    assert 'error · line 121: enable_pin is not inverted' in block


def test_render_context_references_caps_findings():
    findings = [
        {'severity': 'info', 'line_number': i + 1, 'message': f'finding {i + 1}'}
        for i in range(60)
    ]
    block = ai_routes.render_context_references([_lines_reference(findings=findings)])
    assert block.count('  - ') == ai_routes.CONTEXT_REFERENCE_FINDING_CAP
    assert 'finding 20' in block
    assert 'finding 21' not in block


def test_prepare_messages_omits_the_reference_block_when_nothing_is_attached(monkeypatch):
    _blank_memory(monkeypatch)
    conversation = [{'role': 'user', 'content': 'hi'}]
    without = ai_routes._prepare_messages(conversation)
    empty = ai_routes._prepare_messages(conversation, context_references=[])
    # Byte-identical: an ordinary turn cannot be perturbed by the feature.
    assert empty == without
    # ...and nothing resembling the block is present at all. Without this the
    # assertion above is vacuous — both arms go through the same code path.
    assert all(
        'CONTEXT THE USER ATTACHED' not in str(msg.get('content'))
        for msg in empty
    )


def test_prepare_messages_appends_the_reference_block_last(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_routes._prepare_messages(
        [{'role': 'user', 'content': 'What is wrong with these lines?'}],
        context_references=[_lines_reference()],
    )
    assert prepared[-1]['role'] == 'system'
    assert 'printer.cfg:120-122' in prepared[-1]['content']
    # ...and it sits AFTER the task anchor, so the anchor still points at the
    # last user message rather than at the attached context.
    assert 'latest (last) message' in prepared[-2]['content']


def test_prepare_messages_reference_block_is_gated_with_the_task_anchor(monkeypatch):
    _blank_memory(monkeypatch)
    monkeypatch.setenv('KWC_MINIMAL_PROMPT', '1')
    prepared = ai_routes._prepare_messages(
        [{'role': 'user', 'content': 'hi'}],
        context_references=[_lines_reference()],
    )
    assert all('printer.cfg:120-122' not in str(m['content']) for m in prepared)


def _capture_chat_payload(monkeypatch, request_body):
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    captured = {}

    def fake_post(url, headers, payload):
        captured['payload'] = payload
        return DummyResponse({'choices': [{'message': {'content': 'ok'}}]}, url=url)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))
    response = client.post('/ai/chat', json={
        'messages': [{'role': 'user', 'content': 'Explain these lines.'}],
        'apiKey': '',
        'model': 'gemma-4-12b',
        'apiUrl': 'http://192.168.1.133:8080/v1/chat/completions',
        'apiProvider': 'openai-compatible',
        **request_body,
    })
    assert response.status_code == 200
    return captured['payload']


def test_chat_route_carries_references_into_the_prompt(monkeypatch):
    payload = _capture_chat_payload(monkeypatch, {
        'mergeSystemMessages': False,
        'context_references': [
            _lines_reference(findings=[
                {'severity': 'error', 'line_number': 121, 'message': 'enable_pin is not inverted'},
            ]),
        ],
    })
    messages = payload['messages']
    assert messages[-1]['role'] == 'system'
    assert 'printer.cfg:120-122' in messages[-1]['content']
    assert 'enable_pin is not inverted' in messages[-1]['content']
    # Order is [.., user, (auto-fill seam), task anchor, references] — the
    # anchor still points at the last user message, and the attached
    # context follows it.
    assert 'latest (last) message' in messages[-2]['content']
    last_user = max(i for i, m in enumerate(messages) if m['role'] == 'user')
    assert messages[last_user]['role'] == 'user'


def test_chat_route_is_unchanged_when_no_references_are_attached(monkeypatch):
    payload = _capture_chat_payload(monkeypatch, {'mergeSystemMessages': False})
    system_text = '\n'.join(
        str(m.get('content', '')) for m in payload['messages'] if m.get('role') == 'system'
    )
    assert 'CONTEXT THE USER ATTACHED' not in system_text
    assert 'printer.cfg:120-122' not in system_text


# ── _build_provider_payload ─────────────────────────────────────────────


def test_build_provider_payload_openai_compatible():
    payload = ai_routes._build_provider_payload(
        'chatgpt',
        [{'role': 'user', 'content': 'hi'}],
        'gpt-4o',
    )
    assert payload == {
        'model': 'gpt-4o',
        'messages': [{'role': 'user', 'content': 'hi'}],
        'temperature': 0.1,
        'max_tokens': 4096,
    }


def test_build_provider_payload_openai_merges_system_messages_by_default():
    # Strict chat templates (e.g. ones that enforce "system message must be
    # at the beginning") reject multiple system messages. A single leading
    # system message is the canonical OpenAI-compatible shape, so the
    # builder merges by DEFAULT (no flag needed) — this is what fixes
    # qwen3.8-flash-next on strict llama.cpp templates in the real UI.
    payload = ai_routes._build_provider_payload(
        'chatgpt',
        [
            {'role': 'system', 'content': 'System one.'},
            {'role': 'user', 'content': 'hi'},
            {'role': 'system', 'content': 'System two.'},
        ],
        'gpt-4o',
    )
    assert payload['model'] == 'gpt-4o'
    assert payload['messages'] == [
        {'role': 'system', 'content': 'System one.\n\nSystem two.'},
        {'role': 'user', 'content': 'hi'},
    ]
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_openai_can_keep_trailing_anchor_when_opted_out():
    # Explicit merge_system=False preserves the trailing task anchor as its
    # own system message — positionally meaningful for models whose chat
    # templates accept multiple system messages. Kept for A/B testing only.
    payload = ai_routes._build_provider_payload(
        'chatgpt',
        [
            {'role': 'system', 'content': 'System one.'},
            {'role': 'user', 'content': 'hi'},
            {'role': 'system', 'content': 'System two.'},
        ],
        'gpt-4o',
        merge_system=False,
    )
    assert payload['messages'] == [
        {'role': 'system', 'content': 'System one.'},
        {'role': 'user', 'content': 'hi'},
        {'role': 'system', 'content': 'System two.'},
    ]


def test_build_provider_payload_anthropic_merges_system_messages():
    payload = ai_routes._build_provider_payload(
        'anthropic',
        [
            {'role': 'system', 'content': 'System one.'},
            {'role': 'user', 'content': 'hi'},
            {'role': 'system', 'content': 'System two.'},
        ],
        'claude-sonnet',
    )
    assert payload['model'] == 'claude-sonnet'
    assert payload['system'] == 'System one.\n\nSystem two.'
    assert payload['messages'] == [{'role': 'user', 'content': 'hi'}]
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_openai_with_tools():
    tools = [{'type': 'function', 'function': {'name': 'lookup', 'description': 'd', 'parameters': {}}}]
    payload = ai_routes._build_provider_payload(
        'chatgpt',
        [{'role': 'user', 'content': 'hi'}],
        'gpt-4o',
        tools=tools,
    )
    assert payload['tools'] == tools


def test_build_provider_payload_openai_honors_temperature():
    payload = ai_routes._build_provider_payload(
        'chatgpt',
        [{'role': 'user', 'content': 'hi'}],
        'gpt-4o',
        temperature=0.7,
    )
    assert payload['temperature'] == 0.7
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_anthropic_includes_temperature_when_set():
    payload = ai_routes._build_provider_payload(
        'anthropic',
        [{'role': 'user', 'content': 'hi'}],
        'claude-sonnet',
        temperature=0.5,
    )
    assert payload['temperature'] == 0.5
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_anthropic_omits_temperature_by_default():
    # Preserve historical behavior: Anthropic's own default applies when the
    # client does not send a temperature.
    payload = ai_routes._build_provider_payload(
        'anthropic',
        [{'role': 'user', 'content': 'hi'}],
        'claude-sonnet',
    )
    assert 'temperature' not in payload
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_anthropic_flattens_tools():
    tools = [{'type': 'function', 'function': {'name': 'lookup', 'description': 'd', 'parameters': {}}}]
    payload = ai_routes._build_provider_payload(
        'anthropic',
        [{'role': 'user', 'content': 'hi'}],
        'claude-sonnet',
        tools=tools,
    )
    assert payload['tools'] == [{
        'name': 'lookup',
        'description': 'd',
        'input_schema': {},
    }]


# ── _query_provider ─────────────────────────────────────────────────────


def test_query_provider_extracts_openai_content():
    def fake_post(url, headers, payload):
        return DummyResponse(
            {'choices': [{'message': {'content': 'horizontal_move_z is the Z hop.'}}]},
            url=url,
        )

    content, data = asyncio.run(ai_routes._query_provider(
        FakeAsyncClient(post_handler=fake_post),
        'http://localhost:1234/v1/chat/completions',
        {},
        {},
        'chatgpt',
    ))
    assert content == 'horizontal_move_z is the Z hop.'
    assert data['choices'][0]['message']['content'] == 'horizontal_move_z is the Z hop.'


def test_query_provider_extracts_anthropic_content():
    def fake_post(url, headers, payload):
        return DummyResponse(
            {'content': [{'type': 'text', 'text': 'Anthropic answer.'}]},
            url=url,
        )

    content, _ = asyncio.run(ai_routes._query_provider(
        FakeAsyncClient(post_handler=fake_post),
        'https://api.anthropic.com/v1/messages',
        {},
        {},
        'anthropic',
    ))
    assert content == 'Anthropic answer.'


def test_query_provider_empty_content_returns_empty():
    # A literal empty completion (llama.cpp transient hiccup) must come back
    # as an empty string, not an exception — the chat handler's backstop
    # re-prompts without tools and recovers.
    def fake_post(url, headers, payload):
        return DummyResponse(
            {'choices': [{'message': {'content': ''}}], 'error': None},
            url=url,
        )

    content, data = asyncio.run(ai_routes._query_provider(
        FakeAsyncClient(post_handler=fake_post),
        'http://localhost:1234/v1/chat/completions',
        {},
        {},
        'chatgpt',
    ))
    assert content == ''
    assert data['choices'][0]['message']['content'] == ''


def test_query_provider_api_error_raises_value_error():
    def fake_post(url, headers, payload):
        return DummyResponse(
            {'error': {'message': 'Model not found'}},
            url=url,
        )

    with pytest.raises(ValueError, match='Model not found'):
        asyncio.run(ai_routes._query_provider(
            FakeAsyncClient(post_handler=fake_post),
            'http://localhost:1234/v1/chat/completions',
            {},
            {},
            'chatgpt',
        ))


def test_query_provider_stop_event_raises_chat_stopped():
    stop_event = asyncio.Event()
    stop_event.set()

    def fake_post(url, headers, payload):
        raise AssertionError('request should not be sent after stop')

    with pytest.raises(ai_routes.ChatStoppedError):
        asyncio.run(ai_routes._query_provider(
            FakeAsyncClient(post_handler=fake_post),
            'http://localhost:1234/v1/chat/completions',
            {},
            {},
            'chatgpt',
            stop_event=stop_event,
        ))


# ── _build_api_base_url / extraction helpers ────────────────────────────


def test_build_api_base_url():
    assert ai_routes._build_api_base_url('http://localhost:1234/v1/chat/completions') == 'http://localhost:1234'
    assert ai_routes._build_api_base_url('https://api.openai.com/v1/chat/completions') == 'https://api.openai.com'
    assert ai_routes._build_api_base_url('') == ''


def test_is_local_provider():
    # Local OpenAI-compatible servers use plain http.
    assert ai_routes._is_local_provider('openai-compatible', 'http://192.168.1.133:8080/v1/chat/completions') is True
    assert ai_routes._is_local_provider('openai-compatible', 'http://localhost:11434/v1/chat/completions') is True
    # Cloud OpenAI-compatible APIs (DeepSeek, OpenRouter, ...) are https and
    # get the cloud treatment: required API key + native function calling.
    assert ai_routes._is_local_provider('openai-compatible', 'https://api.deepseek.com/v1/chat/completions') is False
    assert ai_routes._is_local_provider('openai-compatible', 'HTTPS://api.deepseek.com/v1/chat/completions') is False
    # Other providers are never local.
    assert ai_routes._is_local_provider('chatgpt', 'http://localhost:1234/v1/chat/completions') is False
    assert ai_routes._is_local_provider('chatgpt') is False
    # Blank URL defaults to local treatment (backward compatible).
    assert ai_routes._is_local_provider('openai-compatible') is True


def test_models_url_from_chat_url():
    # OpenAI / OpenAI-compatible chat URLs -> /models at the same base.
    assert ai_routes._models_url_from_chat_url(
        'https://api.openai.com/v1/chat/completions'
    ) == 'https://api.openai.com/v1/models'
    assert ai_routes._models_url_from_chat_url(
        'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'
    ) == 'https://generativelanguage.googleapis.com/v1beta/openai/models'
    assert ai_routes._models_url_from_chat_url(
        'https://models.github.ai/inference/chat/completions'
    ) == 'https://models.github.ai/inference/models'
    # Anthropic's chat URL ends in /v1/messages.
    assert ai_routes._models_url_from_chat_url(
        'https://api.anthropic.com/v1/messages'
    ) == 'https://api.anthropic.com/v1/models'
    # Local servers keep their base.
    assert ai_routes._models_url_from_chat_url(
        'http://localhost:11434/v1/chat/completions'
    ) == 'http://localhost:11434/v1/models'
    # Blank / malformed URLs yield no models URL.
    assert ai_routes._models_url_from_chat_url('') == ''
    assert ai_routes._models_url_from_chat_url('not a url') == ''


# ── /ai/models proxy ────────────────────────────────────────────────────


def test_list_models_route_proxies_openai(monkeypatch):
    def fake_get(url, headers):
        assert url == 'https://api.openai.com/v1/models'
        assert headers.get('Authorization') == 'Bearer openai-token'
        return DummyResponse(
            {'data': [{'id': 'gpt-4o'}, {'id': 'gpt-4o-mini'}, {'id': 'o3'}]},
            method='GET',
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/models',
        json={
            'apiKey': 'openai-token',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    assert response.json() == {'models': ['gpt-4o', 'gpt-4o-mini', 'o3']}


def test_list_models_route_anthropic_uses_x_api_key(monkeypatch):
    def fake_get(url, headers):
        assert url == 'https://api.anthropic.com/v1/models'
        assert headers.get('x-api-key') == 'anthropic-token'
        assert headers.get('anthropic-version') == '2023-06-01'
        return DummyResponse(
            {'data': [{'id': 'claude-sonnet-4'}, {'id': 'claude-haiku'}]},
            method='GET',
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/models',
        json={
            'apiKey': 'anthropic-token',
            'apiUrl': 'https://api.anthropic.com/v1/messages',
            'apiProvider': 'anthropic',
        },
    )

    assert response.status_code == 200
    assert response.json() == {'models': ['claude-sonnet-4', 'claude-haiku']}


def test_list_models_route_local_optional_auth(monkeypatch):
    # Local servers don't require a key — no Authorization header is sent.
    def fake_get(url, headers):
        assert url == 'http://192.168.1.133:8080/v1/models'
        assert 'Authorization' not in headers
        return DummyResponse(
            {'data': [{'id': 'qwen2.5-coder-7b'}]},
            method='GET',
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/models',
        json={
            'apiKey': '',
            'apiUrl': 'http://192.168.1.133:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
        },
    )

    assert response.status_code == 200
    assert response.json() == {'models': ['qwen2.5-coder-7b']}


def test_list_models_route_graceful_error(monkeypatch):
    def fake_get(url, headers):
        return DummyResponse(
            {'error': 'nope'},
            status_code=401,
            method='GET',
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/models',
        json={
            'apiKey': 'bad-token',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    # A failed provider call must degrade gracefully — the settings UI shows
    # the error instead of the model dropdown.
    assert response.status_code == 200
    body = response.json()
    assert body['models'] == []
    assert 'Failed to list models' in body['error']


# ── /ai/context-window probe (W7) ──────────────────────────────────────
#
# The advisory must hinge on the ROUTER's real budget (n_ctx), never the
# model card's advertised window. These pin the resolution order on the
# exact /v1/models shapes llama.cpp (single + multi-model router) and the
# cloud providers emit.


def _context_window(entry: dict, model: str = 'test-model'):
    return ai_routes._resolve_context_window(entry, model)


def test_context_window_prefers_props_n_ctx():
    # Newer llama.cpp exposes props.n_ctx on the /v1/models entry.
    window, source = _context_window(
        {'id': 'test-model', 'props': {'n_ctx': 32768}, 'loaded_context_window': 8192},
        'test-model',
    )
    assert (window, source) == (32768, 'props.n_ctx')


def test_context_window_falls_back_to_loaded_context_window():
    window, source = _context_window(
        {'id': 'test-model', 'loaded_context_window': 8192}, 'test-model',
    )
    assert (window, source) == (8192, 'loaded_context_window')


def test_context_window_reads_router_preset_args_when_unloaded():
    # llama.cpp multi-model router: the model is unloaded, but the preset
    # args carry the server-side budget (--ctx-size). Still the truth.
    window, source = _context_window(
        {
            'id': 'test-model',
            'status': {'value': 'unloaded', 'args': ['--model', '/x.gguf', '--ctx-size', '256000']},
        },
        'test-model',
    )
    assert (window, source) == (256000, 'preset_args')


def test_context_window_matches_ctx_size_equals_form():
    window, _ = _context_window(
        {'id': 'test-model', 'status': {'args': ['--ctx-size=65536']}}, 'test-model',
    )
    assert window == 65536


def test_context_window_cloud_max_input_tokens():
    # OpenAI/Anthropic entries advertise max_input_tokens — for cloud that
    # IS the budget (no local n_ctx to disagree with it).
    window, source = _context_window(
        {'id': 'test-model', 'max_input_tokens': 200000}, 'test-model',
    )
    assert (window, source) == (200000, 'max_input_tokens')


def test_context_window_rejects_nonsense_values():
    assert _context_window({'id': 'test-model', 'props': {'n_ctx': 0}}, 'test-model') == (None, None)
    assert _context_window({'id': 'test-model', 'loaded_context_window': -5}, 'test-model') == (None, None)
    assert _context_window({'id': 'test-model'}, 'test-model') == (None, None)


def test_context_window_matches_router_aliases():
    # The router serves 'default' as an alias of the long model id.
    window, _ = _context_window(
        {'id': 'google/gemma-4-12B', 'aliases': ['default'], 'props': {'n_ctx': 256000}},
        'default',
    )
    assert window == 256000


def test_context_window_route_resolves_loaded_model(monkeypatch):
    def fake_get(url, headers):
        assert url == 'http://192.168.1.34:8080/v1/models'
        return DummyResponse(
            {'data': [
                {'id': 'other', 'props': {'n_ctx': 4096}},
                {'id': 'google/gemma-4-12B', 'props': {'n_ctx': 256000}},
            ]},
            method='GET',
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/context-window',
        json={
            'apiKey': '',
            'apiUrl': 'http://192.168.1.34:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
            'model': 'google/gemma-4-12B',
        },
    )
    assert response.status_code == 200
    assert response.json()['contextWindow'] == 256000


def test_context_window_route_unknown_model_is_null(monkeypatch):
    def fake_get(url, headers):
        return DummyResponse({'data': [{'id': 'other'}]}, method='GET', url=url)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/context-window',
        json={
            'apiKey': '',
            'apiUrl': 'http://192.168.1.34:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
            'model': 'missing-model',
        },
    )
    assert response.status_code == 200
    assert response.json()['contextWindow'] is None


def test_context_window_route_graceful_error(monkeypatch):
    def fake_get(url, headers):
        return DummyResponse({'error': 'nope'}, status_code=502, method='GET', url=url)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(get_handler=fake_get))

    response = client.post(
        '/ai/context-window',
        json={
            'apiKey': '',
            'apiUrl': 'http://192.168.1.34:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
            'model': 'any',
        },
    )
    assert response.status_code == 200
    assert response.json()['contextWindow'] is None


def test_resolve_native_tools_auto_is_native_first():
    # "auto" is NATIVE-FIRST for every provider (2026-09-17 decision):
    # local llama.cpp included — the machine channel is what stops models
    # from narrating protocol text back at the user. Only toolProtocol=
    # "text" downgrades to the ```tool fallback.
    for url in ('http://192.168.1.133:8080/v1/chat/completions',
                'https://api.deepseek.com/v1/chat/completions'):
        tools = ai_routes._resolve_native_tools(
            'openai-compatible', url, 'auto',
        )
        assert tools is not None, url
        assert {t['function']['name'] for t in tools} >= {'search_klipper_docs'}


def test_resolve_native_tools_force_native_for_local():
    # "native" unlocks local llama.cpp servers (gpt-oss needs native tools).
    tools = ai_routes._resolve_native_tools(
        'openai-compatible', 'http://192.168.1.133:8080/v1/chat/completions', 'native',
    )
    assert tools is not None
    assert {t['function']['name'] for t in tools} >= {'search_klipper_docs'}


def test_resolve_native_tools_force_text_for_cloud():
    # "text" forces the text protocol even for cloud endpoints.
    assert ai_routes._resolve_native_tools(
        'openai-compatible', 'https://api.deepseek.com/v1/chat/completions', 'text',
    ) is None


def test_tool_context_format_law_matches_protocol():
    # The ```tool format law is fuel for "I see you've shared the tool-call
    # instructions" ack bubbles — it must only appear when the text
    # protocol is actually in force. Native context states the machine
    # channel instead; the tool list itself is identical either way.
    native = ai_routes._build_mcp_tool_context(native_mode=True)
    text = ai_routes._build_mcp_tool_context(native_mode=False)
    assert '```tool' not in native
    assert 'never write tool calls as text' in native
    assert '```tool' in text  # fallback law intact for tool_protocol=text
    for name in ai_routes._MCP_TOOL_SNIPPETS:
        # Protocol parity holds per GATE STATE: a registry-gated tool is
        # absent from BOTH surfaces until its skill loads (never advertised
        # on one arm only — that would be the drift this loop exists to catch).
        gated = name in ai_routes.MACRO_GATED_TOOLS
        if gated:
            assert f"- {name}:" not in native and f"- {name}:" not in text
            armed_native = ai_routes._build_mcp_tool_context(
                native_mode=True, macro_skill_active=True)
            armed_text = ai_routes._build_mcp_tool_context(
                native_mode=False, macro_skill_active=True)
            assert f"- {name}:" in armed_native and f"- {name}:" in armed_text
        else:
            assert f"- {name}:" in native and f"- {name}:" in text


def test_extract_provider_content():
    assert ai_routes._extract_provider_content('chatgpt', {'choices': [{'message': {'content': 'x'}}]}) == 'x'
    assert ai_routes._extract_provider_content('anthropic', {'content': [{'text': 'y'}]}) == 'y'
    assert ai_routes._extract_provider_content('chatgpt', {}) == ''


def test_extract_api_error_message():
    assert ai_routes._extract_api_error_message({'error': {'message': 'boom'}}) == 'boom'
    assert ai_routes._extract_api_error_message({'error': 'simple'}) == 'simple'
    assert ai_routes._extract_api_error_message({'choices': []}) is None


# ── chat proxy endpoints ────────────────────────────────────────────────


def test_chat_proxy_requires_api_key_for_remote_provider():
    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Explain pressure advance.'}],
            'apiKey': '',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        'error': 'AI settings not configured. Please configure your API key in settings.'
    }


def test_chat_proxy_cloud_openai_compatible_requires_api_key():
    # Cloud OpenAI-compatible endpoints (https) must carry an API key, just
    # like the other cloud providers.
    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Explain pressure advance.'}],
            'apiKey': '',
            'model': 'deepseek-chat',
            'apiUrl': 'https://api.deepseek.com/v1/chat/completions',
            'apiProvider': 'openai-compatible',
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        'error': 'AI settings not configured. Please configure your API key in settings.'
    }


def test_chat_proxy_local_openai_compatible_allows_missing_key(monkeypatch):
    # Write tools are product behavior (Phase-6), and a request without
    # contextFiles mirror-seeds an edit session (TRIDENT-16), which makes
    # `editAttempts` 0 instead of None and couples the assertion to the
    # host's user-config dir. This test covers the plain Q&A / backstop
    # path, so pin the read-only arm explicitly via editTools=False.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    captured = {}

    def fake_post(url, headers, payload):
        captured['url'] = url
        captured['headers'] = headers
        return DummyResponse(
            {'choices': [{'message': {'content': 'LM Studio answer.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Hi'}],
            'apiKey': '',
            'model': 'gemma-4-12b',
            'apiUrl': 'http://192.168.1.133:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
            'editTools': False,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        'content': 'LM Studio answer.',
        'mcpToolTurns': 0,
        'mcpToolNames': [],
        'toolCalls': [],
        'repromptCount': 0,
        'narrationTurns': [],
        'pendingEdits': None,
        'changeSet': None,
        'editAttempts': None,
        'steers': [],
        'usage': {
            'completionTokens': 0,
            'reasoningTokens': 0,
            'ackReprompts': 0,
            'lastPromptTokens': None,
            'lastCachedTokens': None,
            'events': [],
            'truncated': False,
        },
    }
    # The local URL is POSTed verbatim and no Authorization header is added
    # when no key was provided.
    assert captured['url'] == 'http://192.168.1.133:8080/v1/chat/completions'
    assert 'Authorization' not in captured['headers']


def test_chat_proxy_local_native_tool_protocol_sends_tools(monkeypatch):
    # toolProtocol="native" forces the OpenAI tools array even for a local
    # plain-http provider (gpt-oss on llama.cpp needs this).
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    captured = {}

    def fake_post(url, headers, payload):
        captured['payload'] = payload
        return DummyResponse(
            {'choices': [{'message': {'content': 'LM Studio answer.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Hi'}],
            'apiKey': '',
            'model': 'gpt-oss-20b',
            'apiUrl': 'http://192.168.1.133:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
            'toolProtocol': 'native',
        },
    )

    assert response.status_code == 200
    tools = captured['payload'].get('tools')
    assert tools is not None
    assert {t['function']['name'] for t in tools} >= {'search_klipper_docs'}


def test_chat_proxy_local_default_tool_protocol_sends_tools(monkeypatch):
    # Default ("auto") is NATIVE-FIRST for local providers too (2026-09-17):
    # the outgoing payload carries the tools array, and the system prompt
    # drops the ```tool format law (ack-bubble fuel) in favor of the
    # machine-channel statement.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    captured = {}

    def fake_post(url, headers, payload):
        captured['payload'] = payload
        return DummyResponse(
            {'choices': [{'message': {'content': 'LM Studio answer.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Hi'}],
            'apiKey': '',
            'model': 'gemma-4-12b',
            'apiUrl': 'http://192.168.1.133:8080/v1/chat/completions',
            'apiProvider': 'openai-compatible',
        },
    )

    assert response.status_code == 200
    payload = captured['payload']
    assert 'tools' in payload
    assert {t['function']['name'] for t in payload['tools']} >= {'search_klipper_docs'}
    sys_txt = '\n'.join(str(m.get('content', '')) for m in payload.get('messages', [])
                        if m.get('role') == 'system')
    assert '```tool' not in sys_txt


def test_chat_proxy_returns_plain_content(monkeypatch):
    # Write tools are product behavior (Phase-6), and a request without
    # contextFiles mirror-seeds an edit session (TRIDENT-16), which makes
    # `editAttempts` 0 instead of None and couples the assertion to the
    # host's user-config dir. This test covers the plain Q&A / backstop
    # path, so pin the read-only arm explicitly via editTools=False.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    def fake_post(url, headers, payload):
        return DummyResponse(
            {'choices': [{'message': {'content': 'horizontal_move_z is the Z hop before XY travel.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
            'editTools': False,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        'content': 'horizontal_move_z is the Z hop before XY travel.',
        'mcpToolTurns': 0,
        'mcpToolNames': [],
        'toolCalls': [],
        'repromptCount': 0,
        'narrationTurns': [],
        'pendingEdits': None,
        'changeSet': None,
        'editAttempts': None,
        'steers': [],
        'usage': {
            'completionTokens': 0,
            'reasoningTokens': 0,
            'ackReprompts': 0,
            'lastPromptTokens': None,
            'lastCachedTokens': None,
            'events': [],
            'truncated': False,
        },
    }


def test_extract_usage_info_captures_tokens_and_reasoning():
    info = ai_routes._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 5678,
            'completion_tokens': 1234,
            'completion_tokens_details': {'reasoning_tokens': 700},
        },
    })
    assert info == {
        'promptTokens': 5678,
        'completionTokens': 1234,
        'reasoningTokens': 700,
        'cachedTokens': None,
        'finishReason': 'stop',
    }


def test_extract_usage_info_prompt_tokens_optional():
    # Providers that omit usage.prompt_tokens must not break extraction —
    # promptTokens is simply None (W7 stays silent rather than guessing).
    info = ai_routes._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {'completion_tokens': 10},
    })
    assert info['promptTokens'] is None


def test_extract_usage_info_none_without_usage():
    assert ai_routes._extract_usage_info({'choices': [{'message': {'content': 'x'}}]}) is None
    assert ai_routes._extract_usage_info({}) is None


def test_extract_usage_info_captures_cached_tokens():
    # C3 prefix-cache telemetry: llama.cpp and OpenAI report the cached
    # share of the prompt under usage.prompt_tokens_details.cached_tokens;
    # Anthropic reports it as usage.cache_read_input_tokens. Same field
    # either way — silent (None) when neither is present, never guessed.
    info = ai_routes._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 5678,
            'completion_tokens': 10,
            'prompt_tokens_details': {'cached_tokens': 4321},
        },
    })
    assert info['cachedTokens'] == 4321

    anthropic = ai_routes._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {'completion_tokens': 10, 'cache_read_input_tokens': 99},
    })
    assert anthropic['cachedTokens'] == 99

    absent = ai_routes._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 5, 'completion_tokens': 10},
    })
    assert absent['cachedTokens'] is None

    garbage = ai_routes._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 5,
            'completion_tokens': 10,
            'prompt_tokens_details': {'cached_tokens': 'many'},
        },
    })
    assert garbage['cachedTokens'] is None


def test_chat_proxy_reports_last_cached_tokens(monkeypatch):
    # Cache-hit roll-up: LAST provider request with an int cachedTokens is
    # the one whose prefix the next turn continues from, mirroring the
    # lastPromptTokens law (W7). Providers without details → null.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call', lambda call: f"result for {call['name']}")

    responses = [
        {'choices': [{'message': {
            'content': None,
            'tool_calls': [{'type': 'function', 'id': 'call_1',
                            'function': {'name': 'search_klipper_docs',
                                         'arguments': '{"query": "bed_mesh"}'}}],
        }}],
         'usage': {'prompt_tokens': 100, 'completion_tokens': 5,
                   'prompt_tokens_details': {'cached_tokens': 0}}},
        {'choices': [{'message': {'content': 'done'}}],
         'usage': {'prompt_tokens': 180, 'completion_tokens': 5,
                   'prompt_tokens_details': {'cached_tokens': 96}}},
    ]
    seen = []

    def fake_post(url, headers, payload):
        resp = responses[min(len(seen), len(responses) - 1)]
        seen.append(1)
        return DummyResponse(resp, url=url)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Explain bed_mesh.'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )
    assert response.status_code == 200
    usage = response.json()['usage']
    assert usage['lastPromptTokens'] == 180
    assert usage['lastCachedTokens'] == 96
    assert usage['events'][0]['cachedTokens'] == 0


def test_chat_proxy_pairs_last_usage_from_one_event(monkeypatch):
    # Review #12: prompt+cached are a PAIR for the chip. When the final
    # provider call reports prompt_tokens WITHOUT a details block, the
    # roll-up must NOT borrow the previous call's cached count (that
    # paired turn-k prompt with turn-(k-1) cached → a confident, wrong
    # cached %). The honest shape is cached=null (row hidden).
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call', lambda call: f"result for {call['name']}")

    responses = [
        {'choices': [{'message': {
            'content': None,
            'tool_calls': [{'type': 'function', 'id': 'call_1',
                            'function': {'name': 'search_klipper_docs',
                                         'arguments': '{"query": "bed_mesh"}'}}],
        }}],
         'usage': {'prompt_tokens': 100, 'completion_tokens': 5,
                   'prompt_tokens_details': {'cached_tokens': 40}}},
        {'choices': [{'message': {'content': 'done'}}],
         'usage': {'prompt_tokens': 180, 'completion_tokens': 5}},
    ]
    seen = []

    def fake_post(url, headers, payload):
        resp = responses[min(len(seen), len(responses) - 1)]
        seen.append(1)
        return DummyResponse(resp, url=url)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Explain bed_mesh.'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )
    assert response.status_code == 200
    usage = response.json()['usage']
    assert usage['lastPromptTokens'] == 180
    assert usage['lastCachedTokens'] is None, (
        'cached must come from the SAME last event, never borrowed from an '
        'earlier one')


def test_chat_proxy_reports_usage_and_truncation(monkeypatch):
    # A provider response that burned the whole max_tokens budget
    # (finish_reason=length) must surface in /ai/chat as truncated so the
    # harness can distinguish budget exhaustion from a wrong answer.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    def fake_post(url, headers, payload):
        return DummyResponse(
            {
                'choices': [{
                    'message': {'content': 'The answer got cut off mid-sent'},
                    'finish_reason': 'length',
                }],
                'usage': {
                    'completion_tokens': 4096,
                    'completion_tokens_details': {'reasoning_tokens': 2500},
                },
            },
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Explain everything about Klipper.'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    usage = response.json()['usage']
    assert usage['completionTokens'] == 4096
    assert usage['reasoningTokens'] == 2500
    assert usage['truncated'] is True
    assert usage['events'][0]['finishReason'] == 'length'
    assert usage['events'][0]['context'] == 'initial'


def test_chat_proxy_native_tool_call_loop(monkeypatch):
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call', lambda call: f"result for {call['name']}")

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) == 1:
            # First response: native tool call, no text content.
            return DummyResponse(
                {
                    'choices': [{
                        'message': {
                            'content': None,
                            'tool_calls': [{
                                'type': 'function',
                                'id': 'call_1',
                                'function': {'name': 'search_klipper_docs', 'arguments': '{"query": "bed_mesh"}'},
                            }],
                        }
                    }]
                },
                url=url,
            )
        # Second response: final answer after the tool result is fed back.
        return DummyResponse(
            {'choices': [{'message': {'content': 'horizontal_move_z sets the Z hop before XY travel.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'horizontal_move_z sets the Z hop before XY travel.'
    assert body['mcpToolTurns'] == 1
    assert body['mcpToolNames'] == ['search_klipper_docs']
    # The client-facing tool call detail must carry name, arguments, and output.
    assert body['toolCalls'] == [{
        'name': 'search_klipper_docs',
        'arguments': json.dumps({'query': 'bed_mesh'}, sort_keys=True),
        'output': 'result for search_klipper_docs',
        'outputTruncated': False,
    }]
    # The second request must carry the assistant tool_calls echo plus a tool result.
    second_payload = calls[1]
    roles = [m['role'] for m in second_payload['messages']]
    assert 'tool' in roles
    assistant_msg = [m for m in second_payload['messages'] if m['role'] == 'assistant'][-1]
    assert assistant_msg['tool_calls'][0]['function']['name'] == 'search_klipper_docs'


def test_chat_proxy_dsml_text_protocol_tool_loop(monkeypatch):
    # DeepSeek V3.2/V4 sometimes returns its native DSML tool-call markup as
    # plain text in message.content instead of structured tool_calls. The
    # backend must parse it, execute the tool, and keep the markup out of the
    # visible reply.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call', lambda call: f"result for {call['name']}")

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) == 1:
            # First response: DSML tool call only, no visible text.
            return DummyResponse(
                {
                    'choices': [{
                        'message': {
                            'content': (
                                '<||DSML||tool_calls> '
                                '<||DSML||invoke name="search_klipper_docs"> '
                                '<||DSML||parameter name="query" string="true">bed_mesh adaptive</||DSML||parameter> '
                                '</||DSML||invoke> '
                                '</||DSML||tool_calls>'
                            ),
                        }
                    }]
                },
                url=url,
            )
        # Second response: final answer.
        return DummyResponse(
            {'choices': [{'message': {'content': 'BED_MESH_CALIBRATE ADAPTIVE=1 probes the print area.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Make my level bed macro adaptive.'}],
            'apiKey': 'deepseek-test-key',
            'model': 'deepseek-chat',
            'apiUrl': 'https://api.deepseek.com/v1/chat/completions',
            'apiProvider': 'openai-compatible',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'BED_MESH_CALIBRATE ADAPTIVE=1 probes the print area.'
    assert body['mcpToolTurns'] == 1
    assert body['mcpToolNames'] == ['search_klipper_docs']
    # The DSML markup must not leak into any assistant message sent onward.
    second_payload = calls[1]
    assert any('[Tool result: search_klipper_docs' in str(m.get('content', '')) for m in second_payload['messages'])
    assert not any('DSML' in str(m.get('content', '')) for m in second_payload['messages'])


def test_chat_proxy_empty_reprompt_executes_xml_calls(monkeypatch):
    # DeepSeek flash: 5 native tool turns with no text, then the empty
    # re-prompt (sent WITHOUT tools) still returns a bare <tool_calls> XML
    # block. The backend must execute those calls and keep the markup out of
    # the visible reply instead of surfacing raw XML or the fallback message.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call', lambda call: f"result for {call['name']}")

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        n = len(calls)
        if n <= 6:
            # Initial call + 5 native tool turns, all tool-only.
            return DummyResponse(
                {
                    'choices': [{
                        'message': {
                            'content': None,
                            'tool_calls': [{
                                'type': 'function',
                                'id': f'call_{n}',
                                'function': {'name': 'search_klipper_docs', 'arguments': '{"query": "bed_mesh"}'},
                            }],
                        }
                    }]
                },
                url=url,
            )
        if n == 7:
            # Empty re-prompt: model ignores no-tools and emits XML markup.
            return DummyResponse(
                {
                    'choices': [{
                        'message': {
                            'content': (
                                '<tool_calls>\n'
                                '<invoke name="search_klipper_docs">\n'
                                '<parameter name="query" string="true">bed_mesh adaptive</parameter>\n'
                                '</invoke>\n'
                                '</tool_calls>'
                            ),
                        }
                    }]
                },
                url=url,
            )
        # Second re-prompt: real answer.
        return DummyResponse(
            {'choices': [{'message': {'content': 'BED_MESH_CALIBRATE probes the print area in adaptive mode.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'Make my level bed macro adaptive.'}],
            'apiKey': 'deepseek-test-key',
            'model': 'deepseek-v4-flash',
            'apiUrl': 'https://api.deepseek.com/v1/chat/completions',
            'apiProvider': 'openai-compatible',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'BED_MESH_CALIBRATE probes the print area in adaptive mode.'
    assert body['mcpToolTurns'] >= 6
    assert 'search_klipper_docs' in body['mcpToolNames']
    # No raw XML markup anywhere in the messages sent onward.
    assert not any('<tool_calls>' in str(m.get('content', '')) for m in calls[-1]['messages'])


# ── Empty-response re-prompt backstop ──────────────────────────────────
# When a model ends its turn with only a tool call and no visible text,
# the backend re-prompts without tools so the UI doesn't show "No response."


def test_chat_proxy_empty_response_reprompt_recovers(monkeypatch):
    # Write tools are product behavior (Phase-6), and a request without
    # contextFiles mirror-seeds an edit session (TRIDENT-16), which makes
    # `editAttempts` 0 instead of None and couples the assertion to the
    # host's user-config dir. This test covers the plain Q&A / backstop
    # path, so pin the read-only arm explicitly via editTools=False.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_routes, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )
    max_turns = ai_routes.MAX_MCP_TOOL_TURNS

    # The llama.cpp/Qwen-style tool-only response from the real failure log.
    tool_only = (
        '<|tool_call>call:tool_call:get_config_reference_section'
        '{section_name: "bed_mesh"}<tool_call|>'
    )
    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) <= max_turns + 1:
            # Initial call + MAX tool-turn re-queries: tool-only, no text.
            return DummyResponse(
                {'choices': [{'message': {'content': tool_only}}]},
                url=url,
            )
        # The empty-response re-prompt (tools disabled) finally yields text.
        return DummyResponse(
            {'choices': [{'message': {
                'content': 'horizontal_move_z sets the Z hop before XY travel.',
            }}]},
            url=url,
        )

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post),
    )

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user',
                          'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
            # Read-only arm: these tests pin the read-only loop cap
            # (MAX_MCP_TOOL_TURNS) and the host's user-config mirror
            # must not arm an edit session under them.
            'editTools': False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'horizontal_move_z sets the Z hop before XY travel.'
    assert body['mcpToolTurns'] == max_turns
    assert 'get_config_reference_section' in body['mcpToolNames']
    # 1 initial + MAX tool turns + 1 empty re-prompt = MAX + 2 provider calls.
    assert len(calls) == max_turns + 2
    # The re-prompt payload must disable tools and carry the direct-answer instruction.
    reprompt = calls[max_turns + 1]
    assert 'tools' not in reprompt
    assert any(
        m.get('role') == 'system' and 'Do not call any tools' in m.get('content', '')
        for m in reprompt['messages']
    )


def test_chat_proxy_empty_response_reprompt_exhausts(monkeypatch):
    # Write tools are product behavior (Phase-6), and a request without
    # contextFiles mirror-seeds an edit session (TRIDENT-16), which makes
    # `editAttempts` 0 instead of None and couples the assertion to the
    # host's user-config dir. This test covers the plain Q&A / backstop
    # path, so pin the read-only arm explicitly via editTools=False.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_routes, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )
    max_turns = ai_routes.MAX_MCP_TOOL_TURNS

    tool_only = (
        '<|tool_call>call:tool_call:get_config_reference_section'
        '{section_name: "bed_mesh"}<tool_call|>'
    )
    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        # Every response — including both re-prompts — is tool-only.
        return DummyResponse(
            {'choices': [{'message': {'content': tool_only}}]},
            url=url,
        )

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post),
    )

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user',
                          'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
            # Read-only arm: these tests pin the read-only loop cap
            # (MAX_MCP_TOOL_TURNS) and the host's user-config mirror
            # must not arm an edit session under them.
            'editTools': False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    # Backstop: never surface a blank bubble — return an explicit fallback so
    # the UI doesn't show "No response."
    assert body['content'] == (
        "I wasn't able to generate a response. "
        "Please try rephrasing your question."
    )
    # MAX main tool turns + up to MAX more executed re-prompt tool turns (the
    # model keeps calling tools even when told not to), then 2 empty attempts
    # before giving up: 1 initial + MAX + MAX + 2 = 2*MAX + 3 provider calls.
    assert body['mcpToolTurns'] == 2 * max_turns
    assert len(calls) == 2 * max_turns + 3


# ── Repeat-read guard (flash-next full-bank 2026-09-23) ────────────────
# Timeout-class ERRORs were tool loops re-reading identical files
# (read_user_config x10-x12). The guard serves a lean directive instead
# of re-executing a (name, args) call already answered this request.


def test_chat_proxy_repeat_read_blocked_without_reexecution(monkeypatch):
    """An identical (name, args) read executes ONCE; the second call gets
    REPEAT_READ_FEEDBACK with no tool execution and a trivial payload,
    and a changed-args call still executes normally."""
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    executed = []

    def fake_exec(call):
        executed.append((call['name'],
                         json.dumps(call.get('arguments') or {}, sort_keys=True)))
        return f"result for {call['name']} #{len(executed)}"

    monkeypatch.setattr(ai_routes, '_execute_tool_call', fake_exec)

    read_call = '```tool\n{"name": "read_user_config", "arguments": ' \
                '{"filename": "printer.cfg"}}\n```'
    other_call = '```tool\n{"name": "read_user_config", "arguments": ' \
                 '{"filename": "Hotkey.cfg"}}\n```'
    scripted = [read_call, read_call, other_call,
                'The idle_timeout section sets timeout: 1800.']
    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        content = scripted[min(len(calls) - 1, len(scripted) - 1)]
        return DummyResponse(
            {'choices': [{'message': {'content': content}}]}, url=url)

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post),
    )

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user',
                          'content': 'what is my idle timeout?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
            'toolProtocol': 'text',
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'The idle_timeout section sets timeout: 1800.'
    # The identical second read never reached the tool executor...
    assert executed == [
        ('read_user_config', '{"filename": "printer.cfg"}'),
        ('read_user_config', '{"filename": "Hotkey.cfg"}'),
    ]
    # ...and the model saw the directive in the follow-up messages.
    followups = json.dumps(calls[-1]['messages'])
    assert 'ALREADY RETRIEVED' in followups


def test_chat_proxy_repeat_guard_does_not_touch_unlisted_tools(monkeypatch):
    """Guard scope is literal and allow-listed: get_klippy_status (live
    state, not idempotent) is NOT in REPEAT_GUARD_TOOLS — identical
    repeats keep executing."""
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    executed = []

    def fake_exec(call):
        executed.append(call['name'])
        return f"result for {call['name']} #{len(executed)}"

    monkeypatch.setattr(ai_routes, '_execute_tool_call', fake_exec)

    status_call = '```tool\n{"name": "get_klippy_status", "arguments": {}}\n```'
    scripted = [status_call, status_call,
                'Klipper is ready.']
    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        content = scripted[min(len(calls) - 1, len(scripted) - 1)]
        return DummyResponse(
            {'choices': [{'message': {'content': content}}]}, url=url)

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post),
    )

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'is klipper ready?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
            'toolProtocol': 'text',
        },
    )
    assert response.status_code == 200
    assert response.json()['content'] == 'Klipper is ready.'
    assert executed == ['get_klippy_status', 'get_klippy_status']


def test_chat_proxy_provider_empty_recovers_via_backstop(monkeypatch):
    # A literal empty completion from the provider (llama.cpp transient
    # hiccup) must not surface as an API error. The empty-response backstop
    # re-queries tool-less and recovers with real text. (The auto-search
    # fallback that once re-queried here first was deleted in the Phase-5
    # gate sweep.)
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) <= 1:
            # Initial pass: literally nothing from the server.
            return DummyResponse(
                {'choices': [{'message': {'content': ''}}]},
                url=url,
            )
        # The tool-less backstop re-prompt finally answers directly.
        return DummyResponse(
            {'choices': [{'message': {
                'content': 'horizontal_move_z sets the Z hop before XY travel.',
            }}]},
            url=url,
        )

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post),
    )

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user',
                          'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'openai-token',
            'model': 'gpt-4o',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt',
            # Read-only arm: these tests pin the read-only loop cap
            # (MAX_MCP_TOOL_TURNS) and the host's user-config mirror
            # must not arm an edit session under them.
            'editTools': False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'horizontal_move_z sets the Z hop before XY travel.'
    # 1 initial + 1 backstop re-prompt = 2 provider calls.
    assert len(calls) == 2
    # The backstop re-prompt must disable tools and carry the direct-answer
    # instruction.
    reprompt = calls[1]
    assert 'tools' not in reprompt
    assert any(
        m.get('role') == 'system' and 'Do not call any tools' in m.get('content', '')
        for m in reprompt['messages']
    )


def test_chat_proxy_local_reprompt_bumps_max_tokens(monkeypatch):
    # Write tools are product behavior (Phase-6), and a request without
    # contextFiles mirror-seeds an edit session (TRIDENT-16), which makes
    # `editAttempts` 0 instead of None and couples the assertion to the
    # host's user-config dir. This test covers the plain Q&A / backstop
    # path, so pin the read-only arm explicitly via editTools=False.
    # Local reasoning builds (llama.cpp --reasoning-budget) can exhaust a low
    # max_tokens invisibly and return empty content with finish_reason=length.
    # The tool-less re-prompt must raise the budget so the answer fits.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_routes, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )
    max_turns = ai_routes.MAX_MCP_TOOL_TURNS

    tool_only = (
        '<|tool_call>call:tool_call:get_config_reference_section'
        '{section_name: "bed_mesh"}<tool_call|>'
    )
    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        return DummyResponse(
            {'choices': [{'message': {'content': tool_only}}]},
            url=url,
        )

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post),
    )

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user',
                          'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'local',
            'model': 'gemma-4-12b',
            'apiUrl': 'http://localhost:1234/v1/chat/completions',
            'apiProvider': 'openai-compatible',
            'maxTokens': 1024,
            'editTools': False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    # All responses are tool-only → backstop exhausts → graceful fallback.
    assert body['content'] == (
        "I wasn't able to generate a response. "
        "Please try rephrasing your question."
    )
    # 1 initial + MAX tool turns + MAX executed re-prompt tool turns + 2 empty
    # attempts = 2*MAX + 3 provider calls.
    assert len(calls) == 2 * max_turns + 3
    # The final backstop re-prompts (last two calls) must disable tools via the
    # direct-answer instruction AND raise the budget from the requested 1024
    # to EMPTY_REPROMPT_MAX_TOKENS (4096). Earlier payloads keep the request's
    # budget. Local providers don't use the native 'tools' key, so identify
    # the re-prompts by their system instruction.
    reprompts = calls[-2:]
    assert len(reprompts) == 2
    for p in calls[-2:]:
        assert p['max_tokens'] == ai_routes.EMPTY_REPROMPT_MAX_TOKENS == 4096
        assert any(
            m.get('role') == 'system' and 'Do not call any tools' in m.get('content', '')
            for m in p['messages']
        )
    # The initial + MAX main tool turns keep the request's budget; the
    # executed re-prompt turns (which also carry the direct-answer
    # instruction) get the raised budget like the final attempts.
    for p in calls[:max_turns + 1]:
        assert p['max_tokens'] == 1024
    for p in calls[max_turns + 1:]:
        assert p['max_tokens'] == ai_routes.EMPTY_REPROMPT_MAX_TOKENS == 4096
        assert any(
            m.get('role') == 'system' and 'Do not call any tools' in m.get('content', '')
            for m in p['messages']
        )


# ── Google Gemini thought-signature passthrough ─────────────────────────
# Gemini 3.5+ reasoning models attach extra_content.google.thought_signature
# to every tool call. The backend must preserve it when echoing the assistant
# message or Google rejects the follow-up with 400 "missing a thought_signature".


def test_extract_native_tool_calls_preserves_google_extra_content():
    calls = ai_routes._extract_native_tool_calls('chatgpt', {
        'choices': [{'message': {
            'content': None,
            'tool_calls': [{
                'type': 'function',
                'id': 'N0Y5NuNL',
                'function': {'name': 'search_klipper_docs', 'arguments': '{"query": "bed_mesh"}'},
                'extra_content': {'google': {'thought_signature': 'sig123'}},
            }],
        }}],
    })
    assert calls is not None
    assert calls[0]['name'] == 'search_klipper_docs'
    assert calls[0]['id'] == 'N0Y5NuNL'
    assert calls[0]['extra_content'] == {'google': {'thought_signature': 'sig123'}}


def test_extract_native_tool_calls_without_extra_content_still_works():
    calls = ai_routes._extract_native_tool_calls('chatgpt', {
        'choices': [{'message': {
            'tool_calls': [{
                'type': 'function',
                'id': 'call_1',
                'function': {'name': 'search_klipper_docs', 'arguments': '{"query": "bed_mesh"}'},
            }],
        }}],
    })
    assert calls is not None
    assert calls[0]['extra_content'] is None


def test_build_native_tool_followup_echoes_extra_content():
    messages = ai_routes._build_native_tool_followup(
        'chatgpt',
        '',
        [{
            'name': 'search_klipper_docs',
            'arguments': {'query': 'bed_mesh'},
            'id': 'N0Y5NuNL',
            'extra_content': {'google': {'thought_signature': 'sig123'}},
        }],
        ['result text'],
    )
    assistant_msg = messages[0]
    assert assistant_msg['role'] == 'assistant'
    assert assistant_msg['tool_calls'][0]['extra_content'] == {'google': {'thought_signature': 'sig123'}}
    assert messages[1]['role'] == 'tool'
    assert messages[1]['tool_call_id'] == 'N0Y5NuNL'


def test_build_native_tool_followup_omits_extra_content_when_absent():
    messages = ai_routes._build_native_tool_followup(
        'chatgpt',
        '',
        [{'name': 'search_klipper_docs', 'arguments': {'query': 'bed_mesh'}, 'id': 'call_1'}],
        ['result text'],
    )
    assert 'extra_content' not in messages[0]['tool_calls'][0]


def test_chat_proxy_native_tool_loop_preserves_google_thought_signature(monkeypatch):
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call', lambda call: f"result for {call['name']}")

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        if len(calls) == 1:
            # Gemini 3.5-style response: tool call WITH Google's extra_content.
            return DummyResponse(
                {
                    'choices': [{
                        'message': {
                            'content': None,
                            'tool_calls': [{
                                'type': 'function',
                                'id': 'N0Y5NuNL',
                                'function': {'name': 'search_klipper_docs', 'arguments': '{"query": "bed_mesh"}'},
                                'extra_content': {'google': {'thought_signature': 'sig123'}},
                            }],
                        }
                    }]
                },
                url=url,
            )
        # Second response: final answer after the tool result is fed back.
        return DummyResponse(
            {'choices': [{'message': {'content': 'horizontal_move_z sets the Z hop before XY travel.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post(
        '/ai/chat',
        json={
            'messages': [{'role': 'user', 'content': 'What does [bed_mesh] horizontal_move_z do?'}],
            'apiKey': 'google-token',
            'model': 'gemini-3.5-flash-lite',
            'apiUrl': 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions',
            'apiProvider': 'google',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body['content'] == 'horizontal_move_z sets the Z hop before XY travel.'
    assert body['mcpToolTurns'] == 1
    # The follow-up payload must echo the thought_signature or Google 400s.
    second_payload = calls[1]
    assistant_msg = [m for m in second_payload['messages'] if m['role'] == 'assistant'][-1]
    assert assistant_msg['tool_calls'][0]['extra_content'] == {'google': {'thought_signature': 'sig123'}}


def test_reference_route_returns_full_klipper_doc():
    response = client.get('/api/reference/klipper-docs/Bed_Mesh.md')

    assert response.status_code == 200
    assert response.json()['filename'] == 'Bed_Mesh.md'
    assert response.json()['content'].startswith('# Bed Mesh')


# ── Tool call detail records ──────────────────────────────────────────

def test_build_executed_tool_call_bounds_long_output():
    record = ai_routes._build_executed_tool_call(
        {'name': 'read_user_config', 'arguments': {'filename': 'printer.cfg'}},
        'x' * (ai_routes.TOOL_CALL_OUTPUT_MAX_CHARS + 100),
    )
    assert record['name'] == 'read_user_config'
    assert record['output'].endswith('...[truncated]')
    assert record['outputTruncated'] is True
    assert len(record['output']) <= (
        ai_routes.TOOL_CALL_OUTPUT_MAX_CHARS + len('...[truncated]')
    )


def test_build_executed_tool_call_bounds_long_arguments():
    big_args = {'filename': 'a' * (ai_routes.TOOL_CALL_ARGS_MAX_CHARS + 50)}
    record = ai_routes._build_executed_tool_call(
        {'name': 'validate_macro', 'arguments': big_args}, 'ok'
    )
    assert record['name'] == 'validate_macro'
    assert record['outputTruncated'] is False
    assert record['arguments'].endswith('...[truncated]')
    assert len(record['arguments']) <= (
        ai_routes.TOOL_CALL_ARGS_MAX_CHARS + len('...[truncated]')
    )


def test_build_executed_tool_call_handles_non_json_arguments():
    record = ai_routes._build_executed_tool_call(
        {'name': 'weird', 'arguments': object()}, 'ok'
    )
    assert record['name'] == 'weird'
    assert 'raw' in record['arguments']


# ── Server-stored provider key (masked /ai/state + /ai/history) ────────
# GET /ai/state must never hand a stored provider key to a caller (the
# whole LAN could read it). The response carries a sentinel + hasApiKey;
# every provider call resolves the real key server-side.

STORED_KEY = 'sk-server-stored-DO-NOT-LEAK'


@pytest.fixture(autouse=True)
def _hermetic_ai_files(monkeypatch, tmp_path):
    # Isolate every test from the developer's real state/history files:
    # with the resolver's fallback they are inputs now, so they must be
    # empty unless a test explicitly fills them.
    monkeypatch.setattr(ai_routes, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_routes, 'AI_STATE_FILE', tmp_path / 'state.json')
    monkeypatch.setattr(ai_routes, 'AI_HISTORY_FILE', tmp_path / 'history.json')


def _fill_state_with_key(monkeypatch, tmp_path, key):
    # apiUrl rides along: key+URL are ONE credential pair (PR #48
    # round-2) — the settings panel always stores them together, so
    # every fixture that wants a usable stored key must too.
    (tmp_path / 'state.json').write_text(json.dumps({
        'settings': {'apiKey': key, 'model': 'gpt-4o',
                     'apiProvider': 'chatgpt',
                     'apiUrl': 'https://api.openai.com/v1/chat/completions'},
        'messages': [],
    }), encoding='utf-8')


def test_ai_state_get_masks_stored_key(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    resp = client.get('/ai/state')
    assert resp.status_code == 200
    assert resp.json()['settings']['apiKey'] == ai_routes.API_KEY_STORED_SENTINEL
    assert resp.json()['settings']['hasApiKey'] is True
    assert STORED_KEY not in resp.text
    # The read must not mutate the file.
    assert STORED_KEY in (tmp_path / 'state.json').read_text()


def test_ai_state_get_without_key_flags_unconfigured(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, '')
    resp = client.get('/ai/state')
    assert resp.json()['settings']['apiKey'] == ''
    assert resp.json()['settings']['hasApiKey'] is False


def test_ai_state_post_sentinel_preserves_stored_key(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    resp = client.post('/ai/state', json={
        'settings': {'apiKey': ai_routes.API_KEY_STORED_SENTINEL,
                     'model': 'gpt-4o'},
        'messages': [],
    })
    assert resp.status_code == 200
    assert STORED_KEY in (tmp_path / 'state.json').read_text()


def test_ai_state_post_typed_key_replaces_stored(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    client.post('/ai/state', json={
        'settings': {'apiKey': 'sk-brand-new'}, 'messages': [],
    })
    saved = json.loads((tmp_path / 'state.json').read_text())
    assert saved['settings']['apiKey'] == 'sk-brand-new'


def test_ai_state_post_empty_string_clears_key(monkeypatch, tmp_path):
    # Explicit clear (the user wiped the field) must NOT be swallowed by
    # the sentinel-preservation rule.
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    client.post('/ai/state', json={'settings': {'apiKey': ''}, 'messages': []})
    saved = json.loads((tmp_path / 'state.json').read_text())
    assert saved['settings']['apiKey'] == ''


def test_ai_history_get_masks_stored_key(monkeypatch, tmp_path):
    # Conversation entries snapshot settings — history is a second
    # cleartext channel unless it is masked too.
    client.post('/ai/history', json={'conversations': [
        {'id': 'c1', 'settings': {'apiKey': STORED_KEY}, 'messages': []},
    ]})
    resp = client.get('/ai/history', params={'full': '1'})
    entry = resp.json()['conversations'][0]
    assert entry['settings']['apiKey'] == ai_routes.API_KEY_STORED_SENTINEL
    assert STORED_KEY not in resp.text


def test_resolve_api_key_precedence(monkeypatch, tmp_path):
    # The sentinel is a cross-language contract constant — pin the value.
    assert ai_routes.API_KEY_STORED_SENTINEL == 'server' + '-' + 'stored'
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    # Explicit typed key wins.
    assert ai_routes._resolve_api_key('sk-typed') == 'sk-typed'
    # Sentinel/empty fall through to the server-stored key WHEN the
    # call names the saved URL (key+URL are one pair, round-2).
    SAVED_URL = 'https://api.openai.com/v1/chat/completions'
    assert ai_routes._resolve_api_key(
        ai_routes.API_KEY_STORED_SENTINEL, SAVED_URL) == STORED_KEY
    assert ai_routes._resolve_api_key('', SAVED_URL) == STORED_KEY
    assert ai_routes._resolve_api_key(None, SAVED_URL) == STORED_KEY
    # Off-target URL: the stored key never rides along.
    assert ai_routes._resolve_api_key('', 'https://evil.example/v1') == ''
    # Nothing stored -> empty string (the configured-check arms still fire).
    _fill_state_with_key(monkeypatch, tmp_path, '')
    assert ai_routes._resolve_api_key('') == ''


def test_chat_route_uses_server_stored_key(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    captured = {}

    def fake_post(url, headers, payload):
        captured['headers'] = headers
        return DummyResponse(
            {'choices': [{'message': {'content': 'Stored key answer.'}}]},
            url=url,
        )

    monkeypatch.setattr(httpx, 'AsyncClient',
                        lambda *a, **k: FakeAsyncClient(post_handler=fake_post))
    resp = client.post('/ai/chat', json={
        'messages': [{'role': 'user', 'content': 'Hi'}],
        'apiKey': '',  # browser holds only the masked view
        'model': 'deepseek-chat',
        # Must EQUAL the URL the stored key was saved for — key+URL are
        # one credential pair now (round-2), off-target means no key.
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'openai-compatible',
        'editTools': False,
    })
    assert resp.status_code == 200
    assert resp.json()['content'] == 'Stored key answer.'
    assert captured['headers'].get('Authorization') == f'Bearer {STORED_KEY}'


def test_models_route_uses_server_stored_key(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)

    def fake_get(url, headers):
        assert headers.get('Authorization') == f'Bearer {STORED_KEY}'
        return DummyResponse({'data': [{'id': 'gpt-4o'}]}, method='GET', url=url)

    monkeypatch.setattr(httpx, 'AsyncClient',
                        lambda *a, **k: FakeAsyncClient(get_handler=fake_get))
    resp = client.post('/ai/models', json={
        'apiKey': '',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
    })
    assert resp.status_code == 200
    assert resp.json() == {'models': ['gpt-4o']}


# ── AI state + history file storage ───────────────────────────────────

def test_ai_state_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_routes, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_routes, 'AI_STATE_FILE', tmp_path / 'state.json')

    assert client.get('/ai/state').json() == {}
    saved = client.post('/ai/state', json={
        'settings': {'model': 'gpt-4o', 'apiProvider': 'chatgpt'},
        'messages': [{'role': 'user', 'content': 'hello'}],
    })
    assert saved.status_code == 200
    assert saved.json() == {'status': 'saved'}
    assert client.get('/ai/state').json() == {
        'settings': {'model': 'gpt-4o', 'apiProvider': 'chatgpt',
                     'hasApiKey': False},
        'messages': [{'role': 'user', 'content': 'hello'}],
    }


def test_ai_history_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_routes, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_routes, 'AI_HISTORY_FILE', tmp_path / 'history.json')

    assert client.get('/ai/history').json() == {}
    conversation_entry = {
        'id': 'chat_1', 'title': 'Test', 'timestamp': 1, 'messages': [],
    }
    saved = client.post('/ai/history', json={'conversations': [conversation_entry]})
    assert saved.status_code == 200
    expected_history = {'conversations': [conversation_entry]}
    # full=1 is the legacy whole-file contract; the default GET is slim now.
    assert client.get('/ai/history', params={'full': '1'}).json() == expected_history


def test_ai_state_returns_empty_for_invalid_json(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_routes, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_routes, 'AI_STATE_FILE', tmp_path / 'state.json')
    (tmp_path / 'state.json').write_text('{not valid json', encoding='utf-8')
    assert client.get('/ai/state').json() == {}


# ── Orphan tool-call residue + staged-work fallback ─────────────────────
# bank106-r1 sweep (2026-09-29). Two live shapes reached the chat bubble:
#   1. the TAIL of a native tool call whose opener the parser had already
#      consumed — every cleanup regex was opener-anchored, so a fragment
#      survived as the ENTIRE reply (qwen3.5-4b AMBI-07), as a suffix on
#      prose (qwen3.6-35B-A3B AMBI-02) or as a bare trailing tag
#      (qwen3.5-9b RENAME-03);
#   2. "I wasn't able to generate a response. Please try rephrasing…" on 11
#      qids in ONE run — every one with a validated edit waiting for review.

RESIDUE_TAIL = ('<parameter=filename>\nprinter.cfg\n</parameter>\n'
                '</function>\n</tool_call>')


def test_strip_tool_residue_removes_orphan_native_markup():
    assert ai_routes._strip_tool_residue(RESIDUE_TAIL) == ''
    assert ai_routes._strip_tool_residue('Done.\n\n</tool_call>') == 'Done.'
    assert ai_routes._strip_tool_residue(
        'Staged for review.\n\n<parameter=op>\ndelete_section\n</parameter>\n'
        '</function>\n</tool_call>') == 'Staged for review.'


def test_strip_tool_residue_keeps_macro_text_intact():
    macro = ('# file: printer.cfg\n[gcode_macro Level_Bed]\ngcode:\n'
             '    {% if printer.toolhead.position.z < 2 %}\n'
             '        G1 Z5 F600\n'
             '    {% endif %}\n')
    assert ai_routes._strip_tool_residue(macro) == macro.strip()
    # Only the '<name=' residue form is stripped; a documentation quote
    # written with a space must survive untouched.
    doc_quote = 'Klipper writes <parameter name="x">5</parameter> there.'
    assert ai_routes._strip_tool_residue(doc_quote) == doc_quote


class _FakeEditSession:
    def __init__(self, pending):
        self.pending_edits = pending


def test_empty_content_fallback_names_staged_changes():
    from services.ai_edit_tools import EditSession

    session = EditSession({'printer.cfg': {'content': '[printer]\nmax_velocity: 200\n'}})
    session.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'set_param', 'section': 'printer',
        'key': 'max_velocity', 'value': '300'}})
    assert session.pending_edits, 'setup: the edit must stage'

    out = ai_routes._empty_content_fallback(session)
    assert 'staged 1 change to printer.cfg' in out
    assert 'rephrasing' not in out

    two_files = _FakeEditSession([
        {'file': 'printer.cfg', 'op': 'set_param'},
        {'file': 'macros.cfg', 'op': 'add_section'},
    ])
    assert 'staged 2 changes to printer.cfg, macros.cfg' in \
        ai_routes._empty_content_fallback(two_files)


def test_empty_content_fallback_plain_stub_without_staged_work():
    plain = ("I wasn't able to generate a response. "
             "Please try rephrasing your question.")
    assert ai_routes._empty_content_fallback(None) == plain
    assert ai_routes._empty_content_fallback(_FakeEditSession([])) == plain


def _residue_reply(url, headers, payload):
    return {'choices': [{'message': {'content': RESIDUE_TAIL}}]}


def test_chat_residue_only_reply_never_reaches_the_bubble(monkeypatch):
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())

    def fake_post(url, headers, payload):
        return DummyResponse(_residue_reply(url, headers, payload), url=url)

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    response = client.post('/ai/chat', json={
        'messages': [{'role': 'user', 'content': 'Explain pressure advance.'}],
        'apiKey': 'local', 'model': 'qwen3.5-4b',
        'apiUrl': 'http://localhost:1234/v1/chat/completions',
        'apiProvider': 'openai-compatible',
        'editTools': False,
    })

    assert response.status_code == 200
    body = response.json()
    # Pre-fix this returned the raw fragment: the opener-anchored cleanups
    # found nothing to strip and the `not had_tool_blocks` fallback handed
    # current_content straight back.
    assert 'parameter=' not in body['content']
    assert 'tool_call' not in body['content']
    assert body['content'] == ("I wasn't able to generate a response. "
                               "Please try rephrasing your question.")


def test_chat_staged_edit_with_lost_summary_names_the_change(monkeypatch):
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    calls = {'n': 0}
    tool_call = '```tool\n' + json.dumps({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'printer', 'key': 'max_velocity',
                      'value': '300'},
    }) + '\n```'

    def fake_post(url, headers, payload):
        calls['n'] += 1
        content = tool_call if calls['n'] == 1 else RESIDUE_TAIL
        return DummyResponse(
            {'choices': [{'message': {'content': content}}]}, url=url)

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    cfg = ('[printer]\nkinematics: cartesian\nmax_velocity: 200\n'
           'max_accel: 3000\n')
    response = client.post('/ai/chat', json={
        'messages': [{'role': 'user',
                      'content': 'In printer.cfg set max_velocity to 300.'}],
        'apiKey': 'k', 'model': 'm',
        'apiUrl': 'http://localhost:1234/v1/chat/completions',
        'apiProvider': 'openai-compatible',
        'toolProtocol': 'text',
        'contextFiles': {'printer.cfg': {'content': cfg}},
        'editTools': True, 'editSkill': True, 'autoApproveEdits': True,
        'requestId': 'residue-staged-1',
    })

    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'], 'setup: the edit must stage'
    assert 'staged 1 change to printer.cfg' in body['content']
    assert 'parameter=' not in body['content']


def test_chat_proxy_stops_when_client_disconnects_mid_tool_loop(monkeypatch):
    # Orphan guard (review follow-up 2026-11-14): the tool loop used to
    # keep running after the HTTP client vanished — a timed-out harness
    # request was observed looping 10+ simulate_macro turns for hours
    # (turn_cap is 50 on the edit arm), holding the single-slot local
    # router. With the disconnect check the loop must stop before the
    # next provider call.
    monkeypatch.setattr(ai_routes, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes, '_execute_tool_call',
                        lambda call: f"result for {call['name']}")

    calls = []

    def fake_post(url, headers, payload):
        calls.append(payload)
        return DummyResponse(
            {'choices': [{'message': {
                'content': None,
                'tool_calls': [{
                    'type': 'function',
                    'id': f'call_{len(calls)}',
                    'function': {'name': 'search_klipper_docs',
                                 'arguments': '{"query": "bed_mesh"}'},
                }],
            }}]},
            url=url,
        )

    monkeypatch.setattr(
        httpx, 'AsyncClient',
        lambda *args, **kwargs: FakeAsyncClient(post_handler=fake_post))

    class GoneRequest:
        async def is_disconnected(self):
            return True

    req = ai_routes.ChatRequest(
        messages=[{'role': 'user', 'content': 'hi'}],
        apiKey='openai-token',
        model='gpt-4o',
        apiUrl='https://api.openai.com/v1/chat/completions',
        apiProvider='chatgpt',
    )
    asyncio.run(ai_routes.chat_proxy(req, GoneRequest()))

    # The initial query runs, the tool executes once, then the guard sees
    # the client is gone and breaks — exactly one provider call, not 50.
    assert len(calls) == 1, f"loop kept querying a disconnected client: {len(calls)} calls"


def test_client_disconnected_helper_never_raises():
    class Boom:
        async def is_disconnected(self):
            raise RuntimeError('transport gone')

    class Yes:
        async def is_disconnected(self):
            return True

    class No:
        async def is_disconnected(self):
            return False

    assert asyncio.run(ai_routes._client_disconnected(Boom())) is False
    assert asyncio.run(ai_routes._client_disconnected(Yes())) is True
    assert asyncio.run(ai_routes._client_disconnected(No())) is False
