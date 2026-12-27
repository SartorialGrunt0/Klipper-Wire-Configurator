"""Tests for the AI chat routes (api.ai_routes).

The suite was rewritten after the LM Studio-specific MCP integration was
refactored into a native MCP server: it now covers the current provider
payload building, response extraction, and the native tool-calling loop.
The doc/config injection fallbacks and their env gates (KWC_AUTO_SEARCH,
KWC_CONFIG_FALLBACK) were deleted in the Phase-5 gate sweep (2026-09).
"""
import asyncio
import json
import os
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
    assert 'Prefer minimal targeted edits. Preserve unrelated settings, comments, and file structure' in ai_prompts.SYSTEM_PROMPT
    assert 'If a macro changes motion or extrusion state, preserve or restore it' in ai_prompts.SYSTEM_PROMPT
    assert 'If no safe grounded answer is possible, say what must be verified next instead of guessing.' in ai_prompts.SYSTEM_PROMPT


def test_system_prompt_no_prose_edit_protocol():
    # Phase-4 ratchet (2026-09-22): the prose fenced-cfg / mini-diff edit
    # protocol is retired. Edits go through config_edit/config_write + the
    # approval card; the system prompt must not advertise the old protocol.
    assert 'mini-diff' not in ai_prompts.SYSTEM_PROMPT
    assert '# file:' not in ai_prompts.SYSTEM_PROMPT
    assert 'BED_MESH_CALIBRATE ADAPTIVE=1' not in ai_prompts.SYSTEM_PROMPT


def test_system_prompt_mentions_tools_are_not_gcode_commands():
    assert 'G28' in ai_prompts.SYSTEM_PROMPT
    assert 'never invoke them as tool calls' in ai_prompts.SYSTEM_PROMPT


# ── _prepare_messages ───────────────────────────────────────────────────


def _blank_memory(monkeypatch):
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())


# ── _is_edit_request (drives the edit-prose nudge gate) ────────────────


def test_is_edit_request_positive():
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Modify my level_bed macro to call BED_MESH_CALIBRATE in adaptive'},
    ])
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'In printer.cfg change the [printer] max_accel to 12000'},
    ])
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Add a [bed_mesh] section to my config'},
    ])
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Delete the RESET_ACCEL macro'},
    ])


def test_is_edit_request_negative():
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'What does horizontal_move_z do?'},
    ])
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'What is the default value of pressure_advance?'},
    ])
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Help me set up my new printer from scratch'},
    ])


def test_is_edit_request_advice_questions_are_not_edits():
    # Review fix 2026-09-26: the widened verb set (increase/lower/...)
    # made advice questions classify as edit requests, arming the
    # edit-prose nudge + ack guard on pure Q&A. Interrogative shape
    # wins over verb+target.
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Should I increase max_accel to 5000?'},
    ])
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Is it safe to lower the nozzle temperature?'},
    ])
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Can you explain how the probe section works?'},
    ])
    # Polite requests addressed to the assistant ARE edit commands (the
    # exact phrasing shape of the product's multi-change repro flow).
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Can you change my max_accel to 3000'},
    ])
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Could you add a [bed_mesh] section please'},
    ])
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Would you lower the probe speed'},
    ])
    # Imperative commands with the same verbs must STILL be edits.
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Increase max_accel to 5000'},
    ])
    assert ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Lower the probe speed in [probe]'},
    ])


def test_is_edit_request_uses_latest_user_message():
    # The decision is based on the latest user message, not older context.
    assert not ai_prompts._is_edit_request([
        {'role': 'user', 'content': 'Change my max_accel'},
        {'role': 'assistant', 'content': 'Done.'},
        {'role': 'user', 'content': 'What is pressure advance?'},
    ])


def test_minimal_prompt_enabled_toggle(monkeypatch):
    monkeypatch.delenv('KWC_MINIMAL_PROMPT', raising=False)
    assert not ai_prompts._minimal_prompt_enabled()
    monkeypatch.setenv('KWC_MINIMAL_PROMPT', '1')
    assert ai_prompts._minimal_prompt_enabled()


def test_no_system_prompt_enabled_toggle(monkeypatch):
    monkeypatch.delenv('KWC_NO_SYSTEM', raising=False)
    assert not ai_prompts._no_system_prompt_enabled()
    monkeypatch.setenv('KWC_NO_SYSTEM', '1')
    assert ai_prompts._no_system_prompt_enabled()


def test_prepare_messages_no_system_sends_conversation_only(monkeypatch):
    # Experiment gate: no system content at all — just the conversation.
    monkeypatch.setenv('KWC_NO_SYSTEM', '1')
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

    msgs = ai_prompts._prepare_messages([{'role': 'user', 'content': 'hello'}])

    assert all(m['role'] != 'system' for m in msgs)
    assert len(msgs) == 1
    assert msgs[0]['content'] == 'hello'


def test_prepare_messages_minimal_prompt_sends_tools_only(monkeypatch):
    # Experiment gate: system message = tool list only, no SYSTEM_PROMPT,
    # no printer memory, no auto-fill, no task anchor.
    monkeypatch.setenv('KWC_MINIMAL_PROMPT', '1')
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

    msgs = ai_prompts._prepare_messages([{'role': 'user', 'content': 'hello'}])

    system_msgs = [m for m in msgs if m['role'] == 'system']
    assert len(system_msgs) == 1
    system = system_msgs[0]['content']
    assert ai_prompts.SYSTEM_PROMPT not in system
    assert 'Available Tools' in system
    assert 'read_user_config' in system
    assert 'Printer Memory' not in system
    assert 'Auto-Fill' not in system
    assert 'current task' not in system


def test_prepare_messages_starts_with_system_and_ends_with_task_anchor(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_prompts._prepare_messages([
        {'role': 'user', 'content': 'Explain pressure advance.'},
    ])
    assert prepared[0]['role'] == 'system'
    assert ai_prompts.SYSTEM_PROMPT in prepared[0]['content']
    assert '# Available Tools' in prepared[0]['content']
    assert prepared[-1]['role'] == 'system'
    assert 'latest (last) message' in prepared[-1]['content']
    # S3b/C: the conversation (and the blank-memory auto-fill seam) sit
    # between the head and the anchor; the anchor is still the last word.
    last_user = max(i for i, m in enumerate(prepared) if m['role'] == 'user')
    assert prepared[last_user] == {'role': 'user', 'content': 'Explain pressure advance.'}


def test_prepare_messages_includes_blank_memory_auto_fill(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_prompts._prepare_messages([{'role': 'user', 'content': 'hi'}])
    # S3b/C: the block rides the trailing seam, not the system head.
    assert 'Printer Memory Auto-Fill' not in prepared[0]['content']
    seam = [m for m in prepared if 'Printer Memory Auto-Fill' in str(m['content'])]
    assert len(seam) == 1
    assert 'printer-memory' in seam[0]['content']


def test_prepare_messages_drops_empty_messages(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_prompts._prepare_messages([
        {'role': 'user', 'content': '  '},
        {'role': 'user', 'content': 'Real question'},
    ])
    user_messages = [m for m in prepared if m['role'] == 'user']
    assert user_messages == [{'role': 'user', 'content': 'Real question'}]


def test_prepare_messages_keeps_custom_system_message(monkeypatch):
    _blank_memory(monkeypatch)
    prepared = ai_prompts._prepare_messages([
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
    without = ai_prompts._prepare_messages(conversation)
    empty = ai_prompts._prepare_messages(conversation, context_references=[])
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
    prepared = ai_prompts._prepare_messages(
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
    prepared = ai_prompts._prepare_messages(
        [{'role': 'user', 'content': 'hi'}],
        context_references=[_lines_reference()],
    )
    assert all('printer.cfg:120-122' not in str(m['content']) for m in prepared)


def _capture_chat_payload(monkeypatch, request_body):
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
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
    payload = ai_provider_payload._build_provider_payload(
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
    payload = ai_provider_payload._build_provider_payload(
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
    payload = ai_provider_payload._build_provider_payload(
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
    payload = ai_provider_payload._build_provider_payload(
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
    payload = ai_provider_payload._build_provider_payload(
        'chatgpt',
        [{'role': 'user', 'content': 'hi'}],
        'gpt-4o',
        tools=tools,
    )
    assert payload['tools'] == tools


def test_build_provider_payload_openai_honors_temperature():
    payload = ai_provider_payload._build_provider_payload(
        'chatgpt',
        [{'role': 'user', 'content': 'hi'}],
        'gpt-4o',
        temperature=0.7,
    )
    assert payload['temperature'] == 0.7
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_anthropic_includes_temperature_when_set():
    payload = ai_provider_payload._build_provider_payload(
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
    payload = ai_provider_payload._build_provider_payload(
        'anthropic',
        [{'role': 'user', 'content': 'hi'}],
        'claude-sonnet',
    )
    assert 'temperature' not in payload
    assert payload['max_tokens'] == 4096


def test_build_provider_payload_anthropic_flattens_tools():
    tools = [{'type': 'function', 'function': {'name': 'lookup', 'description': 'd', 'parameters': {}}}]
    payload = ai_provider_payload._build_provider_payload(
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

    content, data = asyncio.run(ai_provider_payload._query_provider(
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

    content, _ = asyncio.run(ai_provider_payload._query_provider(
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

    content, data = asyncio.run(ai_provider_payload._query_provider(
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
        asyncio.run(ai_provider_payload._query_provider(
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
        asyncio.run(ai_provider_payload._query_provider(
            FakeAsyncClient(post_handler=fake_post),
            'http://localhost:1234/v1/chat/completions',
            {},
            {},
            'chatgpt',
            stop_event=stop_event,
        ))


# ── _props_url_from_chat_url / extraction helpers ───────────────────────


def test_props_url_from_chat_url():
    assert ai_provider_payload._props_url_from_chat_url('http://localhost:1234/v1/chat/completions') == 'http://localhost:1234/props'
    assert ai_provider_payload._props_url_from_chat_url('https://api.openai.com/v1/chat/completions') == 'https://api.openai.com/props'
    assert ai_provider_payload._props_url_from_chat_url('') == ''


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
    assert ai_provider_payload._models_url_from_chat_url(
        'https://api.openai.com/v1/chat/completions'
    ) == 'https://api.openai.com/v1/models'
    assert ai_provider_payload._models_url_from_chat_url(
        'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'
    ) == 'https://generativelanguage.googleapis.com/v1beta/openai/models'
    assert ai_provider_payload._models_url_from_chat_url(
        'https://models.github.ai/inference/chat/completions'
    ) == 'https://models.github.ai/inference/models'
    # Anthropic's chat URL ends in /v1/messages.
    assert ai_provider_payload._models_url_from_chat_url(
        'https://api.anthropic.com/v1/messages'
    ) == 'https://api.anthropic.com/v1/models'
    # Local servers keep their base.
    assert ai_provider_payload._models_url_from_chat_url(
        'http://localhost:11434/v1/chat/completions'
    ) == 'http://localhost:11434/v1/models'
    # Blank / malformed URLs yield no models URL.
    assert ai_provider_payload._models_url_from_chat_url('') == ''
    assert ai_provider_payload._models_url_from_chat_url('not a url') == ''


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
    return ai_provider_payload._resolve_context_window(entry, model)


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
        tools = ai_provider_payload._resolve_native_tools(
            'openai-compatible', url, 'auto',
        )
        assert tools is not None, url
        assert {t['function']['name'] for t in tools} >= {'search_klipper_docs'}


def test_resolve_native_tools_force_native_for_local():
    # "native" unlocks local llama.cpp servers (gpt-oss needs native tools).
    tools = ai_provider_payload._resolve_native_tools(
        'openai-compatible', 'http://192.168.1.133:8080/v1/chat/completions', 'native',
    )
    assert tools is not None
    assert {t['function']['name'] for t in tools} >= {'search_klipper_docs'}


def test_resolve_native_tools_force_text_for_cloud():
    # "text" forces the text protocol even for cloud endpoints.
    assert ai_provider_payload._resolve_native_tools(
        'openai-compatible', 'https://api.deepseek.com/v1/chat/completions', 'text',
    ) is None


def test_tool_context_format_law_matches_protocol():
    # The ```tool format law is fuel for "I see you've shared the tool-call
    # instructions" ack bubbles — it must only appear when the text
    # protocol is actually in force. Native context states the machine
    # channel instead; the tool list itself is identical either way.
    native = ai_prompts._build_mcp_tool_context(native_mode=True)
    text = ai_prompts._build_mcp_tool_context(native_mode=False)
    assert '```tool' not in native
    assert 'never write tool calls as text' in native
    assert '```tool' in text  # fallback law intact for tool_protocol=text
    for name in ai_prompts._MCP_TOOL_SNIPPETS:
        # Protocol parity holds per GATE STATE: a registry-gated tool is
        # absent from BOTH surfaces until its skill loads (never advertised
        # on one arm only — that would be the drift this loop exists to catch).
        gated = name in ai_prompts.MACRO_GATED_TOOLS
        if gated:
            assert f"- {name}:" not in native and f"- {name}:" not in text
            armed_native = ai_prompts._build_mcp_tool_context(
                native_mode=True, macro_skill_active=True)
            armed_text = ai_prompts._build_mcp_tool_context(
                native_mode=False, macro_skill_active=True)
            assert f"- {name}:" in armed_native and f"- {name}:" in armed_text
        else:
            assert f"- {name}:" in native and f"- {name}:" in text


def test_extract_provider_content():
    assert ai_provider_payload._extract_provider_content('chatgpt', {'choices': [{'message': {'content': 'x'}}]}) == 'x'
    assert ai_provider_payload._extract_provider_content('anthropic', {'content': [{'text': 'y'}]}) == 'y'
    assert ai_provider_payload._extract_provider_content('chatgpt', {}) == ''


def test_extract_api_error_message():
    assert ai_provider_payload._extract_api_error_message({'error': {'message': 'boom'}}) == 'boom'
    assert ai_provider_payload._extract_api_error_message({'error': 'simple'}) == 'simple'
    assert ai_provider_payload._extract_api_error_message({'choices': []}) is None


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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    info = ai_provider_payload._extract_usage_info({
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
    info = ai_provider_payload._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {'completion_tokens': 10},
    })
    assert info['promptTokens'] is None


def test_extract_usage_info_none_without_usage():
    assert ai_provider_payload._extract_usage_info({'choices': [{'message': {'content': 'x'}}]}) is None
    assert ai_provider_payload._extract_usage_info({}) is None


def test_extract_usage_info_captures_cached_tokens():
    # C3 prefix-cache telemetry: llama.cpp and OpenAI report the cached
    # share of the prompt under usage.prompt_tokens_details.cached_tokens;
    # Anthropic reports it as usage.cache_read_input_tokens. Same field
    # either way — silent (None) when neither is present, never guessed.
    info = ai_provider_payload._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 5678,
            'completion_tokens': 10,
            'prompt_tokens_details': {'cached_tokens': 4321},
        },
    })
    assert info['cachedTokens'] == 4321

    anthropic = ai_provider_payload._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {'completion_tokens': 10, 'cache_read_input_tokens': 99},
    })
    assert anthropic['cachedTokens'] == 99

    absent = ai_provider_payload._extract_usage_info({
        'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 5, 'completion_tokens': 10},
    })
    assert absent['cachedTokens'] is None

    garbage = ai_provider_payload._extract_usage_info({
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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_provider_payload, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )
    max_turns = ai_chat_proxy.MAX_MCP_TOOL_TURNS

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_provider_payload, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )
    max_turns = ai_chat_proxy.MAX_MCP_TOOL_TURNS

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    executed = []

    def fake_exec(call):
        executed.append((call['name'],
                         json.dumps(call.get('arguments') or {}, sort_keys=True)))
        return f"result for {call['name']} #{len(executed)}"

    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', fake_exec)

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    executed = []

    def fake_exec(call):
        executed.append(call['name'])
        return f"result for {call['name']} #{len(executed)}"

    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', fake_exec)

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(
        ai_provider_payload, '_execute_tool_call',
        lambda call: f"result for {call['name']}",
    )
    max_turns = ai_chat_proxy.MAX_MCP_TOOL_TURNS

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
        assert p['max_tokens'] == ai_chat_proxy.EMPTY_REPROMPT_MAX_TOKENS == 4096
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
        assert p['max_tokens'] == ai_chat_proxy.EMPTY_REPROMPT_MAX_TOKENS == 4096
        assert any(
            m.get('role') == 'system' and 'Do not call any tools' in m.get('content', '')
            for m in p['messages']
        )


# ── Google Gemini thought-signature passthrough ─────────────────────────
# Gemini 3.5+ reasoning models attach extra_content.google.thought_signature
# to every tool call. The backend must preserve it when echoing the assistant
# message or Google rejects the follow-up with 400 "missing a thought_signature".


def test_extract_native_tool_calls_preserves_google_extra_content():
    calls = ai_provider_payload._extract_native_tool_calls('chatgpt', {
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
    calls = ai_provider_payload._extract_native_tool_calls('chatgpt', {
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
    messages = ai_provider_payload._build_native_tool_followup(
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
    messages = ai_provider_payload._build_native_tool_followup(
        'chatgpt',
        '',
        [{'name': 'search_klipper_docs', 'arguments': {'query': 'bed_mesh'}, 'id': 'call_1'}],
        ['result text'],
    )
    assert 'extra_content' not in messages[0]['tool_calls'][0]


def test_chat_proxy_native_tool_loop_preserves_google_thought_signature(monkeypatch):
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', lambda call: f"result for {call['name']}")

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
    record = ai_provider_payload._build_executed_tool_call(
        {'name': 'read_user_config', 'arguments': {'filename': 'printer.cfg'}},
        'x' * (ai_provider_payload.TOOL_CALL_OUTPUT_MAX_CHARS + 100),
    )
    assert record['name'] == 'read_user_config'
    assert record['output'].endswith('...[truncated]')
    assert record['outputTruncated'] is True
    assert len(record['output']) <= (
        ai_provider_payload.TOOL_CALL_OUTPUT_MAX_CHARS + len('...[truncated]')
    )


def test_build_executed_tool_call_bounds_long_arguments():
    big_args = {'filename': 'a' * (ai_provider_payload.TOOL_CALL_ARGS_MAX_CHARS + 50)}
    record = ai_provider_payload._build_executed_tool_call(
        {'name': 'validate_macro', 'arguments': big_args}, 'ok'
    )
    assert record['name'] == 'validate_macro'
    assert record['outputTruncated'] is False
    assert record['arguments'].endswith('...[truncated]')
    assert len(record['arguments']) <= (
        ai_provider_payload.TOOL_CALL_ARGS_MAX_CHARS + len('...[truncated]')
    )


def test_build_executed_tool_call_handles_non_json_arguments():
    record = ai_provider_payload._build_executed_tool_call(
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
    monkeypatch.setattr(ai_state_history, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_state_history, 'AI_STATE_FILE', tmp_path / 'state.json')
    monkeypatch.setattr(ai_state_history, 'AI_HISTORY_FILE', tmp_path / 'history.json')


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
    assert resp.json()['settings']['apiKey'] == ai_state_history.API_KEY_STORED_SENTINEL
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
        'settings': {'apiKey': ai_state_history.API_KEY_STORED_SENTINEL,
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
    assert entry['settings']['apiKey'] == ai_state_history.API_KEY_STORED_SENTINEL
    assert STORED_KEY not in resp.text


def test_resolve_api_key_precedence(monkeypatch, tmp_path):
    # The sentinel is a cross-language contract constant — pin the value.
    assert ai_state_history.API_KEY_STORED_SENTINEL == 'server' + '-' + 'stored'
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    # Explicit typed key wins.
    assert ai_provider_payload._resolve_api_key('sk-typed') == 'sk-typed'
    # Sentinel/empty fall through to the server-stored key WHEN the
    # call names the saved URL (key+URL are one pair, round-2).
    SAVED_URL = 'https://api.openai.com/v1/chat/completions'
    assert ai_provider_payload._resolve_api_key(
        ai_state_history.API_KEY_STORED_SENTINEL, SAVED_URL) == STORED_KEY
    assert ai_provider_payload._resolve_api_key('', SAVED_URL) == STORED_KEY
    assert ai_provider_payload._resolve_api_key(None, SAVED_URL) == STORED_KEY
    # Off-target URL: the stored key never rides along.
    assert ai_provider_payload._resolve_api_key('', 'https://evil.example/v1') == ''
    # Nothing stored -> empty string (the configured-check arms still fire).
    _fill_state_with_key(monkeypatch, tmp_path, '')
    assert ai_provider_payload._resolve_api_key('') == ''


def test_chat_route_uses_server_stored_key(monkeypatch, tmp_path):
    _fill_state_with_key(monkeypatch, tmp_path, STORED_KEY)
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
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
    monkeypatch.setattr(ai_state_history, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_state_history, 'AI_STATE_FILE', tmp_path / 'state.json')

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
    monkeypatch.setattr(ai_state_history, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_state_history, 'AI_HISTORY_FILE', tmp_path / 'history.json')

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
    monkeypatch.setattr(ai_state_history, 'AI_DATA_DIR', tmp_path)
    monkeypatch.setattr(ai_state_history, 'AI_STATE_FILE', tmp_path / 'state.json')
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
    assert ai_tool_parsing._strip_tool_residue(RESIDUE_TAIL) == ''
    assert ai_tool_parsing._strip_tool_residue('Done.\n\n</tool_call>') == 'Done.'
    assert ai_tool_parsing._strip_tool_residue(
        'Staged for review.\n\n<parameter=op>\ndelete_section\n</parameter>\n'
        '</function>\n</tool_call>') == 'Staged for review.'


def test_strip_tool_residue_keeps_macro_text_intact():
    macro = ('# file: printer.cfg\n[gcode_macro Level_Bed]\ngcode:\n'
             '    {% if printer.toolhead.position.z < 2 %}\n'
             '        G1 Z5 F600\n'
             '    {% endif %}\n')
    assert ai_tool_parsing._strip_tool_residue(macro) == macro.strip()
    # Only the '<name=' residue form is stripped; a documentation quote
    # written with a space must survive untouched.
    doc_quote = 'Klipper writes <parameter name="x">5</parameter> there.'
    assert ai_tool_parsing._strip_tool_residue(doc_quote) == doc_quote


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

    out = ai_tool_parsing._empty_content_fallback(session)
    assert 'staged 1 change to printer.cfg' in out
    assert 'rephrasing' not in out

    two_files = _FakeEditSession([
        {'file': 'printer.cfg', 'op': 'set_param'},
        {'file': 'macros.cfg', 'op': 'add_section'},
    ])
    assert 'staged 2 changes to printer.cfg, macros.cfg' in \
        ai_tool_parsing._empty_content_fallback(two_files)


def test_empty_content_fallback_plain_stub_without_staged_work():
    plain = ("I wasn't able to generate a response. "
             "Please try rephrasing your question.")
    assert ai_tool_parsing._empty_content_fallback(None) == plain
    assert ai_tool_parsing._empty_content_fallback(_FakeEditSession([])) == plain


def _residue_reply(url, headers, payload):
    return {'choices': [{'message': {'content': RESIDUE_TAIL}}]}


def test_chat_residue_only_reply_never_reaches_the_bubble(monkeypatch):
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())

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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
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
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call',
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
    asyncio.run(ai_chat_proxy.chat_proxy(req, GoneRequest()))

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

    assert asyncio.run(ai_chat_proxy._client_disconnected(Boom())) is False
    assert asyncio.run(ai_chat_proxy._client_disconnected(Yes())) is True
    assert asyncio.run(ai_chat_proxy._client_disconnected(No())) is False


# ════════════════════════════════════════════════════════════════════════
# Task 4.8 — chat_proxy loop control, skill gates, and helper coverage
# (folded in from the 2026-12-20 coverage plan; groups A/B/C).
# ════════════════════════════════════════════════════════════════════════

import mcp_server  # noqa: E402  (group C mirror tests patch its path attrs)
import api.ai_chat_proxy as ai_chat_proxy  # noqa: E402 (LF-B1 seam repoint)
import api.ai_prompts as ai_prompts  # noqa: E402 (LF-B1 seam repoint)
import api.ai_provider_payload as ai_provider_payload  # noqa: E402 (LF-B1 seam repoint)
import api.ai_state_history as ai_state_history  # noqa: E402 (LF-B1 seam repoint)
import api.ai_tool_parsing as ai_tool_parsing  # noqa: E402 (LF-B1 seam repoint)
import services.ai_context_overflow as ai_context_overflow  # noqa: E402 (LF-B1 seam repoint)


@pytest.fixture
def _t48_stubs(monkeypatch):
    """Determinism stubs for the route-level Task-4.8 tests.

    The probe stub is autouse via tests/conftest.py; these two keep the
    host's real config dirs and printer memory out of the picture so the
    loop/gate tests only see what they pass explicitly.
    """
    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', lambda: {})
    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())


# ── shared helpers ───────────────────────────────────────────────────

CLOUD = {'apiKey': 'sk-test',
         'apiUrl': 'https://api.openai.com/v1/chat/completions',
         'apiProvider': 'chatgpt'}


def _body(rid, **overrides):
    payload = {'messages': [{'role': 'user', 'content': 'hello there'}],
               'model': 'gpt-4o-mini', 'requestId': rid, 'toolProtocol': 'text'}
    payload.update(CLOUD)
    payload.update(overrides)
    return payload


def _fence(name='search_klipper_docs', args=None):
    call = {'name': name, 'arguments': {'query': 'q'} if args is None else args}
    return '```tool\n' + json.dumps(call) + '\n```'


def _script(monkeypatch, responses):
    """Script provider posts; returns the list capturing sent payloads.

    Items: str -> plain-content reply; dict -> raw JSON body; BaseException
    instance -> raised from post; callable(url, payload) -> custom (e.g. a
    fence reply); DummyResponse -> returned as-is."""
    captured = []

    def handler(url, headers, payload):
        captured.append(payload)
        idx = len(captured) - 1
        if idx >= len(responses):
            raise AssertionError(f'unexpected provider call #{idx + 1}')
        item = responses[idx]
        if callable(item):
            result = item(url, payload)
            if isinstance(result, str):
                return DummyResponse(
                    {'choices': [{'message': {'content': result}}]}, url=url)
            return result
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, DummyResponse):
            return DummyResponse(item._payload, status_code=item.status_code,
                                 url=url, text=item.text)
        if isinstance(item, dict):
            return DummyResponse(item, url=url)
        return DummyResponse({'choices': [{'message': {'content': item}}]}, url=url)

    _fake_http(monkeypatch, handler)
    return captured


def _recording_execute(monkeypatch):
    executed = []

    def _stub(call):
        executed.append(call['name'])
        return f"result for {call['name']}"

    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', _stub)
    return executed


# ── 1. stop raised inside the tool loop (loop-top check 5788 + 6857-6859) ──

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_stop_inside_tool_loop(monkeypatch):
    rid = 't48a-stop-1'
    _recording_execute(monkeypatch)

    def post1(url, payload):
        ev = ai_routes._chat_stop_events[rid]
        ev.set()
        return DummyResponse(
            {'choices': [{'message': {'content': _fence()}}]}, url=url)

    _script(monkeypatch, [post1])
    resp = client.post('/ai/chat', json=_body(rid, editTools=False))
    assert resp.status_code == 200
    assert resp.json() == {'stopped': True}
    # registry popped by chat_proxy's finally
    assert rid not in ai_routes._chat_stop_events


# ── 2. chat_stop route (663-674) ─────────────────────────────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_chat_stop_route():
    rid = 't48a-lookup'
    ev = asyncio.Event()
    ai_routes._chat_stop_events[rid] = ev
    try:
        resp = client.post('/ai/chat/stop', json={'requestId': rid})
        assert resp.status_code == 200
        assert resp.json() == {'stopped': True}
        assert ev.is_set()
        resp2 = client.post('/ai/chat/stop', json={'requestId': 't48a-unknown-id'})
        assert resp2.status_code == 200
        assert resp2.json() == {'stopped': False}
    finally:
        ai_routes._chat_stop_events.pop(rid, None)


# ── 3. chat_steer route (677-701) ────────────────────────────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_chat_steer_route():
    rid = 't48a-steer-route'
    try:
        # (a) whitespace-only message
        r = client.post('/ai/chat/steer', json={'requestId': rid, 'message': '   '})
        assert r.status_code == 200
        assert r.json() == {'accepted': False, 'reason': 'empty steer'}
        # (b) unknown requestId
        r = client.post('/ai/chat/steer',
                        json={'requestId': 't48a-not-in-flight', 'message': 'focus'})
        assert r.json() == {'accepted': False, 'reason': 'no in-flight request'}
        # (c) real in-flight event registered -> accepted + queued text
        ai_routes._chat_stop_events[rid] = asyncio.Event()
        r = client.post('/ai/chat/steer',
                        json={'requestId': rid, 'message': '  use the fan section  '})
        assert r.json() == {'accepted': True, 'queued': 1}
        assert ai_routes._chat_steers[rid] == ['use the fan section']
        # overlong message truncated to STEER_MAX_CHARS
        r = client.post('/ai/chat/steer',
                        json={'requestId': rid, 'message': 'x' * 2500})
        assert r.json() == {'accepted': True, 'queued': 2}
        assert ai_routes.STEER_MAX_CHARS == 2000
        assert len(ai_routes._chat_steers[rid][1]) == 2000
    finally:
        ai_routes._chat_stop_events.pop(rid, None)
        ai_routes._chat_steers.pop(rid, None)


# ── 4. mid-loop steer drain, read-only arm (5821-5873) ───────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_mid_loop_steer_drain(monkeypatch):
    rid = 't48a-steer-4'

    def post1(url, payload):
        ai_routes._chat_steers.setdefault(rid, []).append('actually use 3000 instead')
        return DummyResponse(
            {'choices': [{'message': {'content': _fence()}}]}, url=url)

    steer_reply = {'choices': [{'message': {'content': 'Understood.'}}],
                   'usage': {'prompt_tokens': 123, 'completion_tokens': 7}}
    calls = _script(monkeypatch, [post1, steer_reply])
    resp = client.post('/ai/chat', json=_body(rid, editTools=False))
    assert resp.status_code == 200
    body = resp.json()
    assert body['content'] == 'Understood.'
    assert body['steers'] == [{'turn': 1, 'text': 'actually use 3000 instead'}]
    assert body['mcpToolTurns'] == 0  # tool_turns reset by the steer
    assert body['toolCalls'] == []    # the dropped fence never executed
    # the steer query ships the steer as the next USER turn
    assert calls[1]['messages'][-1] == {
        'role': 'user', 'content': 'actually use 3000 instead'}
    assert any(e.get('context') == 'steer-1' for e in body['usage']['events'])
    assert rid not in ai_routes._chat_steers
    assert rid not in ai_routes._chat_stop_events


# ── 5. steer with edit session (5826, 5830) ──────────────────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_steer_with_edit_session(monkeypatch):
    rid = 't48a-steer-5'

    def post1(url, payload):
        ai_routes._chat_steers.setdefault(rid, []).append('actually use 3000 instead')
        return DummyResponse(
            {'choices': [{'message': {'content': _fence()}}]}, url=url)

    _script(monkeypatch, [post1, 'Understood.'])
    resp = client.post('/ai/chat', json=_body(
        rid, editTools=True,
        contextFiles={'printer.cfg': {'content': '[printer]\nmax_velocity: 200\n'}}))
    assert resp.status_code == 200  # apply_steer() ran without raising
    body = resp.json()
    assert body['content'] == 'Understood.'
    assert body['mcpToolTurns'] == 0


# ── 6. runaway ceiling break (5804-5811) ─────────────────────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_runaway_ceiling(monkeypatch):
    monkeypatch.setattr(ai_chat_proxy, 'MAX_TOOL_OPS_PER_REQUEST', 3)
    executed = _recording_execute(monkeypatch)
    rid = 't48a-ceiling-6'
    _script(monkeypatch, [
        lambda u, p: _fence(args={'query': 'q1'}),
        lambda u, p: _fence(args={'query': 'q2'}),
        lambda u, p: _fence(args={'query': 'q3'}),
        'Stopped.',
    ])
    resp = client.post('/ai/chat', json=_body(rid, editTools=False))
    assert resp.status_code == 200
    body = resp.json()
    assert executed == ['search_klipper_docs'] * 3
    assert body['mcpToolTurns'] == 3
    assert len(body['toolCalls']) == 3
    assert body['content'] == 'Stopped.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_tool_calls_in_one_response_capped_per_message(monkeypatch):
    """One response may DECLARE many tool calls at once (fenced batch or
    native parallel-call array). The per-message cap executes exactly
    MAX_TOOL_CALLS_PER_MESSAGE of them and abandons the overflow —
    without the slice, a single response executes an unbounded batch
    (integrity audit: the cap arm never ran in any test; default 10
    unpinned). WHICH calls survive is deliberately unpinned: all
    overflow victims share a tool name here, so no ordering assumption
    can false-red."""
    executed = _recording_execute(monkeypatch)
    rid = 't48a-msgcap'
    flood = '\n\n'.join(_fence(args={'query': f'q{i}'}) for i in range(11))
    _script(monkeypatch, [flood, 'Done.'])
    resp = client.post('/ai/chat', json=_body(rid, editTools=False))
    assert resp.status_code == 200
    body = resp.json()
    assert executed == ['search_klipper_docs'] * ai_chat_proxy.MAX_TOOL_CALLS_PER_MESSAGE, \
        'the cap overflow (11th declared call) must not execute'
    assert len(executed) == 10, \
        'the search-path cap constant drifted from 10 — reconcile the '\
        'edit-cap sibling (20) and functional_test_plan if intentional'
    assert len(body['toolCalls']) == 10


# ── 7. malformed fence re-prompt (5888-5925) ─────────────────────────

_MALFORMED = '```tool\n{"name": "search_klipper_docs", "arguments": \n'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_malformed_fence_reprompt(monkeypatch):
    rid = 't48a-malformed-7'
    calls = _script(monkeypatch, [_MALFORMED, 'Here you go.'])
    resp = client.post('/ai/chat', json=_body(rid, editTools=False))
    assert resp.status_code == 200
    assert len(calls) == 2
    body = resp.json()
    assert body['content'] == 'Here you go.'
    # the re-prompt is pure format feedback — the broken draft is never quoted
    assert calls[1]['messages'][-1]['role'] == 'user'
    assert calls[1]['messages'][-1]['content'] == ai_tool_parsing.MALFORMED_TOOL_FORMAT_FEEDBACK
    assert ai_tool_parsing.MALFORMED_TOOL_REPROMPT_LIMIT == 1


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_malformed_fence_edit_charge_waste(monkeypatch):
    rid = 't48a-malformed-7b'
    calls = _script(monkeypatch, [_MALFORMED, 'Here you go.'])
    resp = client.post('/ai/chat', json=_body(
        rid, editTools=True,
        contextFiles={'printer.cfg': {'content': '[printer]\nmax_velocity: 200\n'}}))
    assert resp.status_code == 200  # charge_waste() ran without raising
    assert len(calls) == 2
    assert resp.json()['content'] == 'Here you go.'


# ── 8. hallucinated-tool guard (6170-6184) ───────────────────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_hallucinated_tool_guard(monkeypatch):
    executed = _recording_execute(monkeypatch)
    rid = 't48a-halluc-8'
    content1 = ('Run BED_MESH_CALIBRATE to level the bed.\n\n'
                + _fence(name='BED_MESH_CALIBRATE', args={}))
    _script(monkeypatch, [content1, 'unreached'])
    resp = client.post('/ai/chat', json=_body(rid, editTools=False))
    assert resp.status_code == 200
    body = resp.json()
    assert body['content'] == 'Run BED_MESH_CALIBRATE to level the bed.'
    assert body['toolCalls'] == []
    assert executed == []


# ── 9. narration progress (6198-6209 + _emit_progress 5741-5756) ─────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_narration_progress(monkeypatch):
    _recording_execute(monkeypatch)
    rid = 't48a-narr-9'
    content1 = 'Checking the docs now.\n\n' + _fence()
    _script(monkeypatch, [content1, 'horizontal_move_z sets the Z hop.'])
    resp = client.post('/ai/chat', json=_body(rid))
    assert resp.status_code == 200
    body = resp.json()
    assert body['narrationTurns'] == [{
        'turn': 1,
        'narration': 'Checking the docs now.',
        'toolNames': ['search_klipper_docs'],
    }]
    assert body['mcpToolTurns'] == 1
    assert body['content'] == 'horizontal_move_z sets the Z hop.'


# ── 10. provider exception surfaces (6857-6890) ──────────────────────

@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_provider_timeout(monkeypatch):
    _script(monkeypatch, [httpx.TimeoutException('slow')])
    resp = client.post('/ai/chat', json=_body(None))
    assert resp.json() == {
        'error': 'API request timed out before the model finished responding.'}


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_provider_error_body(monkeypatch):
    _script(monkeypatch, [{'error': {'message': 'Rate limit reached'}}])
    resp = client.post('/ai/chat', json=_body(None))
    body = resp.json()
    assert body['error'] == 'API error: Rate limit reached'
    assert body['error'].startswith('API error:')


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_provider_overflow_error_body(monkeypatch):
    _script(monkeypatch, [
        {'error': {'message': 'context_length_exceeded: prompt too long'}}])
    resp = client.post('/ai/chat', json=_body(None))
    body = resp.json()
    assert body['errorCode'] == ai_context_overflow.CONTEXT_OVERFLOW_ERROR_CODE
    assert body['error'] == ai_context_overflow.CONTEXT_OVERFLOW_MESSAGE


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_provider_overflow_http_400(monkeypatch):
    _script(monkeypatch, [DummyResponse(
        {'error': 'err-x'}, status_code=400,
        text='maximum context length is 2048 tokens')])
    resp = client.post('/ai/chat', json=_body(None))
    body = resp.json()
    assert body['errorCode'] == ai_context_overflow.CONTEXT_OVERFLOW_ERROR_CODE
    assert body['error'] == ai_context_overflow.CONTEXT_OVERFLOW_MESSAGE


@pytest.mark.usefixtures('_t48_stubs')
def test_t48a_provider_connect_error(monkeypatch):
    _script(monkeypatch, [httpx.ConnectError('down')])
    resp = client.post('/ai/chat', json=_body(None))
    body = resp.json()
    assert body['error'].startswith('API request failed:')
    assert body['error'] != 'API request timed out before the model finished responding.'


# ── group B — skill gates, edit execution, answer guards ───────────────

PRINTER_CFG = '[printer]\nkinematics: cartesian\nmax_velocity: 200\nmax_accel: 3000\n'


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


def _fake_http(monkeypatch, post_handler):
    monkeypatch.setattr(httpx, 'AsyncClient',
                        lambda *args, **kwargs: FakeAsyncClient(post_handler=post_handler))


def fence(name, args):
    return '```tool\n' + json.dumps({'name': name, 'arguments': args}) + '\n```'


# ── local helpers (built on the preamble shapes) ──

def _payload_text(payload):
    return '\n'.join(str(m.get('content', '')) for m in payload.get('messages', []))


def _tool_names(payload):
    return [t.get('function', {}).get('name')
            for t in (payload.get('tools') or [])]


def _ok(resp):
    assert resp.status_code == 200, resp.text
    return resp.json()


def _native_tool_call_reply(name, args, next_plain):
    """Build reply #1 (native tool_call) / #2 (plain text) content dict."""
    first = {'content': None,
             'tool_calls': [{'type': 'function', 'id': 'c1',
                             'function': {'name': name,
                                          'arguments': json.dumps(args)}}]}
    return first, {'content': next_plain}


# ── tests ──

@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_load_skill_registry_arm_gated_unlock(monkeypatch):
    # 6263-6288: registry-driven load_skill unlocks the skill's gates_tools
    payloads = []

    def fake_post(url, headers, payload):
        payloads.append(payload)
        n = len(payloads)
        if n == 1:
            msg = {'content': None, 'tool_calls': [{
                'type': 'function', 'id': 'c1',
                'function': {'name': 'load_skill',
                             'arguments': json.dumps({'name': 'macro-authoring'})}}]}
        else:
            msg = {'content': 'Macro rules noted.'}
        return DummyResponse({'choices': [{'message': msg}]}, url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user', 'content': 'Review my T macro draft.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt', 'requestId': 't48b-01',
        'toolProtocol': 'native', 'editTools': True,
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
    }))
    assert len(payloads) == 2
    assert 'load_skill' in body['mcpToolNames']
    names1 = _tool_names(payloads[0])
    names2 = _tool_names(payloads[1])
    assert 'validate_macro' not in names1
    assert 'validate_macro' in names2
    assert 'simulate_macro' in names2
    assert body['content'] == 'Macro rules noted.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_load_skill_unknown_name(monkeypatch):
    # 6288-6289: unknown skill names answer with the registry list, no unlock
    payloads = []

    def fake_post(url, headers, payload):
        payloads.append(payload)
        n = len(payloads)
        if n == 1:
            msg = {'content': None, 'tool_calls': [{
                'type': 'function', 'id': 'c1',
                'function': {'name': 'load_skill',
                             'arguments': json.dumps({'name': 'not-a-skill'})}}]}
        else:
            msg = {'content': 'Understood.'}
        return DummyResponse({'choices': [{'message': msg}]}, url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user', 'content': 'Load a skill please.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt', 'requestId': 't48b-02',
        'toolProtocol': 'native', 'editTools': True,
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
    }))
    assert len(payloads) == 2
    tool_msgs = '\n'.join(str(m.get('content', ''))
                          for m in payloads[1]['messages']
                          if m.get('role') == 'tool')
    assert "Unknown skill 'not-a-skill'." in tool_msgs
    assert "'config-editing'" in tool_msgs
    assert body['content'] == 'Understood.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_load_skill_edit_arm_flip(monkeypatch):
    # 6243-6262: load_skill(config-editing) flips the write gate mid-request
    payloads = []

    def fake_post(url, headers, payload):
        payloads.append(payload)
        if len(payloads) in (1, 3):
            msg = {'content': None, 'tool_calls': [{
                'type': 'function', 'id': 'c1',
                'function': {'name': 'load_skill',
                             'arguments': json.dumps({'name': 'config-editing'})}}]}
        else:
            msg = {'content': 'Edit rules loaded.'}
        return DummyResponse({'choices': [{'message': msg}]}, url=url)

    _fake_http(monkeypatch, fake_post)
    base = {
        'messages': [{'role': 'user', 'content': 'Tweak my printer config.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
        'toolProtocol': 'native', 'editTools': True,
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
    }
    body = _ok(client.post('/ai/chat', json={**base, 'requestId': 't48b-03a'}))
    assert len(payloads) == 2
    assert 'config_edit' not in _tool_names(payloads[0])
    assert 'config_edit' in _tool_names(payloads[1])
    assert body['content'] == 'Edit rules loaded.'

    # Idempotence: already-active skill + re-load stays fine and advertised
    body2 = _ok(client.post('/ai/chat', json={
        **base, 'requestId': 't48b-03b',
        'loadedSkills': ['config-editing']}))
    assert len(payloads) == 4
    assert 'config_edit' in _tool_names(payloads[2])
    assert 'config_edit' in _tool_names(payloads[3])
    assert body2['content'] == 'Edit rules loaded.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_macro_gated_tool_kickback(monkeypatch):
    # 6290-6301: closed macro gate kicks validate_macro back, never executes
    payloads = []
    executed = []

    def spy_execute(tool_call):
        executed.append(tool_call.get('name'))
        return f"result for {tool_call.get('name')}"

    monkeypatch.setattr(ai_provider_payload, '_execute_tool_call', spy_execute)

    def fake_post(url, headers, payload):
        payloads.append(payload)
        if len(payloads) == 1:
            content = fence('validate_macro',
                            {'macro_text': '[gcode_macro T]\ngcode:\n  G1 X10\n'})
        else:
            content = 'Loading it now — thanks.'
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user', 'content': 'Check this macro for me.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt', 'requestId': 't48b-04',
        'toolProtocol': 'text', 'editTools': False,
    }))
    assert len(payloads) == 2
    assert 'validate_macro' not in executed
    result_msg = payloads[1]['messages'][-1]
    assert result_msg['role'] == 'user'
    assert 'not available yet' in result_msg['content']
    assert "load_skill(name='macro-authoring')" in result_msg['content']
    assert body['content'] == 'Loading it now — thanks.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_write_tool_blocked_while_gate_closed(monkeypatch):
    # 6305-6316: config_edit with the skill gate closed kicks back, 0 attempts
    payloads = []

    def fake_post(url, headers, payload):
        payloads.append(payload)
        if len(payloads) == 1:
            content = fence('config_edit', {'file': 'printer.cfg',
                                            'op': 'set_param',
                                            'section': 'printer',
                                            'key': 'max_velocity',
                                            'value': '300'})
        else:
            content = 'All set.'
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user',
                      'content': 'Set max_velocity to 300 in printer.cfg.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt', 'requestId': 't48b-05',
        'toolProtocol': 'text', 'editTools': True,
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
    }))
    assert len(payloads) == 2
    result_msg = payloads[1]['messages'][-1]
    assert 'not available yet' in result_msg['content']
    assert 'config-editing' in result_msg['content']
    assert body['editAttempts'] == 0
    assert body['pendingEdits'] is None


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_staged_edit_end_to_end(monkeypatch):
    # 6317-6340: gated-open write path stages the edit + publishes change set
    payloads = []
    tool_call = fence('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                      'section': 'printer',
                                      'key': 'max_velocity', 'value': '300'})

    def fake_post(url, headers, payload):
        payloads.append(payload)
        content = tool_call if len(payloads) == 1 else 'Done.'
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user',
                      'content': 'In printer.cfg set max_velocity to 300.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
        'toolProtocol': 'text',
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
        'editTools': True, 'editSkill': True, 'autoApproveEdits': True,
        'requestId': 't48b-06',
    }))
    assert len(payloads) == 2
    assert body['pendingEdits']
    assert 'printer.cfg' in json.dumps(body['pendingEdits'])
    assert body['changeSet']
    assert body['editAttempts'] == 1
    assert body['content'] == 'Done.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_edit_prose_nudge_via_inert_cfg_draft(monkeypatch):
    # 5934-6037: prose answer with an inert cfg draft gets EDIT_NUDGE_TEXT
    from services.ai_edit_tools import EDIT_NUDGE_TEXT
    payloads = []
    tool_call = fence('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                      'section': 'printer',
                                      'key': 'max_velocity', 'value': '300'})
    inert_cfg = ('Here is the fan block you will want:\n'
                 '```cfg\n[heater_fan extra]\nheater: extruder\n'
                 'pin: PA4\n```\n\n</tool_call>')

    def fake_post(url, headers, payload):
        payloads.append(payload)
        n = len(payloads)
        if n == 1:
            content = tool_call
        elif n == 2:
            content = inert_cfg
        else:
            content = 'All set.'
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user',
                      'content': 'In printer.cfg set max_velocity to 300.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
        'toolProtocol': 'text',
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
        'editTools': True, 'editSkill': True,
        'requestId': 't48b-07',
    }))
    assert len(payloads) == 3
    last = payloads[2]['messages'][-1]
    assert last['role'] == 'user'
    assert last['content'] == EDIT_NUDGE_TEXT
    # D-01 review witness: the edit-nudge assistant-history feed runs the
    # full strip chain — trailing </tool_call> residue must not be fed back.
    fed = [m for m in payloads[2]['messages'] if m['role'] == 'assistant']
    assert fed
    assert all('tool_call' not in str(m.get('content', '')) for m in fed)
    assert any('fan block' in str(m.get('content', '')) for m in fed)
    assert body['pendingEdits']
    assert body['content'] == 'All set.'


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_confab_guard_trace_truth_note(monkeypatch):
    # 6709, 6751-6757: every write failed -> trace-truth note closes content
    payloads = []
    tool_call = fence('config_edit', {'file': 'ghost.cfg', 'op': 'set_param',
                                      'section': 'printer',
                                      'key': 'max_velocity', 'value': '300'})
    prose = 'All done — the change is staged.'

    def fake_post(url, headers, payload):
        payloads.append(payload)
        content = tool_call if len(payloads) == 1 else prose
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user',
                      'content': 'Set max_velocity to 300 in ghost.cfg.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
        'toolProtocol': 'text',
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
        'editTools': True, 'editSkill': True,
        'requestId': 't48b-08',
    }))
    assert body['editAttempts'] >= 1
    assert body['pendingEdits'] is None
    assert body['content'].endswith(
        '*Note: no changes from this reply are staged for saving — '
        'every edit attempt failed validation, was declined, or timed out.*')
    assert len(payloads) == 5


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_ack_guard_continue_intent_reprompt(monkeypatch):
    # 6108-6162: continue-intent promise with no write gets ONE directive
    payloads = []

    def fake_post(url, headers, payload):
        payloads.append(payload)
        if len(payloads) == 1:
            content = "I'll apply that change to your config now."
        else:
            content = 'Set.'
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    _fake_http(monkeypatch, fake_post)
    body = _ok(client.post('/ai/chat', json={
        'messages': [{'role': 'user',
                      'content': 'Set max_accel to 4000 in printer.cfg.'}],
        'apiKey': 'sk-test', 'model': 'm',
        'apiUrl': 'https://api.openai.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
        'toolProtocol': 'text',
        'contextFiles': {'printer.cfg': {'content': PRINTER_CFG}},
        'editTools': True, 'editSkill': True,
        'requestId': 't48b-09',
    }))
    assert len(payloads) == 2
    assert body['usage']['ackReprompts'] == 1
    last = payloads[1]['messages'][-1]
    assert last['role'] == 'user'
    assert 'Execute the edit now' in last['content']


@pytest.mark.usefixtures('_t48_stubs')
def test_t48b_list_hardware_arms(monkeypatch):
    # 6341-6385: chat-layer list_hardware happy path and failure fallback
    import services.hardware_lookup as hw_mod
    payloads = []
    mcu_cfg = '[mcu]\ncanbus_uuid: abc\n'

    def run_request(request_id, post_handler):
        _fake_http(monkeypatch, post_handler)
        return _ok(client.post('/ai/chat', json={
            'messages': [{'role': 'user',
                          'content': 'What MCUs does this printer have?'}],
            'apiKey': 'sk-test', 'model': 'm',
            'apiUrl': 'https://api.openai.com/v1/chat/completions',
            'apiProvider': 'chatgpt', 'requestId': request_id,
            'toolProtocol': 'text', 'editTools': False,
            'contextFiles': {'b.cfg': {'content': mcu_cfg}},
        }))

    # (a) happy: real list_hardware over the contextFiles working state
    def fake_post_ok(url, headers, payload):
        payloads.append(payload)
        content = (fence('list_hardware', {'type': 'mcu'})
                   if len(payloads) == 1 else 'Noted.')
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    body = run_request('t48b-10a', fake_post_ok)
    assert len(payloads) == 2
    assert 'list_hardware' in body['mcpToolNames']
    result_msg = payloads[1]['messages'][-1]['content']
    assert '## [mcu]' in result_msg
    assert 'canbus_uuid: abc' in result_msg
    assert body['content'] == 'Noted.'

    # (b) failure: raising list_hardware degrades to the fallback notice
    def boom(files, hw_type):
        raise RuntimeError('kaboom')

    monkeypatch.setattr(hw_mod, 'list_hardware', boom)
    payloads.clear()

    def fake_post_fail(url, headers, payload):
        payloads.append(payload)
        content = (fence('list_hardware', {'type': 'mcu'})
                   if len(payloads) == 1 else 'Fallback noted.')
        return DummyResponse({'choices': [{'message': {'content': content}}]},
                             url=url)

    body2 = run_request('t48b-10b', fake_post_fail)
    assert len(payloads) == 2
    result_msg2 = payloads[1]['messages'][-1]['content']
    assert '\n\nlist_hardware failed' in result_msg2
    assert body2['content'] == 'Fallback noted.'


_LT = chr(60)  # '<' — avoids tool-call markup confusion inside test literals


def _tool_fence(body: str) -> str:
    return "```tool" + "\n" + body + "\n```"


def _seam(prepared: list[dict]) -> str:
    hits = [str(m.get("content", "")) for m in prepared
            if "Printer Memory Auto-Fill" in str(m.get("content", ""))]
    assert len(hits) == 1, "expected exactly one auto-fill seam message"
    return hits[0]


# ── group C — pure helpers: extraction, recovery, mirror, shape memory ─

# ── 1. _extract_tool_calls YAML-style format (2974-2992) ──────────────────

def test_t48c_extract_yaml_style_call_parses_key_value_lines():
    text = ("<|tool_call|>search_klipper_docs\n"
            "query: bed_mesh\n"
            "mode: auto\n")
    calls = ai_tool_parsing._extract_tool_calls(text)
    assert calls == [{"name": "search_klipper_docs",
                      "arguments": {"query": "bed_mesh", "mode": "auto"}}]


def test_t48c_extract_yaml_style_non_kv_line_stops_scan():
    # A non-key:value line right after the opener ends the scan BEFORE any
    # key:value pair is collected -> no arguments -> no call at all (2989-2991).
    text = ("<|tool_call|>search_klipper_docs\n"
            "plain prose line\n"
            "query: bed_mesh\n")
    assert ai_tool_parsing._extract_tool_calls(text) == []


# ── 2. seen-content dedupe (2896-2898, 3030-3032, 3049-3051, 3067-3072) ───

def test_t48c_dedupe_pythonic_template_call_once_per_format():
    s = ai_tool_parsing.TEMPLATE_SENTINEL
    tmpl = (_LT + "|tool_call|" + ">call:tool_call:search_klipper_docs{query: "
            + s + "bed_mesh" + s + "}")
    calls = ai_tool_parsing._extract_tool_calls(tmpl + "\n" + tmpl)
    assert calls == [{"name": "search_klipper_docs",
                      "arguments": {"query": "bed_mesh"}}]


def test_t48c_dedupe_identical_dsml_invokes_yields_one_call():
    op = _LT + "||DSML||"
    cl = _LT + "/||DSML||"
    dsml = (op + 'invoke name="search_klipper_docs">' + op
            + 'parameter name="query" string="true">bed_mesh' + cl
            + "parameter>" + cl + "invoke>")
    calls = ai_tool_parsing._extract_tool_calls(dsml + "\n" + dsml)
    assert calls == [{"name": "search_klipper_docs",
                      "arguments": {"query": "bed_mesh"}}]


def test_t48c_dedupe_identical_bare_xml_invokes_yields_one_call():
    xml = (_LT + "tool_calls>" + _LT + 'invoke name="search_example_configs">'
           + _LT + 'parameter name="query">PC2 PC3' + _LT + "/parameter>"
           + _LT + "/invoke>" + _LT + "/tool_calls>")
    calls = ai_tool_parsing._extract_tool_calls(xml + "\n" + xml)
    assert calls == [{"name": "search_example_configs",
                      "arguments": {"query": "PC2 PC3"}}]


def test_t48c_dedupe_identical_bracket_calls_yields_one_call():
    q = chr(39)
    brk = "[search_klipper_docs(query=" + q + "bed_mesh" + q + ")]"
    calls = ai_tool_parsing._extract_tool_calls(brk + "\n" + brk)
    assert calls == [{"name": "search_klipper_docs",
                      "arguments": {"query": "bed_mesh"}}]


# ── 3. _recover_fenced_tool_call failing-retry branches ───────────────────

def test_t48c_recover_smart_quoted_body_still_invalid_returns_none():
    # 3345-3349: normalization RUNS (smart quotes present) but the flipped
    # body is still invalid JSON (trailing comma) -> parsed None, fallthrough.
    body = ("{" + chr(0x201c) + "name" + chr(0x201d) + ": "
            + chr(0x201c) + "search_klipper_docs" + chr(0x201d) + ", "
            + chr(0x201c) + "arguments" + chr(0x201d) + ": {},}")
    assert ai_tool_parsing._recover_fenced_tool_call(body) is None
    assert ai_tool_parsing._extract_tool_calls(_tool_fence(body)) == []


def test_t48c_recover_single_quoted_body_quote_flip_fails_returns_none():
    # 3382-3386: gate passes (' present, " absent) but the flip produces
    # invalid JSON because a value carries an internal apostrophe.
    body = "{'name': 'search_klipper_docs', 'note': 'don't panic'}"
    assert ai_tool_parsing._recover_fenced_tool_call(body) is None
    assert ai_tool_parsing._extract_tool_calls(_tool_fence(body)) == []


def test_t48c_recover_inner_quote_escape_retry_still_unparsable_none():
    # 3404-3413: config_write + body arg gates pass, the scanner RETURNS a
    # string, but json.loads(strict=False) of it still fails.
    body = ('{"name": "config_write", "arguments": {"file": "led.cfg", '
            '"content": "SET_FAN "rpm": 255 ok"}}')
    escaped = ai_tool_parsing._escape_inner_quotes_json(body)
    assert escaped  # scanner produced a (non-None) candidate
    assert ai_tool_parsing._recover_fenced_tool_call(body) is None
    assert ai_tool_parsing._extract_tool_calls(_tool_fence(body)) == []


# ── 4. _mirror_user_config_files (5387-5417) ──────────────────────────────

def test_t48c_mirror_precedence_and_backup_skip(tmp_path, monkeypatch):
    sys_dir = tmp_path / "system"
    loc_dir = tmp_path / "local"
    (sys_dir / "sub").mkdir(parents=True)
    loc_dir.mkdir()
    (sys_dir / "shared.cfg").write_text("SYSTEM")
    (loc_dir / "shared.cfg").write_text("LOCAL")
    (loc_dir / "local_only.cfg").write_text("L2")
    (sys_dir / "sub" / "inc.cfg").write_text("INC")
    # Real SAVE_CONFIG backup name accepted by is_backup_config_file.
    (sys_dir / "printer-20250810_142619.cfg").write_text("BAK")
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: sys_dir)
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", loc_dir)
    files = ai_provider_payload._mirror_user_config_files()
    assert files == {
        "shared.cfg": {"content": "LOCAL"},  # imported dir wins — matches the read resolver
        "sub/inc.cfg": {"content": "INC"},    # subdir keyed by rel posix path
        "local_only.cfg": {"content": "L2"},
    }
    assert "printer-20250810_142619.cfg" not in files


def test_t48c_mirror_size_cap_skips_oversize_file(tmp_path, monkeypatch):
    scan = tmp_path / "scan"
    scan.mkdir()
    (scan / "big.cfg").write_text("A" * 20)
    (scan / "ok.cfg").write_text("small")
    monkeypatch.setattr(ai_provider_payload, "_MIRROR_MAX_FILE_BYTES", 10)
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: scan)
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", tmp_path / "none")
    assert ai_provider_payload._mirror_user_config_files() == {"ok.cfg": {"content": "small"}}


def test_t48c_mirror_budget_skipped_local_claims_name_from_lower_root(tmp_path, monkeypatch, caplog):
    """A local file skipped by the size budget still OWNS its rel path and
    basename: the system copy with the same name must not be armed, because
    the read resolver serves the local file (local-first). The budget skip
    is logged so a missing file is always explainable."""
    sys_dir = tmp_path / "system"
    loc_dir = tmp_path / "local"
    sys_dir.mkdir()
    loc_dir.mkdir()
    (loc_dir / "shared.cfg").write_text("LOCAL-OVER-BUDGET")
    (sys_dir / "shared.cfg").write_text("SYSTEM")
    monkeypatch.setattr(ai_provider_payload, "_MIRROR_MAX_FILE_BYTES", 10)
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: sys_dir)
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", loc_dir)
    with caplog.at_level("WARNING"):
        assert ai_provider_payload._mirror_user_config_files() == {}
    assert any("over budget cfg" in rec.message for rec in caplog.records)


def test_t48c_mirror_local_basename_blocks_lower_root_at_other_rel(tmp_path, monkeypatch):
    """The read resolver matches a basename ANYWHERE local-first, so local
    'sub/shared.cfg' owns the request name 'shared.cfg' too — the system
    root's 'shared.cfg' at a different rel path must not be armed under a
    name the resolver serves from local."""
    sys_dir = tmp_path / "system"
    loc_dir = tmp_path / "local"
    (loc_dir / "sub").mkdir(parents=True)
    sys_dir.mkdir()
    (loc_dir / "sub" / "shared.cfg").write_text("LOCAL-SUB")
    (sys_dir / "shared.cfg").write_text("SYSTEM")
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: sys_dir)
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", loc_dir)
    files = ai_provider_payload._mirror_user_config_files()
    assert files == {"sub/shared.cfg": {"content": "LOCAL-SUB"}}


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses mode bits")
def test_t48c_mirror_unreadable_cfg_file_skipped_sibling_survives(tmp_path, monkeypatch):
    scan = tmp_path / "scan"
    scan.mkdir()
    broken = scan / "broken.cfg"
    broken.write_text("B")
    broken.chmod(0)  # read_bytes fails -> OSError skip branch, sibling survives
    (scan / "good.cfg").write_text("G")
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: scan)
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", tmp_path / "none")
    try:
        assert ai_provider_payload._mirror_user_config_files() == {"good.cfg": {"content": "G"}}
    finally:
        broken.chmod(0o644)


def test_t48c_mirror_unreadable_scan_dir_oserror_branch(tmp_path, monkeypatch):
    good = tmp_path / "good"
    good.mkdir()
    (good / "ok.cfg").write_text("G")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "z.cfg").write_text("Z")
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: bad)
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", good)
    try:
        bad.chmod(0)
        # The unreadable dir yields nothing; the healthy dir's files land.
        assert ai_provider_payload._mirror_user_config_files() == {"ok.cfg": {"content": "G"}}
    finally:
        bad.chmod(0o755)  # restore so tmp cleanup works


# ── 5. _ensure_shape_memory_loaded (4346-4360) ────────────────────────────

def test_t48c_shape_memory_loads_valid_key_skips_bad_shape(tmp_path, monkeypatch):
    key_ok = "http://u" + chr(0) + "model"
    key_bad = "http://x" + chr(0) + "m2"
    assert "tail_user" in ai_provider_payload.PROVIDER_SHAPES
    f = tmp_path / "shapes.json"
    f.write_text(json.dumps({key_ok: "tail_user", key_bad: "bogus"}))
    monkeypatch.setattr(ai_provider_payload, "_shape_file_path", lambda: f)
    monkeypatch.setattr(ai_provider_payload, "_shape_memory_loaded", False)
    try:
        ai_provider_payload._ensure_shape_memory_loaded()
        assert ai_provider_payload._provider_shape_memory[("http://u", "model")] == "tail_user"
        assert ("http://x", "m2") not in ai_provider_payload._provider_shape_memory
    finally:
        ai_provider_payload._provider_shape_memory.pop(("http://u", "model"), None)


def test_t48c_shape_memory_skips_non_string_keys_and_unknown_shapes(monkeypatch):
    monkeypatch.setattr(ai_provider_payload, "_shape_file_path",
                        lambda: Path(chr(47) + "dev" + chr(47) + "null"))
    monkeypatch.setattr(ai_state_history, "_load_ai_json", lambda _p: {
        42: "tail_system",                      # non-string key -> skipped
        "u" + chr(0) + "m": "not_a_shape",      # shape not in PROVIDER_SHAPES
        "ok" + chr(0) + "m2": "merged",
    })
    monkeypatch.setattr(ai_provider_payload, "_shape_memory_loaded", False)
    try:
        ai_provider_payload._ensure_shape_memory_loaded()
        assert ("ok", "m2") in ai_provider_payload._provider_shape_memory
        assert ai_provider_payload._provider_shape_memory[("ok", "m2")] == "merged"
        assert all(k != 42 for k in ai_provider_payload._provider_shape_memory)
        assert ("u", "m") not in ai_provider_payload._provider_shape_memory
    finally:
        ai_provider_payload._provider_shape_memory.pop(("ok", "m2"), None)


def test_t48c_shape_memory_load_error_is_swallowed(tmp_path, monkeypatch):
    def boom(_p):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(ai_provider_payload, "_shape_file_path", lambda: tmp_path / "x.json")
    monkeypatch.setattr(ai_state_history, "_load_ai_json", boom)
    monkeypatch.setattr(ai_provider_payload, "_shape_memory_loaded", False)
    ai_provider_payload._ensure_shape_memory_loaded()  # must not raise
    assert ai_provider_payload._shape_memory_loaded is True
    assert ("http://u", "model") not in ai_provider_payload._provider_shape_memory


# ── 6. _prepare_messages fail-safe seams ──────────────────────────────────

def _t48c_env(monkeypatch):
    monkeypatch.setattr(ai_prompts, "load_printer_memory", lambda: PrinterMemory())
    monkeypatch.delenv("KWC_NO_SYSTEM", raising=False)
    monkeypatch.delenv("KWC_MINIMAL_PROMPT", raising=False)

_CFG = (
    "[printer]\nkinematics: cartesian\nmax_velocity: 300\n\n"
    "[stepper_x]\nposition_min: 0\nposition_max: 220\n\n"
    "[stepper_y]\nposition_min: 0\nposition_max: 220\n\n"
    "[stepper_z]\nposition_min: -5\nposition_max: 250\n\n"
    "[mcu]\nserial: /dev/serial/by-id/usb-Klipper_stm32f446xx_1A2B3C4D5E6F-if00\n"
)


def test_t48c_prepare_messages_derivation_seams_fail_safe_and_success(monkeypatch):
    # 1237-1242 / 1257-1259: each derivation raising degrades ONLY its own
    # line; the prompt still builds. Both raising -> neither line. Then the
    # unpatched success path with a real cartesian cfg shows both lines.
    def boom(_texts):
        raise RuntimeError("derivation exploded")
    ctx = {"printer.cfg": {"content": _CFG}}
    msgs = [{"role": "user", "content": "hi"}]
    real_facts = ai_prompts.derive_machine_facts
    real_inv = ai_prompts.derive_hardware_inventory

    _t48c_env(monkeypatch)
    monkeypatch.setattr(ai_prompts, "derive_machine_facts", boom)
    prepared = ai_prompts._prepare_messages(msgs, context_files=ctx)
    assert prepared and prepared[0]["role"] == "system"
    seam = _seam(prepared)
    assert "DERIVED MACHINE FACTS" not in seam
    assert "DERIVED HARDWARE INVENTORY" in seam

    monkeypatch.setattr(ai_prompts, "derive_machine_facts", real_facts)
    monkeypatch.setattr(ai_prompts, "derive_hardware_inventory", boom)
    prepared = ai_prompts._prepare_messages(msgs, context_files=ctx)
    seam = _seam(prepared)
    assert "DERIVED HARDWARE INVENTORY" not in seam
    assert "DERIVED MACHINE FACTS" in seam

    monkeypatch.setattr(ai_prompts, "derive_hardware_inventory", real_inv)
    prepared = ai_prompts._prepare_messages(msgs, context_files=ctx)
    seam = _seam(prepared)
    assert "DERIVED MACHINE FACTS" in seam
    assert "DERIVED HARDWARE INVENTORY" in seam


def test_t48c_prepare_messages_survives_ledger_render_raises(monkeypatch):
    # 1363-1365: ledger render raising must not kill the call.
    def boom(*_a, **_k):
        raise RuntimeError("ledger exploded")
    _t48c_env(monkeypatch)
    monkeypatch.setattr(ai_prompts, "_render_work_ledger", boom)
    prepared = ai_prompts._prepare_messages(
        [{"role": "user", "content": "hi"}],
        work_ledger=[{"turn": 1, "summary": "did a thing"}],
        work_ledger_current_turn=1)
    assert isinstance(prepared, list) and prepared


def test_t48c_prepare_messages_survives_observation_raises(monkeypatch):
    # 1377-1382: runtime-error observation raising must not kill the call.
    def boom(*_a, **_k):
        raise RuntimeError("observation exploded")
    _t48c_env(monkeypatch)
    monkeypatch.setattr(ai_prompts, "_runtime_error_observation", boom)
    prepared = ai_prompts._prepare_messages([{"role": "user", "content": "hi"}])
    assert isinstance(prepared, list) and prepared


def test_t48c_prepare_messages_empty_messages_env_arms(monkeypatch):
    # 1407: empty messages + no_system False -> exactly ONE system message.
    _t48c_env(monkeypatch)
    prepared = ai_prompts._prepare_messages([])
    assert len(prepared) == 1
    assert prepared[0]["role"] == "system"
    # no_system arm: [] (line 1407's empty list side).
    monkeypatch.setenv("KWC_NO_SYSTEM", "1")
    assert ai_prompts._prepare_messages([]) == []
    # minimal arm: the tools-only system message only.
    monkeypatch.delenv("KWC_NO_SYSTEM")
    monkeypatch.setenv("KWC_MINIMAL_PROMPT", "1")
    prepared = ai_prompts._prepare_messages([])
    assert len(prepared) == 1 and prepared[0]["role"] == "system"
    assert "Available Tools" in prepared[0]["content"]
    assert ai_prompts.SYSTEM_PROMPT not in prepared[0]["content"]


# ── 7. _extract_native_tool_calls (4171, 4188-4189, 4208-4209) ────────────

def test_t48c_native_anthropic_missing_content_list_returns_none():
    # 4171: provider data lacks the expected container -> early None.
    assert ai_provider_payload._extract_native_tool_calls("anthropic", {}) is None
    assert ai_provider_payload._extract_native_tool_calls(
        "anthropic", {"content": "not-a-list"}) is None


def test_t48c_native_skips_non_function_and_blank_name_calls():
    # 4188-4189 continue + blank-name guard -> nothing extracted -> None.
    data = {"choices": [{"message": {"tool_calls": [
        {"type": "thinking", "text": "hmm"},
        {"type": "function", "function": {"name": "", "arguments": "{}"}},
    ]}}]}
    assert ai_provider_payload._extract_native_tool_calls("openai-compatible", data) is None


def test_t48c_native_malformed_choices_envelope_returns_none():
    # 4208-4209: any raise inside the envelope walk is caught -> None.
    assert ai_provider_payload._extract_native_tool_calls("chatgpt", {"choices": []}) is None
    assert ai_provider_payload._extract_native_tool_calls(
        "chatgpt", {"choices": "not-a-list"}) is None
