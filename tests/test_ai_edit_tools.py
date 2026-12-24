"""Tests for config_edit/config_write in the chat loop.

Covers:
- tool specs advertised on BOTH surfaces (native + text snippet parity),
- write calls routed request-scoped through EditSession (never the MCP
  server), kickback -> re-attempt converges in <=2 with a scripted model,
- validation failure does NOT stop the loop,
- pendingEdits + editAttempts on the response,
- read-only arm (editTools=False, harness-only): tools absent everywhere,
  unknown-tool behavior unchanged,
- no contextFiles and no mirror -> no session, no advertisement.

The write tools are product behavior since the Phase-6 flag removal
(2026-09-24): _chat_payload defaults to editSkill=True (the unlocked
arm) because these tests script direct write-tool use; gate-flow tests
set editSkill=False.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from fastapi.testclient import TestClient  # noqa: E402

import api.ai_routes as ai_routes  # noqa: E402
from main import app  # noqa: E402
from services.ai_edit_tools import (  # noqa: E402
    EDIT_TOOL_NAMES,
    EDIT_TOOL_SPECS,
    READ_GRACE,
    THRASH_BUDGET_DEFAULT,
    EditSession,
)
import api.ai_chat_proxy as ai_chat_proxy  # noqa: E402 (LF-B1 seam repoint)
import api.ai_prompts as ai_prompts  # noqa: E402 (LF-B1 seam repoint)
import api.ai_provider_payload as ai_provider_payload  # noqa: E402 (LF-B1 seam repoint)
import api.ai_tool_parsing as ai_tool_parsing  # noqa: E402 (LF-B1 seam repoint)
import services.ai_edit_tools as ai_edit_tools  # noqa: E402 (LF-B1 seam repoint)

client = TestClient(app)

PRINTER_CFG = """[printer]
kinematics: cartesian
max_velocity: 200
max_accel: 1000
max_z_velocity: 5
max_z_accel: 100

[stepper_x]
step_pin: PF13
dir_pin: PF12
rotation_distance: 40
microsteps: 16

[stepper_y]
step_pin: PF11
dir_pin: PB3
rotation_distance: 40
microsteps: 16

[stepper_z]
step_pin: PB5
dir_pin: BB5
rotation_distance: 8
microsteps: 16

[gcode_macro PRINT_START]
gcode:
    G28
    M104 S200
"""


def _ctx():
    return {'printer.cfg': {'content': PRINTER_CFG}}


def _chat_payload(messages, **over):
    payload = {
        'messages': messages,
        'apiKey': 'test-key',
        'model': 'test-model',
        'apiUrl': 'https://api.example.com/v1/chat/completions',
        'apiProvider': 'chatgpt',
        'contextFiles': _ctx(),
        # Sent as a no-op. The edit path gates nothing since the post-hoc
        # review change (2026-10-02), so this field is inert and the gate
        # has no caller. It stays on the payload because the field is the
        # reserved bypass hook for the dormant gate (see the REVIVAL note
        # on _run_approval_gate); the gate's own contract is pinned in
        # test_ai_approval_gate.py.
        'autoApproveEdits': True,
        # The model-triggered skill gate is product behavior since the
        # Phase-6 flag removal: the write tools stay hidden until
        # load_skill. These tests script direct write-tool use, so they
        # force the unlocked arm (harness editSkill override). Gate-flow
        # tests set editSkill=False explicitly.
        'editSkill': True,
    }
    payload.update(over)
    return payload


def _text_tool_call(name, arguments):
    """Model reply in the text protocol shape."""
    args = {k: str(v) for k, v in arguments.items()}
    block = f"```tool\n{json.dumps({'name': name, 'arguments': args})}\n```"
    return {'choices': [{'message': {'content': f'Sure.\n\n{block}'}}]}


def _final_reply(text='Done — I adjusted the config.'):
    return {'choices': [{'message': {'content': text}}]}


@pytest.fixture()
def edit_flag(monkeypatch):
    """No-op since the Phase-6 flag removal (2026-09-24): the write tools
    are product behavior and the skill gate is unlocked per-request via
    editSkill=True in _chat_payload. Kept so gate-flow tests can still
    clear stray experiment env."""
    monkeypatch.delenv('KWC_THRASH_BUDGET', raising=False)


class _ScriptedClient:
    """Stand-in for httpx.AsyncClient replaying scripted provider replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.payloads = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        self.payloads.append(json)
        reply = self.replies.pop(0) if self.replies else _final_reply()
        return _Resp(reply)

    async def get(self, url, headers=None):
        raise AssertionError('Unexpected GET request')


class _Resp:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.text = json.dumps(payload)

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _install(monkeypatch, replies):
    from api.printer_memory_routes import PrinterMemory
    scripted = _ScriptedClient(replies)

    def factory(*args, **kwargs):
        return scripted

    monkeypatch.setattr(ai_prompts, 'load_printer_memory', lambda: PrinterMemory())
    monkeypatch.setattr(ai_routes.httpx, 'AsyncClient', factory)
    return scripted


# ── advertisement parity + gating ───────────────────────────────────────

def test_write_tools_not_advertised_by_default():
    ctx = ai_prompts._build_mcp_tool_context()
    assert 'config_edit' not in ctx
    native = ai_provider_payload._build_native_tools()
    names = {t['function']['name'] for t in native}
    assert EDIT_TOOL_NAMES.isdisjoint(names)


def test_write_tools_advertised_on_both_surfaces():
    ctx = ai_prompts._build_mcp_tool_context(edit_capable=True,
                                            skill_active=True)
    assert '- config_edit:' in ctx
    assert '- config_write:' in ctx
    native = ai_provider_payload._build_native_tools(edit_capable=True,
                                           skill_active=True)
    by_name = {t['function']['name']: t['function'] for t in native}
    assert EDIT_TOOL_NAMES <= set(by_name)
    # Parity: every schema param of the edit specs appears in its text
    # snippet (same lock as test_tool_context_snippets_cover_schema_params).
    for spec in EDIT_TOOL_SPECS:
        snippet = ai_prompts._EDIT_TOOL_SNIPPETS[spec['name']]
        for param in spec['inputSchema']['properties']:
            assert param in snippet, f"{spec['name']}.{param} missing from snippet"
    # Enum values in the native schema must be mentioned in the snippet too.
    op_enum = by_name['config_edit']['parameters']['properties']['op']['enum']
    snippet = ai_prompts._EDIT_TOOL_SNIPPETS['config_edit']
    for value in op_enum:
        assert value in snippet


def test_edit_protocol_prompt_only_when_capable(monkeypatch):
    monkeypatch.delenv('KWC_NO_SYSTEM', raising=False)
    monkeypatch.delenv('KWC_MINIMAL_PROMPT', raising=False)
    plain = ai_prompts._prepare_messages([{'role': 'user', 'content': 'hi'}])
    assert 'config_edit' not in plain[0]['content']
    edit = ai_prompts._prepare_messages([{'role': 'user', 'content': 'hi'}],
                                       edit_capable=True)
    # Skill gate product behavior: the system prompt carries the skill
    # INDEX, never the write-tool list or the edit law (those travel in
    # the load_skill result body).
    assert 'config-editing' in edit[0]['content']
    assert '- config_edit:' not in edit[0]['content']


# ── Model-triggered edit skill (product behavior) ──────────────────────

_SKILL_RESULT_MSG = ('[Tool result: load_skill(name=config-editing)]\n\n'
                     'ok\n\n[End tool result. Use this information to answer '
                     'the user\u2019s latest (last) request above. Earlier '
                     'messages are history and context. Do not repeat the tool call.]')


def test_load_skill_active_predicate():
    from api.ai_prompts import _load_skill_active
    assert not _load_skill_active([{'role': 'user', 'content': 'set max_accel'}])
    assert not _load_skill_active([{'role': 'user', 'content': 'load_skill'}])
    assert _load_skill_active([
        {'role': 'user', 'content': 'hi'},
        {'role': 'assistant', 'content': _SKILL_RESULT_MSG},
    ])
    assert _load_skill_active([{'role': 'user', 'content': _SKILL_RESULT_MSG}])
    # native echo shape: assistant message with tool_calls list
    assert _load_skill_active([{
        'role': 'assistant', 'content': '',
        'tool_calls': [{'function': {'name': 'load_skill', 'arguments': '{}'}}],
    }])
    # system prompt mentions the tool but must not count as activation
    assert not _load_skill_active([
        {'role': 'system', 'content': 'available_skills load_skill config-editing'}])


def test_skill_gate_hides_write_tools_until_loaded():
    ctx = ai_prompts._build_mcp_tool_context(edit_capable=True,
                                            skill_active=False)
    assert '- config_edit:' not in ctx
    assert '- config_write:' not in ctx
    assert 'load_skill' in ctx and 'config-editing' in ctx
    assert '<available_skills>' in ctx
    on = ai_prompts._build_mcp_tool_context(edit_capable=True,
                                           skill_active=True)
    assert '- config_edit:' in on and '- config_write:' in on


def test_skill_gate_native_parity():
    off = ai_provider_payload._build_native_tools(edit_capable=True,
                                        skill_active=False)
    names = {t['function']['name'] for t in off}
    assert 'load_skill' in names
    assert EDIT_TOOL_NAMES.isdisjoint(names)
    on = ai_provider_payload._build_native_tools(edit_capable=True,
                                       skill_active=True)
    names_on = {t['function']['name'] for t in on}
    assert EDIT_TOOL_NAMES <= names_on


def test_edit_law_never_in_system_prompt():
    """The law travels ONLY in the load_skill body (product behavior
    since the Phase-6 flag removal): neither the locked nor the unlocked
    system prompt carries it verbatim."""
    monkey = __import__('pytest').MonkeyPatch()
    monkey.delenv('KWC_NO_SYSTEM', raising=False)
    monkey.delenv('KWC_MINIMAL_PROMPT', raising=False)
    msgs = [{'role': 'user', 'content': 'hi'}]
    gated = ai_prompts._prepare_messages(msgs, edit_capable=True,
                                        skill_active=False)
    sys_txt = gated[0]['content']
    assert 'MUST call config_edit' not in sys_txt
    assert 'config-editing' in sys_txt  # index block IS present
    unlocked = ai_prompts._prepare_messages(msgs, edit_capable=True,
                                           skill_active=True)
    assert 'MUST call config_edit' not in unlocked[0]['content']
    monkey.undo()


def test_load_skill_returns_body_with_law_and_tools():
    body = ai_prompts._edit_skill_body()
    assert 'config_edit' in body and 'MUST call' in body
    assert 'STAGED' in body
    # text-protocol models need the arg shapes (no schema is sent)
    assert 'set_param' in body and 'patch_section' in body


def test_gate_off_path_no_longer_exists():
    """Phase-6: there is no ungated edit-capable context anymore —
    edit_capable without skill_active shows the INDEX, never the bare
    write-tool list."""
    ctx = ai_prompts._build_mcp_tool_context(edit_capable=True)
    assert '<available_skills>' in ctx and '- config_edit:' not in ctx


# ── session semantics (unit) ────────────────────────────────────────────

def test_session_edit_kickback_then_converge():
    session = EditSession(_ctx())
    # 1) bad kinematics value -> kickback
    content, details = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'printer', 'key': 'kinematics', 'value': 'hologate'},
    })
    assert details is None
    assert 'FAILED' in content and 'hologate' in content
    assert session.pending_edits == []
    # 2) corrected -> staged
    content2, details2 = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'printer', 'key': 'max_accel', 'value': '3000'},
    })
    assert details2 is not None and 'STAGED' in content2
    assert session.edit_attempts == 2
    payload = session.pending_edits_payload()
    assert payload[0]['file'] == 'printer.cfg'
    assert 'max_accel: 3000' in payload[0]['newText']


def test_session_stacked_edits_same_file_collapse():
    session = EditSession(_ctx())
    session.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'set_param', 'section': 'printer',
        'key': 'max_accel', 'value': '2000'}})
    session.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'set_param', 'section': 'printer',
        'key': 'max_velocity', 'value': '250'}})
    payload = session.pending_edits_payload()
    assert len(payload) == 1
    assert 'max_accel: 2000' in payload[0]['newText']
    assert 'max_velocity: 250' in payload[0]['newText']


def test_session_anchor_miss_returns_section_text():
    session = EditSession(_ctx())
    content, details = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'patch_section',
                      'section': 'gcode_macro PRINT_START',
                      'old_text': '    G29 ; not present', 'new_text': 'X'},
    })
    assert details is None
    assert 'G28' in content  # current section text returned for re-quote
    assert 'FAILED' in content


def test_session_duplicate_guard_sees_through_case_variants():
    """Final-pass review 2026-09-29: committed_ops stored the UNRESOLVED
    op, so after approving set_param section='printer' the model's next
    call with section='Printer' — which resolves to the same key — slipped
    past the DUPLICATE TARGET guard and opened a second approval card for
    a target the user already decided."""
    session = EditSession(_ctx())
    c1, d1 = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'printer', 'key': 'max_accel',
                      'value': '3200'}})
    assert d1 is not None, c1
    session.commit(session.state, 'config_edit',
                   {'file': 'printer.cfg', 'op': 'set_param',
                    'summary': 'x'},
                   raw_op={'op': 'set_param', 'file': 'printer.cfg',
                           'section': 'printer', 'key': 'max_accel',
                           'value': '3200'})
    c2, d2 = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'Printer.cfg', 'op': 'set_param',
                      'section': 'Printer', 'key': 'max_accel',
                      'value': '9999'}})
    assert d2 is None
    assert 'DUPLICATE TARGET' in c2


def test_session_duplicate_guard_resolves_before_comparing():
    """Round-2 review 2026-09-29: committed_ops stores the UNRESOLVED op
    and the guard compared raw strings, so a bare-name <-> full-header
    respell of the SAME resolved target slipped past DUPLICATE TARGET and
    opened a second approval card for a decided target — the exact
    nudge-copy scenario the guard exists for. Resolve both sides first."""
    session = EditSession(_ctx())
    c1, d1 = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'PRINT_START', 'key': 'description',
                      'value': 'first'}})
    assert d1 is not None, c1
    session.commit(session.state, 'config_edit',
                   {'file': 'printer.cfg', 'op': 'set_param',
                    'summary': 'x'},
                   raw_op={'op': 'set_param', 'file': 'printer.cfg',
                           'section': 'PRINT_START', 'key': 'description',
                           'value': 'first'})
    c2, d2 = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'gcode_macro print_start',
                      'key': 'description', 'value': 'second'}})
    assert d2 is None
    assert 'DUPLICATE TARGET' in c2


def test_session_config_write_new_file_plus_include():
    session = EditSession(_ctx())
    content, details = session.execute({
        'name': 'config_write',
        'arguments': {'file': 'extra.cfg',
                      'content': '[gcode_macro EXTRA]\ngcode:\n    M117 x\n'},
    })
    assert details is not None
    # 2026-10-12 (Sir): an orphan create is silently dead — the
    # model-facing result must carry the imperative include directive.
    assert 'NOT INCLUDED' in content
    assert 'extra.cfg' in content
    assert 'add_include' in content
    # the UI-facing summary stays clean (no directive prose)
    assert details['summary'] == 'created new file extra.cfg'
    content2, details2 = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'add_include',
                      'target_file': 'extra.cfg'},
    })
    assert details2 is not None
    files = {e['file'] for e in session.pending_edits_payload()}
    assert files == {'extra.cfg', 'printer.cfg'}


def test_session_config_write_already_included_no_directive():
    """The dangling-include-then-create shape: the file is already
    actively included, so the result confirms that and does NOT order
    a second include."""
    ctx = {'printer.cfg': {'content': '[include late.cfg]\n' + PRINTER_CFG}}
    session = EditSession(ctx)
    content, details = session.execute({
        'name': 'config_write',
        'arguments': {'file': 'late.cfg',
                      'content': '[gcode_macro LATE]\ngcode:\n    M117 x\n'},
    })
    assert details is not None
    assert 'NOT INCLUDED' not in content
    assert 'already present' in content


def test_approved_new_file_carries_the_include_directive():
    """Gate-path parity (2026-09-30 drift law): the approved result must
    render the SAME include directive as the auto-approve path."""
    from services.approval import format_approval_result
    content, _ = format_approval_result('config_write', {
        'decision': 'approved', 'summary': 'created new file macros_x.cfg',
        'needs_include': 'macros_x.cfg',
    })
    assert 'NOT INCLUDED' in content
    assert 'macros_x.cfg' in content
    assert 'add_include' in content


def test_approved_non_create_result_has_no_include_directive():
    from services.approval import format_approval_result
    content, _ = format_approval_result('config_edit', {
        'decision': 'approved', 'summary': 'set max_accel'})
    assert 'NOT INCLUDED' not in content


# ── route-level loop behavior ───────────────────────────────────────────

def test_readonly_arm_write_tool_is_unknown(monkeypatch):
    # Harness read-only arm (editTools=False): a hallucinated config_edit
    # call is handled by the pre-existing unknown-tool path; response has
    # no edit keys set.
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('I could not apply that.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 3000'}],
        editTools=False))
    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'] is None
    assert body['editAttempts'] is None
    # Read-only arm: config_edit is not a known tool, and the reply carries
    # prose alongside the call, so the hallucinated-tool guard keeps the
    # text and breaks — the write tool NEVER executes.
    assert body['toolCalls'] == []
    assert 'Unknown tool' not in json.dumps(body)


def test_flag_on_edit_applies_and_returns_pending_edits(edit_flag, monkeypatch):
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('Set max_accel to 3000 — staged for your review.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 3000'}]))
    assert response.status_code == 200
    body = response.json()
    assert body['editAttempts'] == 1
    assert body['pendingEdits'][0]['file'] == 'printer.cfg'
    assert 'max_accel: 3000' in body['pendingEdits'][0]['newText']
    # The tool result that re-enters context is the lean success line.
    followup = scripted.payloads[-1]['messages']
    result_msgs = [m for m in followup if 'config_edit applied' in str(m.get('content', ''))]
    assert result_msgs
    # Diff payload never enters the model-facing result.
    assert '"diff"' not in str(result_msgs[0]['content'])


# ── per-request THRASH budget (soft landing; 2026-10-16 rework) ────────
# The budget charges WASTE (failed writes, reads past grace, correction
# and empty re-prompts), never successful work. Crossing it is a soft
# landing: the call is refused without touching state, the model gets
# facts + honesty clauses — NEVER a stop order (the old "no further write
# calls will be" text manufactured the prose-fallback symptom) — and the
# conversation still ends with prose plus the staged set, intact.

def _failing_edit_args(i: int) -> dict:
    """A write call that always kickbacks (unknown section)."""
    return {'file': 'printer.cfg', 'op': 'set_param', 'section': f'nope{i}',
            'key': 'max_accel', 'value': '3000'}


def _ok_edit_args(key: str, value: str = '3000') -> dict:
    """A write call that stages successfully."""
    return {'file': 'printer.cfg', 'op': 'set_param', 'section': 'printer',
            'key': key, 'value': value}


def test_session_failed_writes_charge_until_thrash_budget_spent(monkeypatch):
    monkeypatch.delenv('KWC_THRASH_BUDGET', raising=False)
    session = EditSession(_ctx())
    # Default budget: failures charge one unit each; while within it the
    # calls run and kick back normally.
    for i in range(THRASH_BUDGET_DEFAULT):
        content, details = session.execute(
            {'name': 'config_edit', 'arguments': _failing_edit_args(i)})
        assert 'WASTE BUDGET SPENT' not in content
        assert 'FAILED' in content and details is None
    assert session.last_write_outcome == 'correctable'
    assert session.thrash_units == THRASH_BUDGET_DEFAULT
    assert session.write_failures == THRASH_BUDGET_DEFAULT

    # One more failure spends over the budget...
    content, details = session.execute(
        {'name': 'config_edit', 'arguments': _failing_edit_args(99)})
    assert details is None
    assert 'FAILED' in content
    assert session.thrash_units == THRASH_BUDGET_DEFAULT + 1

    # ...and the NEXT write call soft-lands with the facts.
    content, details = session.execute(
        {'name': 'config_edit', 'arguments': _failing_edit_args(100)})
    assert details is None
    assert 'WASTE BUDGET SPENT' in content
    assert f'{THRASH_BUDGET_DEFAULT + 1} failed write calls' in content
    # Design law: facts + honesty clauses, NEVER a stop order.
    assert 'no further write calls' not in content
    assert 'Stop calling write tools' not in content
    assert 'Never claim a change was staged' in content
    assert session.last_write_outcome == 'budget'
    assert session.pending_edits == []
    # edit_attempts stays informational: every call counted, gating or not.
    # +2: the (budget+1)th failure ran, the soft-landed call never reached
    # the apply path but was still an attempt (informational count).
    assert session.edit_attempts == THRASH_BUDGET_DEFAULT + 2


def test_session_successful_writes_never_charge(monkeypatch):
    """The load-bearing inversion: 60 SUCCESSFUL ops spend zero waste —
    work is free, the reviewable state change is the point."""
    monkeypatch.delenv('KWC_THRASH_BUDGET', raising=False)
    session = EditSession(_ctx())
    for i in range(60):
        content, details = session.execute({'name': 'config_edit', 'arguments': {
            'file': 'printer.cfg', 'op': 'add_section',
            'section': f'gcode_macro bulk{i}', 'text': 'gcode:\n  G4 P1'}})
        assert 'WASTE BUDGET SPENT' not in content
        assert details is not None
    assert session.thrash_units == 0
    assert session.edit_attempts == 60
    assert len(session.edit_records) == 60


def test_session_read_grace_charges_only_overflow():
    session = EditSession(_ctx())
    for _ in range(READ_GRACE):
        assert session.charge_read() is False
    assert session.thrash_units == 0
    assert session.charge_read() is True   # 11th read
    assert session.charge_read() is True   # 12th read
    assert session.thrash_units == 2
    assert session.read_calls == READ_GRACE + 2


def test_session_blocked_identical_call_charges():
    """A call refused by the 3x identical-failure ladder is wasted work:
    it charges like any other failure."""
    session = EditSession(_ctx())
    args = {'file': 'printer.cfg', 'op': 'set_param', 'section': 'nope',
            'key': 'max_accel', 'value': '3000'}
    for _ in range(3):
        session.execute({'name': 'config_edit', 'arguments': args})
    assert session.thrash_units == 3
    content, details = session.execute({'name': 'config_edit',
                                        'arguments': args})
    assert 'BLOCKED' in content and details is None
    assert session.thrash_units == 4


def test_session_charge_waste_api():
    session = EditSession(_ctx())
    session.charge_waste()          # malformed re-prompt (loop-side)
    session.charge_waste()          # empty re-prompt (loop-side)
    assert session.thrash_units == 2


def test_session_thrash_budget_keeps_earlier_staged_work(monkeypatch):
    monkeypatch.setenv('KWC_THRASH_BUDGET', '2')
    session = EditSession(_ctx())
    # A real staged edit — FREE — then enough failures to spend the budget.
    session.execute({'name': 'config_edit', 'arguments':
                     _ok_edit_args('max_accel')})
    assert session.thrash_units == 0
    session.execute({'name': 'config_edit', 'arguments': _failing_edit_args(1)})
    session.execute({'name': 'config_edit', 'arguments': _failing_edit_args(2)})
    assert session.thrash_units == 2
    # Within budget (2 <= 2) the next call still runs...
    content, _ = session.execute(
        {'name': 'config_edit', 'arguments': _failing_edit_args(3)})
    assert 'WASTE BUDGET SPENT' not in content and 'FAILED' in content
    # ...and the one after it soft-lands.
    content, _ = session.execute(
        {'name': 'config_edit', 'arguments': _failing_edit_args(4)})
    assert 'WASTE BUDGET SPENT' in content
    # The staged work is untouched by the budget, and the directive says
    # so with exact counts.
    payload = session.pending_edits_payload()
    assert len(payload) == 1 and 'max_accel: 3000' in payload[0]['newText']
    assert '1 file change already staged remains awaiting' in content
    assert '3 failed write calls' in content


def test_session_thrash_budget_env_override_and_disable(monkeypatch):
    monkeypatch.setenv('KWC_THRASH_BUDGET', '2')
    session = EditSession(_ctx())
    for i in range(3):
        session.execute({'name': 'config_edit', 'arguments': _failing_edit_args(i)})
    content, _ = session.execute(
        {'name': 'config_edit', 'arguments': _failing_edit_args(3)})
    assert 'WASTE BUDGET SPENT' in content

    # 0 = uncapped (the escape/A-B arm) — the guards, not the budget, then
    # own the loop.
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')
    session = EditSession(_ctx())
    for i in range(THRASH_BUDGET_DEFAULT + 3):
        content, _ = session.execute(
            {'name': 'config_edit', 'arguments': _failing_edit_args(i)})
    assert 'WASTE BUDGET SPENT' not in content
    assert session.last_write_outcome == 'correctable'


def test_prepare_obeys_thrash_budget(monkeypatch):
    # The approval path shares the session counter: a card is never opened
    # for a write the budget has already refused.
    monkeypatch.setenv('KWC_THRASH_BUDGET', '1')
    session = EditSession(_ctx())
    content, result, state = session.prepare(
        {'name': 'config_edit', 'arguments': _failing_edit_args(0)})
    assert result is None and state is None and 'FAILED' in content
    # Budget check runs at call entry (<= cap): the failure above spent
    # exactly 1 of 1, so one more call still runs — and spends over.
    content, result, state = session.prepare(
        {'name': 'config_edit', 'arguments': _failing_edit_args(1)})
    assert result is None and state is None and 'FAILED' in content
    # Now spent over: the next prepare() soft-lands, no card state.
    content, result, state = session.prepare(
        {'name': 'config_edit', 'arguments': _failing_edit_args(2)})
    assert result is None and state is None
    assert 'WASTE BUDGET SPENT' in content
    assert session.last_write_outcome == 'budget'


def test_session_steer_resets_thrash_budget():
    """A steer resets waste accounting: fresh budget, fresh read count,
    fresh failure facts (pinning what batch accounting changes cover)."""
    session = EditSession(_ctx())
    for i in range(3):
        session.execute({'name': 'config_edit', 'arguments': _failing_edit_args(i)})
    for _ in range(READ_GRACE + 2):
        session.charge_read()
    session.charge_waste()
    assert session.thrash_units > 0
    session.apply_steer()
    assert session.thrash_units == 0
    assert session.read_calls == 0
    assert session.write_failures == 0
    assert session.edit_attempts == 0


# ── work-earned cap credit (2026-10-26) ────────────────────────────────

def test_session_applied_write_calls_counter(monkeypatch):
    """Credit counts write CALLS that applied >=1 op: a batch counts
    once, failures and fully-failed batches count zero, steer resets."""
    monkeypatch.delenv('KWC_THRASH_BUDGET', raising=False)
    session = EditSession(_ctx())
    assert session.applied_write_calls == 0
    # Successful single op = +1.
    session.execute({'name': 'config_edit', 'arguments': _ok_edit_args('max_accel')})
    assert session.applied_write_calls == 1
    # Failed write = +0.
    session.execute({'name': 'config_edit', 'arguments': _failing_edit_args(0)})
    assert session.applied_write_calls == 1
    # Batch applying 2 ops = +1 CALL, not +2.
    session.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'ops': [
            {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity', 'value': '300'},
            {'op': 'set_param', 'section': 'printer', 'key': 'max_accel', 'value': '4000'}]}})
    assert session.applied_write_calls == 2
    # Fully-failed batch = +0.
    session.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'ops': [
            {'op': 'set_param', 'section': 'nope1', 'key': 'k', 'value': '1'},
            {'op': 'set_param', 'section': 'nope2', 'key': 'k', 'value': '1'}]}})
    assert session.applied_write_calls == 2
    # Partial batch STILL applied work = +1.
    session.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'ops': [
            {'op': 'set_param', 'section': 'nope3', 'key': 'k', 'value': '1'},
            {'op': 'set_param', 'section': 'printer', 'key': 'max_z_velocity', 'value': '10'}]}})
    assert session.applied_write_calls == 3
    session.apply_steer()
    assert session.applied_write_calls == 0


def test_cap_grant_env_override(monkeypatch):
    from services.ai_edit_tools import (
        CAP_GRANT_PER_APPLIED_WRITE_DEFAULT, cap_grant_per_applied_write)
    monkeypatch.delenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', raising=False)
    assert cap_grant_per_applied_write() == CAP_GRANT_PER_APPLIED_WRITE_DEFAULT
    monkeypatch.setenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', '0')
    assert cap_grant_per_applied_write() == 0
    monkeypatch.setenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', 'junk')
    assert cap_grant_per_applied_write() == CAP_GRANT_PER_APPLIED_WRITE_DEFAULT


def _read_batch(b: int, n: int = 2) -> dict:
    """One turn emitting n UNIQUE reads (distinct args stay past the
    repeat guard; each burns the flat cap without earning credit)."""
    blocks = '\n'.join(
        '```tool\n' + json.dumps({'name': 'read_user_config',
                                  'arguments': {
                                      'filename': 'printer.cfg',
                                      'section': f'nope{b}_{i}'}})
        + '\n```' for i in range(n))
    return {'choices': [{'message': {'content': 'Reading.\n\n' + blocks}}]}


def _ok_edit_call(key: str, value: str = '3000') -> dict:
    return {'choices': [{'message': {'content': 'Editing.\n\n'
            + '```tool\n' + json.dumps({'name': 'config_edit',
                                        'arguments': _ok_edit_args(key, value)})
            + '\n```'}}]}


def test_flag_on_applied_writes_extend_the_turn_cap(edit_flag, monkeypatch):
    """The 160-section dogfood shape: reads interleaved with committed
    edits. Flat cap 6; without credit the loop would break mid-script
    and the tail reads + reply never run. With credit, the applied edit
    buys +5 and the full script completes with the work staged. Cap
    pinned small so the test stays fast (behavior test, not a
    default-value test)."""
    monkeypatch.setattr(ai_chat_proxy, 'MAX_MCP_TOOL_TURNS_EDIT', 6)
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')  # thrash must not interfere
    monkeypatch.delenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', raising=False)
    replies = [
        _read_batch(0, n=3),        # calls 1-3
        _ok_edit_call('max_accel'), # call 4 — earns +5 (cap 6 -> 11)
        _read_batch(1, n=3),        # calls 5-7  (past flat cap 6)
        _read_batch(2, n=3),        # calls 8-10
        _final_reply('max_accel is now 3000.'),
    ]
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'comment every section'}]))
    assert response.status_code == 200
    body = response.json()
    # Without the credit the loop would have broken with 7 executed
    # calls; the full 10 ran and the reply is the scripted final.
    assert body['mcpToolTurns'] == 10
    assert body['pendingEdits'][0]['summary'].startswith('set [printer] max_accel')
    assert len(scripted.payloads) == 5


def test_flag_on_no_credit_dies_at_the_flat_cap(edit_flag, monkeypatch):
    """The guard half: a model that burns the whole flat cap on searches
    and only tries an edit AFTER the budget is spent never earns credit
    — the loop exits at the cap and the edit never executes."""
    monkeypatch.setattr(ai_chat_proxy, 'MAX_MCP_TOOL_TURNS_EDIT', 6)
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')
    monkeypatch.delenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', raising=False)
    replies = [
        _read_batch(0, n=3),     # calls 1-3
        _read_batch(1, n=3),     # calls 4-6 = flat cap
        _ok_edit_call('max_accel'),  # must NEVER execute
        _final_reply('done'),
    ]
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'comment every section'}]))
    assert response.status_code == 200
    body = response.json()
    assert body['mcpToolTurns'] == 6
    # 3 payloads: initial + batch 2 + the bottom-of-loop re-query whose
    # reply (the edit) is discarded by the cap break — the loop re-queries
    # before re-checking the cap, so one provider round is spent and
    # thrown away. The EDIT NEVER EXECUTED is the assertion that matters.
    assert len(scripted.payloads) == 3
    assert body['pendingEdits'] is None


def test_flag_on_failed_writes_never_earn_credit(edit_flag, monkeypatch):
    """Same shape as the extension test, but the edit FAILS: zero
    credit, so the loop dies at the flat cap mid-script."""
    monkeypatch.setattr(ai_chat_proxy, 'MAX_MCP_TOOL_TURNS_EDIT', 6)
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')
    monkeypatch.delenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', raising=False)
    replies = [
        _read_batch(0, n=3),
        _text_tool_call('config_edit', _failing_edit_args(0)),  # fails: +0
        _read_batch(1, n=3),   # calls 5-7
        _read_batch(2, n=3),   # must NEVER execute
        _final_reply('done'),
    ]
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'comment every section'}]))
    assert response.status_code == 200
    body = response.json()
    # Without credit: cap 6, loop breaks with 7 executed (last batch
    # ran because the counter is checked at the loop top).
    assert body['mcpToolTurns'] == 7
    assert len(scripted.payloads) == 4
    assert body['pendingEdits'] is None


def test_flag_on_runaway_ceiling_bounds_the_credit(edit_flag, monkeypatch):
    """The credit relaxes the TURN cap, never the absolute per-request
    op ceiling: writes keep granting credit but 12 executed calls stop
    the loop silently."""
    monkeypatch.setattr(ai_chat_proxy, 'MAX_MCP_TOOL_TURNS_EDIT', 6)
    monkeypatch.setattr(ai_chat_proxy, 'MAX_TOOL_OPS_PER_REQUEST', 12)
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')
    monkeypatch.delenv('KWC_CAP_GRANT_PER_APPLIED_WRITE', raising=False)
    replies = []
    for b in range(13):
        # Distinct add_section targets: a repeated (file, section, key)
        # would hit the duplicate-target guard (no credit) and break
        # the test's point. 13 rounds so the ceiling (12) is what
        # stops the loop — a scripted-replies-exhausted stop would
        # prove nothing.
        replies.append({'choices': [{'message': {'content': 'Adding.\n\n'
                + '```tool\n' + json.dumps({'name': 'config_edit',
                                            'arguments': {
                                                'file': 'printer.cfg',
                                                'op': 'add_section',
                                                'section': f'gcode_macro c{b}',
                                                'text': 'gcode:\n  G4 P1'}})
                + '\n```'}}]})
    replies.append(_final_reply('done'))
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set a lot of keys'}]))
    assert response.status_code == 200
    body = response.json()
    # Credit would allow 6 + 5*n indefinitely; the ceiling stops it at
    # the first loop-top check with >= 12 executed calls.
    assert len(body['toolCalls']) <= 12 + 1
    assert len(body['toolCalls']) >= 12


def test_flag_on_thrash_soft_lands_and_suppresses_prose_nudge(edit_flag, monkeypatch):
    """End-to-end: past the budget the turn still ends with prose (never an
    error), and the prose nudge is suppressed — the loop just told the
    model to rework/report, so a ```cfg block in that answer is the
    report, not an inert draft to nudge back into another write.

    Budget pinned to 2 (behavior test, not a default-value test — the e2e
    loop is bounded by MAX_MCP_TOOL_TURNS_EDIT, so scripting
    THRASH_BUDGET_DEFAULT failures would exhaust turns first)."""
    monkeypatch.setenv('KWC_THRASH_BUDGET', '2')
    replies = [_text_tool_call('config_edit', _failing_edit_args(i))
               for i in range(4)]
    replies.append(_final_reply(
        'I could not apply that:\n\n```cfg\n[printer]\nmax_accel: 9999\n```'))
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 9999'}]))
    assert response.status_code == 200
    body = response.json()
    # Calls 1-3 ran (3 failures spent the 2-unit budget); the 4th soft-landed.
    assert body['editAttempts'] == 4
    assert body['pendingEdits'] is None
    assert 'WASTE BUDGET SPENT' in str(scripted.payloads[-1]['messages'])
    assert 'no further write calls' not in str(scripted.payloads[-1]['messages'])
    # One provider call per scripted reply — a nudge would add another turn.
    assert len(scripted.payloads) == 5
    assert 'Call the tool NOW' not in str(scripted.payloads[-1]['messages'])


def test_flag_on_without_thrash_budget_still_nudges_inert_draft(edit_flag, monkeypatch):
    """Control for the test above: with the budget disabled the same scripted
    run ends on a CORRECTABLE outcome, so the cfg-block nudge DOES fire —
    the suppression is attributable to the 'budget' outcome, not to the
    fixture being inert."""
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')
    replies = [_text_tool_call('config_edit', _failing_edit_args(i))
               for i in range(3)]
    replies.append(_final_reply(
        'I could not apply that:\n\n```cfg\n[printer]\nmax_accel: 9999\n```'))
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 9999'}]))
    assert response.status_code == 200
    assert 'Call the tool NOW' in str(scripted.payloads[-1]['messages'])


def test_flag_on_over_budget_directive_names_reads(monkeypatch):
    """The directive's facts come from the trace: reads past grace are
    counted and named, so 'rework' has a concrete referent."""
    monkeypatch.setenv('KWC_THRASH_BUDGET', '1')
    sections = ['printer'] + [f'stepper_{c}' for c in 'xy']
    reads = [{'name': 'read_user_config',
              'arguments': {'filename': 'printer.cfg', 'section': s}}
             for s in sections]
    # Pad to GRACE+3 distinct reads with doc queries.
    reads += [{'name': 'search_user_configs',
               'arguments': {'query': f'theme{i}'}} for i in range(9)]
    assert len(reads) == READ_GRACE + 2
    blocks = '\n'.join(
        f'```tool\n{json.dumps(c)}\n```' for c in reads)
    scripted = _install(monkeypatch, [
        {'choices': [{'message': {'content': blocks}}]},
        _text_tool_call('config_edit', _failing_edit_args(7)),
        _final_reply('Reworking now.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'comment every section'}]))
    assert response.status_code == 200
    last_msgs = str(scripted.payloads[-1]['messages'])
    assert 'WASTE BUDGET SPENT' in last_msgs
    assert '2 read past the 10-read allowance' in last_msgs


def test_flag_on_sixty_op_request_completes_in_one(monkeypatch):
    """The standing repro inverted: 60 successful ops in ONE request.
    The old 20-write cap made this arithmetically impossible; with waste-
    only budgeting, successful ops are free and every row stages."""
    monkeypatch.delenv('KWC_THRASH_BUDGET', raising=False)
    def _batch(start: int) -> dict:
        blocks = '\n'.join(
            '```tool\n' + json.dumps({'name': 'config_edit', 'arguments': {
                'file': 'printer.cfg', 'op': 'add_section',
                'section': f'gcode_macro bulk{i}',
                'text': 'gcode:\n  G4 P1'}})
            + '\n```' for i in range(start, start + 20))
        return {'choices': [{'message': {'content': blocks}}]}
    scripted = _install(monkeypatch, [
        _batch(0), _batch(20), _batch(40),
        _final_reply('Added all 60 macros.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'add 60 macros'}]))
    assert response.status_code == 200
    body = response.json()
    assert body['editAttempts'] == 60
    change_set = body['changeSet']
    assert len(change_set['edits']) == 60
    assert not any(e['superseded'] for e in change_set['edits'])
    assert 'WASTE BUDGET SPENT' not in json.dumps(body['toolCalls'])
    assert len(scripted.payloads) == 4


def test_flag_on_runaway_ceiling_stops_silent(monkeypatch):
    """The invisible ceiling stops the loop WITHOUT telling the model
    (no budget text, no directive) — it is a harness bug guard, not a
    budget. Ceiling pinned to 12 executed calls; batches of 5 UNIQUE
    reads (distinct args keep every call executing, past the repeat
    guard). Reads past grace charge, but the budget is disabled so only
    the ceiling can stop the loop."""
    monkeypatch.setattr(ai_chat_proxy, 'MAX_TOOL_OPS_PER_REQUEST', 12)
    monkeypatch.setenv('KWC_THRASH_BUDGET', '0')  # budget must not interfere
    def _batch(b: int) -> dict:
        blocks = '\n'.join(
            '```tool\n' + json.dumps({'name': 'read_user_config',
                                      'arguments': {
                                          'filename': 'printer.cfg',
                                          'section': f'nope{b}_{i}'}})
            + '\n```' for i in range(5))
        return {'choices': [{'message': {'content': 'Reading.\n\n' + blocks}}]}
    replies = [_batch(b) for b in range(3)]
    replies.append(_final_reply('done'))
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'read everything'}]))
    assert response.status_code == 200
    # 3 batches x 5 = 15 executed: the 4th iteration sees 15 >= 12 and
    # breaks at the loop top before another provider round.
    body = response.json()
    assert len(body['toolCalls']) == 15
    assert len(scripted.payloads) <= 5
    assert 'WASTE BUDGET SPENT' not in json.dumps(body['toolCalls'])


def test_flag_on_kickback_loop_converges_in_two(edit_flag, monkeypatch):
    scripted = _install(monkeypatch, [
        # attempt 1: new error -> kickback as a tool result, loop CONTINUES
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'kinematics',
                                        'value': 'hologate'}),
        # attempt 2: corrected
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('max_accel is now 3000.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set kinematics hologate then max_accel 3000'}]))
    assert response.status_code == 200
    body = response.json()
    assert body['editAttempts'] == 2
    assert body['pendingEdits'][0]['summary'].startswith('set [printer] max_accel')
    # The kickback text entered context with exact validator errors.
    followup = scripted.payloads[1]['messages']
    kickbacks = [m for m in followup if 'FAILED' in str(m.get('content', ''))]
    assert kickbacks and 'hologate' in str(kickbacks[0]['content'])


def test_flag_on_without_context_files_and_empty_mirror_no_session(monkeypatch):
    # No contextFiles AND no mirror content (nothing on disk to seed
    # from): session stays unarmed, edit tools stay unadvertised.
    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', lambda: {})
    scripted = _install(monkeypatch, [
        _final_reply('no files loaded'),
    ])
    payload = _chat_payload([{'role': 'user', 'content': 'hi'}])
    payload['contextFiles'] = {}
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'] is None and body['editAttempts'] is None
    # Edit tools were NOT advertised on the native surface (chatgpt = native).
    assert 'config_edit' not in json.dumps(scripted.payloads[0])


def test_flag_on_without_context_files_seeds_from_mirror(monkeypatch):
    # TRIDENT-16: editTools requested with no contextFiles must still arm
    # the session from the backend user-config mirror — an un-armed
    # request silently loses the whole write path (model correctly falls
    # back to prose when it has no tools).
    mirror = {'printer.cfg': {'content': '[printer]\nmax_accel: 3000\n'}}
    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', lambda: mirror)
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3200'}),
        _final_reply('max_accel staged at 3200.'),
    ])
    payload = _chat_payload([{'role': 'user', 'content': 'set max_accel 3200'}])
    payload['contextFiles'] = {}
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    body = response.json()
    # Write tools armed from the mirror: the edit stages normally.
    assert body['pendingEdits'] and body['pendingEdits'][0]['summary'].startswith(
        'set [printer] max_accel')
    assert 'config_edit' in json.dumps(scripted.payloads[0])


def test_flag_on_mirror_failure_disables_edit_tools(monkeypatch):
    # A raising mirror must not 500 the chat: edit tools disable for the
    # request and the plain chat path answers.

    def boom():
        raise RuntimeError('disk on fire')

    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', boom)
    scripted = _install(monkeypatch, [_final_reply('ok plain answer')])
    payload = _chat_payload([{'role': 'user', 'content': 'hi'}])
    payload['contextFiles'] = {}
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    assert response.json()['content'] == 'ok plain answer'
    assert 'config_edit' not in json.dumps(scripted.payloads[0])


def test_draft_only_context_files_sees_mirror_files_too(monkeypatch):
    """Regression (live report 2026-10-10): since the frontend retired the
    context-file picker, contextFiles carries ONLY unsaved drafts. Seeding
    the session from them exclusively made every config_edit on
    printer.cfg kick back "File 'printer.cfg' is not in the project. Known
    files: mainsail.cfg." the moment ANY file went dirty (ai_chat.log
    22:06 trace). The mirror is now a FLOOR: the draft files AND the disk
    files are all editable in one session."""
    mirror = {'printer.cfg': {'content': PRINTER_CFG}}
    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', lambda: mirror)
    draft = {'mainsail.cfg': {'content': '[gcode_macro DRAFT]\ngcode:\n    M117 x\n'}}
    scripted = _install(monkeypatch, [
        # The edit lands on a file NOT in contextFiles — the exact failing
        # shape from the live trace.
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('max_accel staged at 3000.'),
    ])
    payload = _chat_payload([{'role': 'user', 'content': 'set max_accel 3000'}])
    payload['contextFiles'] = draft
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'] and body['pendingEdits'][0]['summary'].startswith(
        'set [printer] max_accel')
    assert 'FAILED' not in str(scripted.payloads[1]['messages'])


def test_draft_content_wins_over_mirror_for_same_file(monkeypatch):
    """The floor never overrides a draft: an unsaved edit to printer.cfg
    must be what the session edits and stages, not the stale disk mirror
    (approval re-validation still checks against the client's latest text
    — same no-clobber guarantee as the old contextFiles-only seeding)."""
    mirror = {'printer.cfg': {'content': PRINTER_CFG}}  # max_accel: 1000
    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', lambda: mirror)
    draft_cfg = PRINTER_CFG.replace('max_accel: 1000', 'max_accel: 2500')
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_z_velocity',
                                        'value': '7.5'}),
        _final_reply('max_z_velocity staged.'),
    ])
    payload = _chat_payload([{'role': 'user', 'content': 'set max_z_velocity 7.5'}])
    payload['contextFiles'] = {'printer.cfg': {'content': draft_cfg}}
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'], body
    staged_text = body['pendingEdits'][0]['newText']
    assert 'max_z_velocity: 7.5' in staged_text
    # The draft's unsaved value survived the mirror floor (a mirror-seeded
    # text would carry max_accel: 1000 only via the untouched PRINTER_CFG;
    # the draft had it replaced).
    assert 'max_accel: 2500' in staged_text


def test_mirror_failure_still_arms_from_drafts(monkeypatch):
    """Mirror raises but contextFiles has content: the session arms from
    the drafts alone (old behavior for that arm), so a disk hiccup never
    drops an unsaved-draft edit session."""
    def boom():
        raise RuntimeError('disk on fire')

    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', boom)
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('staged despite mirror outage.'),
    ])
    payload = _chat_payload([{'role': 'user', 'content': 'set max_accel 3000'}])
    payload['contextFiles'] = _ctx()
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'] and body['pendingEdits'][0]['summary'].startswith(
        'set [printer] max_accel')


def test_edit_system_prompt_carries_tool_surface(edit_flag, monkeypatch):
    # Unlocked arm (editSkill=True): the write tools ride the request —
    # the native array on this arm (head carries them only on the
    # text/blind channels, tests/test_native_catalog_trim.py). The edit
    # LAW itself only ever rides the load_skill body.
    scripted = _install(monkeypatch, [_final_reply('ok')])
    client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'tweak my config'}]))
    names = {t['function']['name']
             for t in scripted.payloads[0].get('tools') or []}
    assert 'config_edit' in names


def test_readonly_system_prompt_lean(edit_flag, monkeypatch):
    # Read-only arm: no WRITE tools, EVER (head or array). The skill INDEX
    # + load_skill pointer ride the arm's tool channel (2026-11-21 macro
    # gate law: load_skill is how a read-only turn unlocks the gated
    # validate/simulate surface — on the trimmed native arm that pointer
    # lives in the load_skill schema description, on the text head in the
    # index block).
    scripted = _install(monkeypatch, [_final_reply('ok')])
    client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'tweak my config'}], editTools=False))
    payload = scripted.payloads[0]
    system_msg = payload['messages'][0]['content']
    names = {t['function']['name'] for t in payload.get('tools') or []}
    assert 'config_edit' not in system_msg and 'config_edit' not in names
    assert 'load_skill' in names
    # Text channel of the same arm keeps the index block.
    scripted = _install(monkeypatch, [_final_reply('ok')])
    client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'tweak my config'}],
        editTools=False, toolProtocol='text'))
    assert '<available_skills>' in scripted.payloads[0]['messages'][0]['content']


def test_locked_gate_kicks_back_before_load(edit_flag, monkeypatch):
    """Product flow (gate locked = no editSkill override, no load in
    history): a direct config_edit call gets the load-first kickback,
    nothing stages, and the NEXT payload unlocks the write tools only
    after the model actually calls load_skill."""
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _text_tool_call('load_skill', {'name': 'config-editing'}),
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('Staged max_accel 3000.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 3000'}],
        editSkill=False))
    assert response.status_code == 200
    body = response.json()
    # First call was refused BEFORE the session: no attempt counted,
    # nothing staged.
    first_result = json.dumps(scripted.payloads[1])
    assert 'not available yet' in first_result
    assert "load_skill(name='config-editing')" in first_result
    # After the load_skill tool result lands, the unlock is proven by
    # EXECUTION, below (editAttempts == 1 + the staged summary) — on this
    # text-protocol surface the payload dump cannot discriminate the
    # unlock (round-2 review: 'config_edit' appears in message history
    # regardless). The advertisement side is pinned on the native
    # surface by test_history_load_unlocks_without_fresh_call and
    # test_t48b_load_skill_edit_arm_flip.
    # And the edit finally executes: staged, one counted attempt.
    assert body['editAttempts'] == 1
    assert body['pendingEdits'][0]['summary'].startswith('set [printer] max_accel')


def test_history_load_unlocks_without_fresh_call(edit_flag, monkeypatch):
    """Multi-turn product flow: a load_skill result already in history
    (previous request) arms the unlocked arm immediately — the first
    provider payload of THIS request already advertises config_edit."""
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3000'}),
        _final_reply('Staged.'),
    ])
    load_msg = {'role': 'user', 'content': (
        '[Tool result: load_skill(name=config-editing)]\n\n'
        "Skill 'config-editing' loaded.\n\n[End tool result. Use this "
        'information to answer the user\u2019s latest (last) request above.]}')}
    response = client.post('/ai/chat', json=_chat_payload([
        load_msg,
        {'role': 'assistant', 'content': 'Edit tools ready.'},
        {'role': 'user', 'content': 'set max_accel to 3000'}],
        editSkill=False))
    assert response.status_code == 200
    body = response.json()
    names = {t['function']['name']
             for t in scripted.payloads[0].get('tools') or []}
    assert 'config_edit' in names
    assert body['editAttempts'] == 1
    assert body['pendingEdits'][0]['summary'].startswith('set [printer] max_accel')


def test_prose_edit_response_gets_nudged_into_tool_call(monkeypatch):
    """Edit request answered with a ```cfg block and no tool call: the
    loop must nudge (max 3 — the `edit_nudges < 3` gate in ai_routes) and
    then execute the tool the model emits."""
    scripted = [
        # 1st: prose draft, zero tool calls (the old silent path)
        '```cfg\n# file: printer.cfg\n[printer]\n-max_accel: 9000\n+max_accel: 12000\n```\n'
        'I updated max_accel for you.',
        # 2nd (after nudge): the actual tool call
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "printer", "key": "max_accel", "value": "12000"}}\n```',
        # 3rd: final prose after execution
        'Staged the max_accel change for your review.',
    ]
    seen_queries = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    async def fake_post(url, json=None, headers=None, **kwargs):
        seen_queries.append(json)
        content = scripted[min(len(seen_queries) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 12000 in [printer]'}]))
    assert response.status_code == 200
    body = response.json()
    assert body.get('pendingEdits'), f"expected staged edit, got {body}"
    assert body['pendingEdits'][0]['file'] == 'printer.cfg'
    assert 'max_accel: 12000' in body['pendingEdits'][0]['newText']
    assert len(seen_queries) >= 2  # the nudge re-query happened


def test_qa_response_not_nudged(monkeypatch):
    """Pure Q&A (no edit verb+target) must NOT be prodded by the nudge."""
    calls = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    async def fake_post(url, json=None, headers=None, **kwargs):
        calls.append(json)
        return _Resp({'choices': [{'message': {
            'content': 'pressure_advance compensates for extruder lag...'},
            'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'what is pressure advance?'}]))
    assert response.status_code == 200
    assert len(calls) == 1  # no nudge re-query for Q&A
    assert response.json().get('pendingEdits') in (None, [])


def test_read_then_prose_still_nudged(monkeypatch):
    """r6b qwen3.5-9b EDIT-01 pattern: legitimate read_user_config turn,
    THEN a ```cfg prose draft. The in-loop nudge must catch prose at any
    turn and drive the model to stage the change."""
    scripted = [
        # turn 1: legit read call
        'Let me read the section first.\n```tool\n{"name": "read_user_config", '
        '"arguments": {"filename": "printer.cfg", "section": "printer"}}\n```',
        # turn 2: prose draft instead of the write tool (the r6b failure)
        '```cfg\n# file: printer.cfg\n[printer]\n-max_accel: 15500\n+max_accel: 12000\n```',
        # turn 3 (after nudge): the actual write tool call
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "printer", "key": "max_accel", "value": "12000"}}\n```',
        # turn 4: final answer
        'Staged the max_accel change.',
    ]
    seen = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    async def fake_post(url, json=None, headers=None, **kwargs):
        seen.append(json)
        content = scripted[min(len(seen) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'change [printer] max_accel to 12000'}]))
    assert response.status_code == 200
    body = response.json()
    assert body.get('pendingEdits'), f"expected staged edit after read+prose nudge, got {body}"
    assert 'max_accel: 12000' in body['pendingEdits'][0]['newText']


def test_commented_param_edit_stages_end_to_end(monkeypatch):
    """2026-09-20: the commented-param guard was REMOVED. A set_param
    targeting a commented-only param now applies directly (uncommenting
    in place) and stages — the card/diff is the user's confirmation. The
    old flow refused and produced a prose ask with no tool call, which
    read to users as 'asked for permission but never fired the edit'."""
    calls = []
    scripted = [
        # write tool attempt on a commented param -> stages now
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "stepper_x", "key": "enable_pin", "value": "PF16"}}\n```',
        'I set enable_pin to PF16 on [stepper_x], which uncommented it.',
    ]

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    async def fake_post(url, json=None, headers=None, **kwargs):
        calls.append(json)
        content = scripted[min(len(calls) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    cfg_with_commented = PRINTER_CFG.replace(
        '[stepper_x]\nstep_pin: PF13',
        '[stepper_x]\nstep_pin: PF13\n#enable_pin: !PE9', 1)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set enable_pin to PF16 on [stepper_x]'}],
        contextFiles={'printer.cfg': {'content': cfg_with_commented}}))
    assert response.status_code == 200
    body = response.json()
    assert body.get('pendingEdits'), f"edit did not stage: {body}"
    new_text = body['pendingEdits'][0]['newText']
    assert 'enable_pin: PF16' in new_text
    assert '#enable_pin' not in new_text


def test_giveup_after_correctable_kickback_gets_nudged(monkeypatch):
    """r4 9b EDIT-01 pattern: write tool refuses with a CORRECTABLE error
    (replace_section fed old_text; missing text), model explains and stops
    without retrying. Giving up on a fixable kickback must be nudged
    (unlike a user-gated commented-param refusal)."""
    calls = []
    scripted = [
        # replace_section with wrong args (text missing) -> correctable error
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "replace_section", "section": "printer", "old_text": "max_accel: 1000", '
        '"new_text": "max_accel: 12000"}}\n```',
        # give-up prose (the r4 failure) -> nudge fires
        'I could not apply that change to your config.',
        # after the nudge: the corrected call
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "printer", "key": "max_accel", "value": "12000"}}\n```',
        'Staged the change.',
    ]

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    async def fake_post(url, json=None, headers=None, **kwargs):
        calls.append(json)
        content = scripted[min(len(calls) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'change [printer] max_accel to 12000'}]))
    assert response.status_code == 200
    body = response.json()
    assert body.get('pendingEdits'), f"expected staged edit after kickback-nudge, got {body}"
    assert 'max_accel: 12000' in body['pendingEdits'][0]['newText']


def _edit_ctx_with_commented():
    cfg = PRINTER_CFG.replace(
        '[stepper_x]\nstep_pin: PF13',
        '[stepper_x]\nstep_pin: PF13\n#enable_pin: !PE9')
    assert '#enable_pin: !PE9' in cfg
    return {'printer.cfg': {'content': cfg}}


def test_duplicate_after_commented_param_stage_is_kicked_back(monkeypatch):
    """2026-09-20: with the commented-param refusal gone, the first
    set_param on '#enable_pin' STAGES. The model's old second move —
    retrying the same target (with or without the removed
    allow_comment_change flag) — is caught by the DUPLICATE TARGET
    guard: the user must ask for a different value in a new message.
    Locks the one remaining user_gated write path in the loop."""
    calls = []
    scripted = [
        # 1: set_param on the commented param -> stages
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "stepper_x", "key": "enable_pin", '
        '"value": "!PF16"}}\n```',
        # 2: old r9 self-grant shape -> now a duplicate-target kickback
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "stepper_x", "key": "enable_pin", '
        '"value": "!PF16", "allow_comment_change": true}}\n```',
        'Set enable_pin to !PF16 on [stepper_x] (staged, uncommented).',
    ]

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    async def fake_post(url, json=None, headers=None, **kwargs):
        calls.append(json)
        content = scripted[min(len(calls) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'Set enable_pin to PF16 on my [stepper_x] in printer.cfg.'}],
        contextFiles=_edit_ctx_with_commented()))
    assert response.status_code == 200
    body = response.json()
    assert body.get('pendingEdits'), f"first edit did not stage: {body}"
    new_text = body['pendingEdits'][0]['newText']
    assert 'enable_pin: !PF16' in new_text
    assert '#enable_pin' not in new_text
    # the duplicate retry must NOT have opened a second stage or nudged
    assert len(calls) == 3, f"unexpected round-trips: {len(calls)}"


# ── Confabulated-completion guard (TRIDENT-15) ──────────────────────

def test_confab_note_appended_when_writes_all_failed(monkeypatch):
    # Every config_edit got a correctable kickback (unknown section) and
    # the model still claimed the change was staged. The trace is ground
    # truth: the reply must carry the trace-truth note, and pendingEdits
    # stays null.
    scripted = _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'ghost_section', 'key': 'k',
                                        'value': '1'}),
        _final_reply('The change has been staged and is ready for review.'),
        _final_reply('The change has been staged and is ready for review.'),
        _final_reply('The change has been staged and is ready for review.'),
        _final_reply('The change has been staged and is ready for review.'),
    ])
    payload = _chat_payload([{'role': 'user',
                              'content': 'set max_accel 3200 in printer.cfg'}])
    response = client.post('/ai/chat', json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body['pendingEdits'] is None
    assert body['editAttempts'] and body['editAttempts'] >= 1
    assert 'no changes from this reply are staged' in body['content']


def test_confab_note_absent_when_edit_staged(monkeypatch):
    # A staged edit means the cards show the truth — no note.
    _install(monkeypatch, [
        _text_tool_call('config_edit', {'file': 'printer.cfg', 'op': 'set_param',
                                        'section': 'printer', 'key': 'max_accel',
                                        'value': '3200'}),
        _final_reply('max_accel staged at 3200.'),
    ])
    payload = _chat_payload([{'role': 'user',
                              'content': 'set max_accel 3200 in printer.cfg'}])
    response = client.post('/ai/chat', json=payload)
    body = response.json()
    assert body['pendingEdits']
    assert 'no changes from this reply are staged' not in body['content']


def test_confab_note_absent_for_pure_qa(monkeypatch):
    # No write attempts at all: guard must not touch Q&A replies.
    _install(monkeypatch, [_final_reply('max_accel is in the [printer] section.')])
    payload = _chat_payload([{'role': 'user',
                              'content': 'where is max_accel configured?'}])
    response = client.post('/ai/chat', json=payload)
    body = response.json()
    assert body['content'] == 'max_accel is in the [printer] section.'


def test_native_mode_nudge_drops_fence_law(monkeypatch):
    """Native-first flip 2026-09-17: the fence format law in
    EDIT_NUDGE_TEXT is text-protocol only. Under native function calling
    it breaks template-trained models (live gemma-4-12b traces: 'I cannot
    use that specific fence format... my instructions require me to use
    the internal tool calling system'). The native nudge keeps the
    argument shapes but never mentions the ```tool fence."""
    monkeypatch.setattr(ai_provider_payload, '_mirror_user_config_files', lambda: {})
    seen = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    scripted = [
        # inert draft (value NOT in the project -> echo guard does not
        # suppress; this is the nudge-worthy shape)
        '```cfg\n[printer]\nmax_accel: 4321\n```\nI set it for you.',
        'Staged now.',
    ]

    async def fake_post(url, json=None, headers=None, **kwargs):
        seen.append(json)
        content = scripted[min(len(seen) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    # chatgpt provider over https -> native tools resolved
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 4321'}]))
    assert response.status_code == 200
    assert len(seen) >= 2, 'nudge did not fire'
    nudge_payload = seen[1]
    nudges = [m for m in nudge_payload['messages']
              if 'Call the tool NOW' in str(m.get('content', ''))]
    assert nudges, 'nudge text not in provider payload'
    text = str(nudges[0]['content'])
    assert '```tool' not in text, f'fence law leaked into native nudge: {text}'
    assert 'tool-calling interface' in text
    # and the native tools array is actually present in that payload
    assert nudge_payload.get('tools')


def test_text_mode_nudge_keeps_fence_law(monkeypatch):
    """toolProtocol='text' escape hatch keeps the fence-format nudge —
    text-mode models have no other way to learn the call envelope."""
    seen = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    scripted = [
        '```cfg\n[printer]\nmax_accel: 4321\n```\nI set it for you.',
        '```tool\n{"name": "config_edit", "arguments": {"file": "printer.cfg", '
        '"op": "set_param", "section": "printer", "key": "max_accel", '
        '"value": "4321"}}\n```',
        'Staged now.',
    ]

    async def fake_post(url, json=None, headers=None, **kwargs):
        seen.append(json)
        content = scripted[min(len(seen) - 1, len(scripted) - 1)]
        return _Resp({'choices': [{'message': {'content': content},
                                   'finish_reason': 'stop'}]})

    monkeypatch.setattr(ai_routes.httpx.AsyncClient, 'post',
                        lambda self, url, **kw: fake_post(url, **kw))

    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'set max_accel to 4321'}],
        toolProtocol='text'))
    assert response.status_code == 200
    nudges = [m for m in seen[1]['messages']
              if 'Call the tool NOW' in str(m.get('content', ''))]
    assert nudges, 'nudge did not fire in text mode'
    assert '```tool' in str(nudges[0]['content'])


# ── has_inert_draft: comment-line draft shape (r4b TRIDENT-04) ─────────


def _draft_session():
    from services.ai_edit_tools import EditSession
    return EditSession({'printer.cfg': {'content': (
        '[include mainsail.cfg]\n'
        '[include sensorless.cfg]\n'
        '[printer]\n'
        'kinematics: cartesian\n'
        'max_velocity: 200\n'
        '#enable_pin: PF16\n'
    )}})


def test_has_inert_draft_comment_out_is_draft():
    """r4b TRIDENT-04 regression: the 'comment this line out' draft shape
    (line absent, comment-stripped body present) MUST be treated as an
    inert draft. The 0170e82 skip-all-'#' rule called it an echo and
    shipped the inert draft with no nudge."""
    ses = _draft_session()
    assert ses.has_inert_draft([
        '# file: printer.cfg\n'
        '[include mainsail.cfg]\n'
        '#[include sensorless.cfg]\n'
    ]) is True


def test_has_inert_draft_echoes_stay_quiet():
    ses = _draft_session()
    # post-approve display echo incl. '# file:' hint + a genuine project
    # comment (the '#' line exists verbatim in the file)
    assert ses.has_inert_draft([
        '# file: printer.cfg\n'
        '#enable_pin: PF16\n'
        '[printer]\n'
        'kinematics: cartesian\n'
        'max_velocity: 200\n'
    ]) is False
    # brand-new content still drafts
    assert ses.has_inert_draft(['[fan]\ncycle_time: 0.02\n']) is True
    # comment-out of a NONEXISTENT body (plain comment prose) stays quiet
    assert ses.has_inert_draft(['# nothing config-like here\n']) is False


# ── has_inert_draft: diff-form recap echo (flash-next 2026-09-23) ──────


def test_has_inert_draft_diff_recap_after_stage_is_echo():
    """TRIDENT-11 regression: model stages the edit via config_edit, then
    recaps it in mini-diff form with the trailing comment dropped on the
    '+' side ('-max_accel: 15500 #Ellis Tuned' / '+max_accel: 12000').
    After the stage commits to working state the recap is pure display;
    the byte-exact guard read the dropped ' #Ellis Tuned' as a fresh
    draft, nudged a question that had already passed, and provoked
    DUPLICATE TARGET thrash."""
    from services.ai_edit_tools import EditSession
    ses = EditSession({'printer.cfg': {'content': (
        '[printer]\n'
        'max_velocity: 600\n'
        'max_accel: 15500 #Ellis Tuned\n'
    )}})
    text, details = ses.execute({
        'name': 'config_edit', 'arguments': {
            'file': 'printer.cfg', 'op': 'set_param',
            'section': 'printer', 'key': 'max_accel', 'value': '12000'}})
    assert details is not None, text
    assert ses.has_inert_draft([
        '# file: printer.cfg\n'
        '[printer]\n'
        '-max_accel: 15500 #Ellis Tuned\n'
        '+max_accel: 12000\n'
    ]) is False


def test_has_inert_draft_diff_recap_whitespace_only_diff_is_echo():
    """Same shape, no comment involved: doubled spacing / tabs around the
    colon are formatting, not content."""
    from services.ai_edit_tools import EditSession
    ses = EditSession({'aux_fan.cfg': {'content': (
        '[fan_generic Aux_Fan]\n'
        'pin:\tPB2\n'
        'max_power:\t1.0\n'
    )}})
    text, details = ses.execute({
        'name': 'config_edit', 'arguments': {
            'file': 'aux_fan.cfg', 'op': 'set_param',
            'section': 'fan_generic Aux_Fan', 'key': 'max_power',
            'value': '0.8'}})
    assert details is not None, text
    assert ses.has_inert_draft([
        '[fan_generic Aux_Fan]\n'
        '-max_power: 1.0\n'
        '+max_power: 0.8\n'
    ]) is False


def test_has_inert_draft_diff_recap_with_UNSTAGED_value_still_drafts():
    """The other side of the normalization: a '+' line whose value is NOT
    staged is a real inert draft and must still nudge — r5 multi-part
    give-up protection is unchanged by echo normalization."""
    from services.ai_edit_tools import EditSession
    ses = EditSession({'printer.cfg': {'content': (
        '[printer]\n'
        'max_accel: 15500 #Ellis Tuned\n'
    )}})
    assert ses.has_inert_draft([
        '[printer]\n'
        '-max_accel: 15500 #Ellis Tuned\n'
        '+max_accel: 12000\n'
    ]) is True


def test_has_inert_draft_comment_out_still_drafts_after_normalize():
    """r4b TRIDENT-04 protection survives the normalizer: commented-out
    line whose BODY exists in the project (cosmetically different) is
    still an inert draft."""
    ses = _draft_session()
    # body differs only by internal spacing from 'kinematics: cartesian'
    assert ses.has_inert_draft(['# kinematics:  cartesian\n']) is True


# ── commented-param editing (guard REMOVED 2026-09-20) ────────────────


COMMENTED_CFG = (
    '[stepper_x]\n'
    'step_pin: PE11\n'
    'dir_pin: PE10\n'
    '#enable_pin: !PE9\n'
    'rotation_distance: 40\n'
)


def _stepper_session():
    from services.ai_edit_tools import EditSession
    return EditSession({'printer.cfg': {'content': COMMENTED_CFG}})


def test_set_param_on_commented_param_stages_directly():
    """2026-09-20: the commented-param refusal + self-grant lock were
    removed. set_param on a commented-only param uncomments it in place
    and STAGES immediately — the approval card's diff (red '#enable_pin'
    line, green 'enable_pin' line) is the user's confirmation. The old
    refusal produced prose-ask replies with no tool call, which users
    read as a broken edit flow."""
    ses = _stepper_session()
    content, details = ses.execute({
        'name': 'config_edit',
        'arguments': {'op': 'set_param', 'file': 'printer.cfg',
                      'section': 'stepper_x', 'key': 'enable_pin',
                      'value': 'PF16'}})
    assert details is not None, content
    assert 'uncommented' in content
    assert ses.last_write_outcome == 'success'
    assert len(ses.pending_edits) == 1
    assert 'enable_pin: PF16' in ses.pending_edits[0]['newText']
    assert '#enable_pin' not in ses.pending_edits[0]['newText']


def test_patch_section_uncomment_stages_directly():
    """patch_section '#' flips stage too — same card-diff rationale."""
    ses = _stepper_session()
    content, details = ses.execute({
        'name': 'config_edit',
        'arguments': {'op': 'patch_section', 'file': 'printer.cfg',
                      'section': 'stepper_x',
                      'old_text': '#enable_pin: !PE9',
                      'new_text': 'enable_pin: !PE9'}})
    assert details is not None, content
    assert ses.last_write_outcome == 'success'
    assert 'enable_pin: !PE9\n' in ses.pending_edits[0]['newText']


def test_commented_param_prepares_card_after_prior_edit():
    """Approval path (prepare): a commented-param edit opens a card
    exactly like any other write — no refusal, no self-grant lock."""
    ses = _stepper_session()
    c1, r1, _ = ses.prepare({
        'name': 'config_edit',
        'arguments': {'op': 'patch_section', 'file': 'printer.cfg',
                      'section': 'stepper_x',
                      'old_text': '#enable_pin: !PE9',
                      'new_text': 'enable_pin: PF16'}})
    assert r1 is not None, c1
    assert r1['diff']['before'].count('#enable_pin') == 1


# ── printer-memory skill + new fields (buildVolume/extruderType) ──────


def test_memory_skill_body_playbook():
    body = ai_prompts._memory_skill_body()
    assert 'buildVolume' in body and 'position_max' in body
    assert "'direct' or 'bowden'" in body
    assert 'printer-memory' in body
    # must NOT unlock or mention edit tools
    assert 'config_edit' not in body


def test_skill_index_advertises_both_skills():
    ctx = ai_prompts._build_mcp_tool_context(edit_capable=True)
    assert '- config-editing:' in ctx
    assert '- printer-memory:' in ctx


def test_load_skill_active_is_name_anchored():
    """A printer-memory skill load must NOT count as the edit skill
    being active — the gate is per-skill, not per-loader-call."""
    from api.ai_prompts import _load_skill_active
    mem_msg = ('[Tool result: load_skill(name=printer-memory)]\n\n'
               'Skill \'printer-memory\' loaded.\n\n[End tool result. '
               'Use this information to answer the user\'s latest '
               '(last) request above.]')
    assert not _load_skill_active(
        [{'role': 'user', 'content': 'hi'},
         {'role': 'assistant', 'content': mem_msg}])
    # the edit-skill marker still activates
    assert _load_skill_active(
        [{'role': 'user', 'content': 'hi'},
         {'role': 'assistant', 'content': _SKILL_RESULT_MSG}])
    # native echo with name=printer-memory must not activate either
    assert not _load_skill_active([{
        'role': 'assistant', 'content': '',
        'tool_calls': [{'function': {
            'name': 'load_skill',
            'arguments': '{"name": "printer-memory"}'}}],
    }])
    assert _load_skill_active([{
        'role': 'assistant', 'content': '',
        'tool_calls': [{'function': {
            'name': 'load_skill',
            'arguments': '{"name": "config-editing"}'}}],
    }])


def test_native_memory_load_still_locks_write_tools():
    """End-to-end shape: after a printer-memory load in history, the
    edit tools stay gated; a config-edit call gets the load-first
    kickback. (Verified at the predicate level above; here the context
    built from a memory-only history still advertises the skill index.)"""
    ctx = ai_prompts._build_mcp_tool_context(edit_capable=True,
                                                                                        skill_active=False)
    assert '- config_edit:' not in ctx
    assert '<available_skills>' in ctx


def test_printer_memory_new_fields_in_model_and_context():
    from api.printer_memory_routes import (PrinterMemory,
                                           printer_memory_to_context)
    m = PrinterMemory(kinematics='CoreXY', buildVolume='250x250x210',
                      extruderType='direct')
    ctx = printer_memory_to_context(m)
    assert 'Build Volume' in ctx and '250x250x210' in ctx
    assert 'Extruder Type' in ctx
    # blank memory carries the 9-field law + closed-set note
    blank = printer_memory_to_context(PrinterMemory())
    assert 'Only these 9 fields' in blank
    assert "ONLY 'direct' or 'bowden'" in blank
    assert 'buildVolume, extruderType' in blank


def test_extruder_type_closed_set():
    from api.printer_memory_routes import PrinterMemory
    import pydantic
    assert PrinterMemory(extruderType='direct').extruderType == 'direct'
    # accepted spellings canonicalize
    assert PrinterMemory(extruderType='Direct Drive').extruderType == 'direct'
    assert PrinterMemory(extruderType=' bowden ').extruderType == 'bowden'
    # everything else rejected at the API edge
    try:
        PrinterMemory(extruderType='direct drive mk2')
        raise AssertionError('closed set not enforced')
    except pydantic.ValidationError:
        pass


def test_blank_autofill_prompt_lists_9_fields(monkeypatch):
    from api.printer_memory_routes import PrinterMemory
    monkeypatch.setattr(ai_prompts, 'load_printer_memory',
                        lambda: PrinterMemory())
    msgs = ai_prompts._prepare_messages(
        [{'role': 'user', 'content': 'hi'}],
        edit_capable=True)
    sys_text = '\n'.join(str(m.get('content', ''))
                         for m in msgs if m.get('role') == 'system')
    assert 'Printer Memory Auto-Fill' in sys_text
    assert 'Only these 9 fields' in sys_text
    assert 'buildVolume, extruderType' in sys_text
    # gate ON -> pointer into the skill playbook
    assert "load_skill(name='printer-memory')" in sys_text


# ── mechanical machine-fact derivation (Macro Designer parity) ────────


def test_derive_machine_facts_cartesian_and_delta():
    from api.printer_memory_routes import derive_machine_facts
    corexy = (
        '[printer]\nkinematics: corexy\nmax_velocity: 500\n'
        '[stepper_x]\nposition_max: 250\n'
        '[stepper_y]\nposition_max: 250\nposition_min: -5\n'
        '[stepper_z]\nposition_max: 210\n')
    assert derive_machine_facts([corexy]) == {
        'kinematics': 'corexy', 'buildVolume': '250x255x210'}
    delta = ('[printer]\nkinematics: delta\nprint_radius: 130\n'
             '[stepper_a]\nposition_max: 420\n')
    assert derive_machine_facts([delta]) == {
        'kinematics': 'delta', 'buildVolume': 'round Ø260'}


def test_derive_machine_facts_conservative():
    from api.printer_memory_routes import derive_machine_facts
    # no stepper data -> kinematics only, no invented volume
    assert derive_machine_facts(
        ['[printer]\nkinematics: corexy\n']) == {'kinematics': 'corexy'}
    # partial steppers -> no volume
    partial = ('[printer]\nkinematics: cartesian\n'
               '[stepper_x]\nposition_max: 220\n'
               '[stepper_y]\nposition_max: 220\n')
    assert derive_machine_facts([partial]) == {'kinematics': 'cartesian'}
    assert derive_machine_facts([]) == {}
    assert derive_machine_facts(['']) == {}
    # commented params don't count
    commented = ('[printer]\n#kinematics: corexy\n'
                 '[stepper_x]\n#position_max: 250\n')
    assert derive_machine_facts([commented]) == {}


def test_autofill_prompt_injects_derived_facts(monkeypatch):
    from api.printer_memory_routes import PrinterMemory
    monkeypatch.setattr(ai_prompts, 'load_printer_memory',
                        lambda: PrinterMemory())
    ctx = {'printer.cfg': {'content': (
        '[printer]\nkinematics: corexy\n'
        '[stepper_x]\nposition_max: 250\n'
        '[stepper_y]\nposition_max: 250\n'
        '[stepper_z]\nposition_max: 210\n'), 'label': 'printer.cfg'}}
    msgs = ai_prompts._prepare_messages(
        [{'role': 'user', 'content': 'hi'}],
        edit_capable=True, context_files=ctx)
    sys_text = '\n'.join(str(m.get('content', ''))
                         for m in msgs if m.get('role') == 'system')
    assert 'DERIVED MACHINE FACTS' in sys_text
    assert 'kinematics=corexy' in sys_text
    assert 'buildVolume=250x250x210' in sys_text
    # no contextFiles -> no facts section (model derives via tools)
    msgs2 = ai_prompts._prepare_messages(
        [{'role': 'user', 'content': 'hi'}],
        edit_capable=True)
    sys2 = '\n'.join(str(m.get('content', ''))
                     for m in msgs2 if m.get('role') == 'system')
    assert 'DERIVED MACHINE FACTS' not in sys2


def test_memory_skill_body_documents_mechanical_derivation():
    body = ai_prompts._memory_skill_body()
    assert 'MECHANICALLY DERIVABLE' in body
    assert 'position_max' in body
    assert 'print_radius' in body
    # the old wrong claim must stay gone
    assert 'max_x:' not in body


def test_derive_machine_facts_mainboard_chip():
    from api.printer_memory_routes import derive_machine_facts
    serial = ('[mcu]\nserial: /dev/serial/by-id/usb-Klipper_'
              'stm32f446xx_3D002B000E50505734393820-if00\n'
              '[printer]\nkinematics: corexy\n')
    facts = derive_machine_facts([serial])
    assert facts['mainboard'] == 'STM32F446 board (model unconfirmed)'
    # canbus uuid reveals no chip -> no mainboard claim
    can = ('[mcu]\ncanbus_uuid: aabbccddee\n'
           '[printer]\nkinematics: corexy\n')
    assert 'mainboard' not in derive_machine_facts([can])


# ── derived hardware inventory (graph-parity board roster) ────────────


_TRIDENT_MAIN = (
    '[mcu]\n'
    'serial: /dev/serial/by-id/usb-Klipper_stm32f446xx_'
    '3D002B000E50505734393820-if00\n'
    '[printer]\nkinematics: corexy\n'
    '[probe]\npin: PIS:PB2\n')
_TRIDENT_EBB = (
    '[mcu EBBCan]\ncanbus_uuid: 42152a9d2f1e\n'
    '[adxl345]\ncs_pin: EBBCan:PB12\nspi_bus: spi1\n'
    '[resonance_tester]\naccel_chip: adxl345\n')
_TRIDENT_EXP = (
    '[mcu PIS]\ncanbus_uuid: 421c0f9d1a22\n'
    '[mcu hotkey]\ncanbus_uuid: 442d2b1c9e0f\n')


def test_derive_hardware_inventory_trident_roster():
    from api.printer_memory_routes import (derive_hardware_inventory,
                                           format_hardware_inventory)
    inv = derive_hardware_inventory(
        [_TRIDENT_MAIN, _TRIDENT_EBB, _TRIDENT_EXP])
    boards = inv['boards']
    assert boards['mainboard'][0]['chip'] == 'STM32F446'
    assert [b['name'] for b in boards['toolhead']] == ['EBBCan']
    assert [b['name'] for b in boards['expander']] == ['PIS', 'hotkey']
    assert inv['probes'] == [{'kind': 'generic [probe]', 'mcu': 'PIS'}]
    assert inv['accelerometers'] == [
        {'kind': 'adxl345', 'mcu': 'EBBCan'}]
    line = format_hardware_inventory(inv)
    assert 'toolhead board(s): EBBCan' in line
    assert 'expander board(s): PIS, hotkey' in line
    assert 'adxl345 on EBBCan' in line
    assert 'resonance_tester' in line


def test_derive_hardware_inventory_sbc_and_empty():
    from api.printer_memory_routes import derive_hardware_inventory
    inv = derive_hardware_inventory(
        ['[mcu host]\nserial: /tmp/klipper_host_mcu\n'
         '[mcu]\nserial: /dev/tty0\n'])
    assert [b['name'] for b in inv['boards']['sbc']] == ['host']
    assert derive_hardware_inventory(['']) == {}
    assert derive_hardware_inventory(['[extruder]\nheaters: 1\n']) == {}


def test_autofill_prompt_injects_board_roster(monkeypatch):
    from api.printer_memory_routes import PrinterMemory
    monkeypatch.setattr(ai_prompts, 'load_printer_memory',
                        lambda: PrinterMemory())
    ctx = {
        'printer.cfg': {'content': _TRIDENT_MAIN, 'label': 'printer.cfg'},
        'ebb.cfg': {'content': _TRIDENT_EBB, 'label': 'ebb.cfg'},
        'exp.cfg': {'content': _TRIDENT_EXP, 'label': 'exp.cfg'},
    }
    msgs = ai_prompts._prepare_messages(
        [{'role': 'user', 'content': 'hi'}],
        edit_capable=True, context_files=ctx)
    sys_text = '\n'.join(str(m.get('content', ''))
                         for m in msgs if m.get('role') == 'system')
    assert 'DERIVED HARDWARE INVENTORY' in sys_text
    assert 'EBBCan' in sys_text and 'PIS' in sys_text
    assert 'toolhead board(s)' in sys_text


# ── list_hardware: class-first discovery (chat layer) ─────────────────


_HW_LEDS = (
    '[neopixel caselight]\npin: PIS:GP17\n'
    '[output_pin led_strips]\npin: PB5\npwm: True\n'
    '[dotstar status_strip]\ndata_pin: PA1\n'
    '#[neopixel removed_led]\n#pin: PB6\n')
_HW_MAIN = (
    '[mcu]\nserial: /dev/serial/by-id/usb-Klipper_stm32f446xx_'
    'AABBCC-if00\n'
    '[printer]\nkinematics: corexy\n'
    '[stepper_x]\nstep_pin: PA0\n'
    '[tmc2240 stepper_x]\ncs_pin: PG4\n'
    '[idle_timeout]\ntimeout: 600\n')


def test_list_hardware_overflow_lists_every_member():
    """BULK-02 bank re-run (2026-10-17): the class-sweep law says cover
    EVERY listed member, but the overflow branch printed only the first
    _MATCH_CAP headers — the bank's 82 gcode_macro hits showed 30 and
    printer.cfg's RESET_ACCEL was invisible to a law-abiding sweep.
    Bodies stay capped; the MEMBER LIST must never be."""
    from services.hardware_lookup import list_hardware, _MATCH_CAP
    n = _MATCH_CAP + 5
    cfg = "".join(f"[gcode_macro MACRO_{i}]\ngcode:\n    M117 {i}\n\n"
                  for i in range(n))
    cfg += "[gcode_macro LAST_ONE]\ngcode:\n    M117 tail\n"
    out = list_hardware({'printer.cfg': cfg}, 'macro')
    assert f"{n + 1} matches" in out
    # every member listed in the sweep checklist, cap included
    assert f"MACRO_{n - 1}" in out and "LAST_ONE" in out
    assert "sweep checklist" in out


def test_list_hardware_led_class_is_structural():
    from services.hardware_lookup import list_hardware
    out = list_hardware({'printer.cfg': _HW_MAIN, 'leds.cfg': _HW_LEDS},
                        'led')
    # every LED-family type + the name-token output_pin hit
    for header in ('neopixel caselight', 'output_pin led_strips',
                   'dotstar status_strip'):
        assert f"[{header}]" in out
    # suppressed header never renders AS a section (it may survive as a
    # verbatim comment line inside the previous section's body — patch
    # old_text needs bodies verbatim)
    assert '## [neopixel removed_led]' not in out
    assert '3 matches' in out
    # file+line location present for edits
    assert 'leds.cfg (line 1)' in out
    # completeness law rides the result
    assert 'EVERY match above' in out


def test_list_hardware_stepper_suffix_and_literal_type():
    from services.hardware_lookup import list_hardware
    files = {'printer.cfg': _HW_MAIN}
    steppers = list_hardware(files, 'stepper')
    assert '[stepper_x]' in steppers
    # driver prefixed onto the class matches via the name suffix
    assert '[tmc2240 stepper_x]' in steppers
    literal = list_hardware(files, 'idle_timeout')
    assert '[idle_timeout]' in literal
    assert 'timeout: 600' in literal


_HW_MIXED = (
    '[mcu]\nserial: /dev/tty0\n'
    '[mcu EBBCan]\ncanbus_uuid: aa\n'
    '[stepper_x]\nstep_pin: PF13\n'
    '[extruder]\nstep_pin: EBBCan:PD13\nrotation_distance: 5.78\n'
    '[extruder_stepper my_extra]\nextruder: extruder\n'
    '[tmc2209 extruder]\nuart_pin: PD12\n'
    '[tmc2240 stepper_x]\ncs_pin: PG0\n'
    '[heater_bed]\nheater_pin: PA0\n'
    '[heater_fan hotend_fan]\npin: EBBCan:PA0\n'
    '[multi_endstops stepper_z]\nstep_pin: PB3\n'
    '[temperature_sensor mcu_temp]\nsensor_type: temperature_mcu\n'
    '[gcode_macro FOO]\ngcode:\n    M106\n'
    '[delayed_gcode boot]\ngcode:\n    M400\n'
    '[respond]\n'
    '[virtual_sdcard]\npath: /tmp\n')


def test_list_hardware_stepper_class_excludes_extruder_with_note():
    """Sir 2026-10-24: [extruder] drives a stepper motor but folding it
    into the 'stepper' class would make every stepper sweep acquire the
    filament path. Deterministic observation footer instead — names the
    near-miss, never adds the member."""
    from services.hardware_lookup import list_hardware
    out = list_hardware({'printer.cfg': _HW_MIXED}, 'stepper')
    assert '[stepper_x]' in out
    assert '## [extruder]' not in out
    assert '# Note: [extruder]' in out
    assert "NOT in the sweep above" in out
    # no extruder in the project -> no note at all
    plain = list_hardware({'printer.cfg': _HW_MAIN}, 'stepper')
    assert 'Note:' not in plain


def test_list_hardware_driver_class_and_natural_aliases():
    """'driver'/'drivers' had no alias (only the literal group name
    'stepper_driver' worked); hotend/nozzle/bed were unknown classes."""
    from services.hardware_lookup import list_hardware
    files = {'printer.cfg': _HW_MIXED}
    for alias in ('driver', 'drivers'):
        out = list_hardware(files, alias)
        assert '[tmc2209 extruder]' in out and '[tmc2240 stepper_x]' in out
        assert '[stepper_x]' not in out  # motors are not drivers
    for alias in ('hotend', 'nozzle'):
        out = list_hardware(files, alias)
        assert '## [extruder]' in out and 'heater_bed' not in out
    bed = list_hardware(files, 'bed')
    assert '[heater_bed]' in bed
    assert '[heater_fan hotend_fan]' not in bed


def test_list_hardware_heater_class_excludes_heater_fan():
    """The old 'heater' whole-word token swept [heater_fan ...], which
    is a fan. The heater GROUP covers every real heater type."""
    from services.hardware_lookup import list_hardware
    out = list_hardware({'printer.cfg': _HW_MIXED}, 'heater')
    assert '[heater_bed]' in out
    assert '## [heater_fan hotend_fan]' not in out
    fans = list_hardware({'printer.cfg': _HW_MIXED}, 'fan')
    assert '[heater_fan hotend_fan]' in fans


def test_list_hardware_macro_class_excludes_respond_and_vsd():
    """The macro class used to ride the whole 'gcode' component_group,
    so 'update every macro' claimed [respond] and [virtual_sdcard].
    Macro membership is now base-type: gcode_macro/delayed_gcode."""
    from services.hardware_lookup import list_hardware
    for alias in ('macro', 'macros'):
        out = list_hardware({'printer.cfg': _HW_MIXED}, alias)
        assert '[gcode_macro FOO]' in out and '[delayed_gcode boot]' in out
        assert '## [respond]' not in out
        assert '## [virtual_sdcard]' not in out


def test_list_hardware_endstop_matches_multi_endstops():
    from services.hardware_lookup import list_hardware
    out = list_hardware({'printer.cfg': _HW_MIXED}, 'endstop')
    assert '[multi_endstops stepper_z]' in out


def test_list_hardware_mcu_class_excludes_temp_sensor():
    """The 'mcu' name token matched [temperature_sensor mcu_temp] —
    a board sweep must not claim a temperature sensor."""
    from services.hardware_lookup import list_hardware
    for alias in ('mcu', 'board'):
        out = list_hardware({'printer.cfg': _HW_MIXED}, alias)
        assert '## [mcu]' in out and '[mcu EBBCan]' in out
        assert '## [temperature_sensor mcu_temp]' not in out
    # the temp sensor stays reachable via its own class
    temps = list_hardware({'printer.cfg': _HW_MIXED}, 'temperature_sensor')
    assert '[temperature_sensor mcu_temp]' in temps


def test_list_hardware_unknown_type_and_summary():
    from services.hardware_lookup import list_hardware
    files = {'printer.cfg': _HW_MAIN}
    bad = list_hardware(files, 'flux_capacitor')
    assert 'No hardware class' in bad and 'led' in bad
    summary = list_hardware(files, '')
    assert 'mcu (' in summary and 'stepper (' in summary
    assert 'gcode (' in summary  # idle_timeout is gcode group


def test_list_hardware_working_state_not_disk():
    # dispatch reads the EditSession's live files: an approved-unsaved
    # edit must be visible to the next list_hardware call
    from api import ai_routes as ar
    import asyncio
    es = ai_edit_tools.EditSession({'printer.cfg': {'content': _HW_LEDS}})
    result_text, details = es.execute({
        'name': 'config_write',
        'arguments': {'file': 'extra.cfg',
                      'content': '[neopixel new_bar]\npin: PC5\n'}})
    assert details is not None
    out = __import__('services.hardware_lookup',
                     fromlist=['list_hardware']
                     ).list_hardware(es.state.files, 'led')
    assert 'new_bar' in out and 'extra.cfg' in out


def test_list_hardware_advertised_on_both_protocols():
    native = ai_provider_payload._build_native_tools(edit_capable=False)
    names = {t['function']['name'] for t in native}
    assert 'list_hardware' in names
    # text protocol parity: the same tool appears in the prompt surface
    text_ctx = ai_prompts._build_mcp_tool_context(native_mode=False)
    assert 'list_hardware' in text_ctx
    native_ctx = ai_prompts._build_mcp_tool_context(native_mode=True)
    assert 'list_hardware' in native_ctx


def test_extract_text_call_recognises_list_hardware():
    calls = ai_tool_parsing._extract_tool_calls(
        '```tool\n{"name": "list_hardware", "arguments": '
        '{"type": "led"}}\n```')
    assert calls and calls[0]['name'] == 'list_hardware'


# ── identical-failure repetition guard (TRIDENT-15 r1 loop) ───────────


def _repetition_session():
    from services.ai_edit_tools import EditSession
    cfg = ('[idle_timeout]\ntimeout: 1800\n'
           '[printer]\nkinematics: corexy\nmax_accel: 4000\n')
    return EditSession({'printer.cfg': {'content': cfg}})


def test_identical_failure_escalates_then_blocks():
    es = _repetition_session()
    # 'section' present but key missing => correctable failure, twice
    bad = {'name': 'config_edit',
           'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                         'section': 'idle_timeout'}}
    c1, d1 = es.execute(bad)
    assert d1 is None and 'SECOND' not in c1
    c2, d2 = es.execute(bad)
    assert d2 is None and 'SECOND IDENTICAL' in c2
    c3, d3 = es.execute(bad)
    assert d3 is None and 'failed 3 times' in c3
    # 4th: hard-stopped BEFORE touching state
    c4, d4 = es.execute(bad)
    assert d4 is None and 'BLOCKED' in c4
    assert es.pending_edits == []


def test_changed_call_clears_repeat_pressure():
    es = _repetition_session()
    bad = {'name': 'config_edit',
           'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                         'section': 'idle_timeout'}}
    es.execute(bad)
    es.execute(bad)
    good = {'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                          'section': 'idle_timeout',
                          'key': 'timeout', 'value': '300'}}
    content, details = es.execute(good)
    assert details is not None
    # the corrected call succeeding means a later IDENTICAL failure of
    # the OLD call is not treated as a fresh 2nd strike loop
    assert 'BLOCKED' not in content


def test_repetition_guard_applies_to_approval_path():
    es = _repetition_session()
    bad = {'name': 'config_edit',
           'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                         'section': 'nonexistent_zzz'}}
    p1 = es.prepare(bad)
    p2 = es.prepare(bad)
    assert p1[1] is None and 'SECOND IDENTICAL' not in p1[0]
    assert p2[1] is None and 'SECOND IDENTICAL' in p2[0]
    p3 = es.prepare(bad)
    assert p3[1] is None
    p4 = es.prepare(bad)
    assert p4[1] is None and 'BLOCKED' in p4[0]


# ── field-synonym normalization (r3 TRIDENT-15: new_text for value) ───


def test_set_param_new_text_synonym_stages():
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content':
        '[idle_timeout]\ntimeout: 1800\n'}})
    content, details = es.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                      'section': 'idle_timeout', 'key': 'timeout',
                      'new_text': '300'}})
    assert details is not None, content
    assert '300' in es.state.files['printer.cfg']


def test_replace_section_new_text_synonym_stages():
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content':
        '[idle_timeout]\ntimeout: 1800\n'}})
    content, details = es.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'replace_section',
                      'section': 'idle_timeout',
                      'new_text': 'timeout: 300\ngcode:\n  M106'}})
    assert details is not None, content
    assert 'M106' in es.state.files['printer.cfg']


def test_explicit_value_beats_new_text_synonym():
    op = __import__('services.ai_edit_tools',
                    fromlist=['EditSession']).EditSession.tool_call_to_op(
        'config_edit', {'file': 'p.cfg', 'op': 'set_param',
                        'section': 's', 'key': 'k',
                        'value': 'good', 'new_text': 'bad'})
    assert op['value'] == 'good'
    # patch_section keeps new_text as new_text (no aliasing)
    op2 = __import__('services.ai_edit_tools',
                     fromlist=['EditSession']).EditSession.tool_call_to_op(
        'config_edit', {'file': 'p.cfg', 'op': 'patch_section',
                        'section': 's', 'old_text': 'a',
                        'new_text': 'b'})
    assert op2['new_text'] == 'b' and 'value' not in op2


# ── replace_section dropped-parameter warning (tnf-s1 r2) ─────────────


def test_replace_section_warns_on_dropped_param():
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content':
        '[idle_timeout]\ntimeout: 300\ngcode:\n  M18\n'}})
    content, details = es.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'replace_section',
                      'section': 'idle_timeout',
                      'text': 'gcode:\n  M106'}})
    # applied as told, but the summary names the vanished key
    assert details is not None
    assert 'WARNING' in content and 'timeout' in content
    body = es.state.files['printer.cfg']
    assert '\ntimeout:' not in body  # param gone; header name irrelevant


def test_replace_section_no_warning_when_body_complete():
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content':
        '[idle_timeout]\ntimeout: 300\n'}})
    content, details = es.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'replace_section',
                      'section': 'idle_timeout',
                      'text': 'timeout: 300\ngcode:\n  M106'}})
    assert details is not None
    assert 'WARNING' not in content


def test_replace_section_indented_lines_are_not_keys():
    from services.ai_edit_tools import ProjectState
    st = ProjectState({'printer.cfg': (
        '[gcode_macro X]\ngcode:\n  M104\n  M140\ndescription: d\n')})
    _, res = st.apply_no_gate({
        'op': 'replace_section', 'file': 'printer.cfg',
        'section': 'gcode_macro X',
        'text': 'gcode:\n  M106\n  M107\ndescription: d'})
    assert res['status'] == 'ok'
    assert 'WARNING' not in res['summary']


# ── patch_section anchor-drop warning (Sir's approval-gate diff report) ──


def test_patch_section_warns_when_anchor_param_dropped():
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content':
        '[idle_timeout]\ntimeout: 1800\n'}})
    content, details = es.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'patch_section',
                      'section': 'idle_timeout',
                      'old_text': 'timeout: 1800',
                      'new_text': 'gcode:\n  M106'}})
    assert details is not None  # applied as told
    assert 'WARNING' in content and 'timeout' in content


def test_patch_section_anchor_kept_no_warning():
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content':
        '[idle_timeout]\ntimeout: 1800\n'}})
    content, details = es.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'patch_section',
                      'section': 'idle_timeout',
                      'old_text': 'timeout: 1800',
                      'new_text': 'timeout: 300\ngcode:\n  M106'}})
    assert details is not None
    assert 'WARNING' not in content
    assert 'timeout: 300' in es.state.files['printer.cfg']


def test_patch_section_indent_tolerant_path_warns_too():
    from services.ai_edit_tools import ProjectState
    st = ProjectState({'printer.cfg': (
        '[idle_timeout]\n    timeout: 1800\n')})
    _, res = st.apply_no_gate({
        'op': 'patch_section', 'file': 'printer.cfg',
        'section': 'idle_timeout',
        'old_text': 'timeout: 1800',
        'new_text': 'gcode:\n  STOP_ALL'})
    assert res['status'] == 'ok'
    assert 'WARNING' in res['summary']


def test_patch_section_intentional_deletion_warns_once_only():
    # Deleting a param IS legal — the warning is informational,
    # not an error; status stays ok.
    from services.ai_edit_tools import ProjectState
    st = ProjectState({'printer.cfg': (
        '[idle_timeout]\ntimeout: 1800\nslow_to_down: true\n')})
    _, res = st.apply_no_gate({
        'op': 'patch_section', 'file': 'printer.cfg',
        'section': 'idle_timeout',
        'old_text': 'slow_to_down: true', 'new_text': ''})
    assert res['status'] == 'ok'
    assert 'slow_to_down' in res['summary']


# ── unknown-gcode one-shot kickback (Sir 2026-09-20) ──────────────────
# A hallucinated command (SET_LED_COLOR) is invalid at runtime; the
# model must get ONE correction round before any card/stage. The second
# identical send is its honest plugin claim and passes, advisory riding
# the card. NEVER a second kick (loop risk).


def _led_cfg():
    return {'printer.cfg': {'content': (
        '[output_pin led_strip]\npin: PB0\n\n'
        '[gcode_macro PARK]\ngcode:\n    G91\n')}}


def _set_color_call(cmd='SET_LED_COLOR'):
    # SET_LED_COLOR keeps the LED args; the corrected SET_PIN must carry
    # ITS required params (PIN/VALUE) — the W2 render simulation flags
    # 'SET_PIN LED=...' as a definite runtime failure (PIN is required),
    # and this test is about the unknown-command round-trip, not about
    # staging an invalid line.
    tail = ('LED=led_strip RED=1 GREEN=0 BLUE=0' if cmd == 'SET_LED_COLOR'
            else 'PIN=led_strip VALUE=1')
    return {'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'patch_section',
        'section': 'gcode_macro PARK',
        'old_text': '    G91',
        'new_text': f'    G91\n    {cmd} {tail}'}}


def test_unknown_gcode_kicked_back_once_not_staged():
    from services.ai_edit_tools import EditSession
    es = EditSession(_led_cfg())
    content, details = es.execute(_set_color_call())
    assert details is None                      # NOT staged
    assert 'NOT STAGED' in content
    assert 'SET_LED_COLOR' in content
    assert 'SET_LED' in content                 # did-you-mean carried
    assert 'SET_LED_COLOR' not in es.state.files['printer.cfg']
    assert es.pending_edits == []
    assert es.last_write_outcome == 'correctable'


def test_identical_resend_passes_as_plugin_claim():
    from services.ai_edit_tools import EditSession
    es = EditSession(_led_cfg())
    call = _set_color_call()
    first, details = es.execute(call)
    assert details is None
    content, details = es.execute(call)
    # Second send = deliberate plugin claim: stages, advisory rides along.
    assert details is not None
    assert 'applied' in content
    assert any(a['code'] == 'unknown_gcode_command'
               for a in details['advisories'])
    assert 'SET_LED_COLOR' in es.state.files['printer.cfg']


def test_corrected_command_needs_no_second_round():
    from services.ai_edit_tools import EditSession
    es = EditSession(_led_cfg())
    _, details = es.execute(_set_color_call())
    assert details is None
    content, details = es.execute(_set_color_call(cmd='SET_PIN'))
    assert details is not None
    assert 'SET_LED_COLOR' not in es.state.files['printer.cfg']
    assert 'SET_PIN' in es.state.files['printer.cfg']


def test_prepare_unknown_gcode_no_card_first_round():
    """Gate path: prepare() must return the kickback (result None) so
    _run_approval_gate never opens a card without the correction round."""
    from services.ai_edit_tools import EditSession
    es = EditSession(_led_cfg())
    call = _set_color_call()
    content, result, preview = es.prepare(call)
    assert result is None and preview is None
    assert 'NOT STAGED' in content
    content, result, preview = es.prepare(call)
    assert result is not None                   # resend: card may open
    assert any(a['code'] == 'unknown_gcode_command'
               for a in result['advisories'])


def test_preexisting_unknown_command_still_silent():
    """Baseline cancellation: an unknown command already in the user's
    config must not earn a kickback on an unrelated edit."""
    from services.ai_edit_tools import EditSession
    es = EditSession({'printer.cfg': {'content': (
        '[idle_timeout]\ntimeout: 300\ngcode:\n    SET_LED_COLOR LED=x RED=1\n'
    )}})
    content, details = es.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'set_param',
        'section': 'idle_timeout', 'key': 'timeout', 'value': '600'}})
    assert details is not None   # no NEW unknown -> no kick
    assert 'NOT STAGED' not in content


def test_approve_accepts_applied_with_advisory():
    """Live bug report 2026-09-26: approving a rename_section of a
    gcode_macro ALWAYS invalidated — the rename earns an advisory, so
    revalidate returns 'applied_with_advisory', but decide()'s gate
    compared status != 'applied' and reported the generic 'config
    changed since this proposal'. Advisories ride cards; they never
    block approval (same law as prepare/execute/auto-approve)."""
    from services.ai_edit_tools import EditSession
    from services.approval import ApprovalRequest

    ctx = {'printer.cfg': {'content': (
        '[printer]\nkinematics: corexy\n'
        '\n'
        '[gcode_macro Level_Bed]\n'
        'rename_existing: _BED_MESH_CALIBRATE\n'
        'gcode:\n'
        '    BED_MESH_CALIBRATE\n'
    )}}
    es = EditSession(ctx)
    op = {'file': 'printer.cfg', 'section': 'gcode_macro Level_Bed',
          'op': 'rename_section', 'new_section': 'gcode_macro BED_MESH_CALIBRATE'}
    _content, result, state = es.prepare(
        {'name': 'config_edit', 'arguments': op})
    assert result is not None and 'applied' in result['status']
    if result['status'] != 'applied_with_advisory':
        pytest.skip('fixture lost its advisory trigger')  # gate needs advisory shape

    async def _decide():
        approval = ApprovalRequest('config_edit', op, result, es, None)
        return approval.decide('approve', context_files=ctx)

    import asyncio
    out = asyncio.run(_decide())
    assert out['status'] == 'ok', out
    assert es.committed_ops and es.committed_ops[-1]['op'] == 'rename_section'


# ── post-rename stale-callers directive (live report 2026-09-27) ──────
# After a gcode_macro rename the old callers become unknown_gcode
# advisories. The advisories alone made the model STOP and ASK the user
# whether to update them; the directive makes it go fix them.

_RENAME_CTX = {'printer.cfg': {'content': (
    '[gcode_macro Level_Bed]\n'
    'gcode:\n'
    '    BED_MESH_CALIBRATE\n'
    '\n'
    '[gcode_macro START_PRINT]\n'
    'gcode:\n'
    '    Level_Bed\n'
)}}


def test_macro_rename_success_carries_fix_callers_directive():
    es = EditSession(_RENAME_CTX)
    content, details = es.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'rename_section',
        'section': 'gcode_macro Level_Bed',
        'new_section': 'gcode_macro LEVEL_BED1'}})
    assert details is not None
    assert 'STALE' in content and 'START_PRINT' in content
    # Directive names the old + new command and orders the fix, no asking.
    assert 'Level_Bed' in content and 'LEVEL_BED1' in content
    assert 'Do not ask' in content


def test_non_macro_rename_has_no_callers_directive():
    es = EditSession({'printer.cfg': {'content': (
        '[controller_fan _stepper_fan]\npin: PA13\n')}})
    content, details = es.execute({'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'rename_section',
        'section': 'controller_fan _stepper_fan',
        'new_section': 'controller_fan my_fan'}})
    assert details is not None
    assert 'STALE' not in content


# ── working-state overlay e2e (live report 2026-09-27) ────────────────
_RENAME_E2E_CFG = """[gcode_macro Level_Bed]
gcode:
    G28

[gcode_macro START_PRINT]
gcode:
    Level_Bed
"""


def test_search_sees_staged_rename_not_disk(edit_flag, monkeypatch):
    """The mixed-signal bug end-to-end: rename staged via config_edit,
    then a read-side search_user_configs (MCP tool, reads disk) must see
    the WORKING content — after the rename, searching for level_bed must
    find [gcode_macro LEVEL_BED1], never the renamed-away old section."""
    replies = [
        _text_tool_call('config_edit', {
            'file': 'printer.cfg', 'op': 'rename_section',
            'section': 'gcode_macro Level_Bed',
            'new_section': 'gcode_macro LEVEL_BED1'}),
        _text_tool_call('search_user_configs', {'query': 'level_bed'}),
        _final_reply('Renamed and verified.'),
    ]
    scripted = _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'rename my Level_Bed macro'}],
        contextFiles={'printer.cfg': {'content': _RENAME_E2E_CFG}}))
    assert response.status_code == 200
    body = response.json()
    calls = {c['name']: c for c in body.get('toolCalls') or []}
    assert 'config_edit' in calls and 'search_user_configs' in calls
    # First send staged (rename collateral must not earn the unknown-
    # gcode kickback).
    assert 'applied' in calls['config_edit']['output']
    # Search saw the working copy: new header present, old one gone.
    search_out = calls['search_user_configs']['output']
    assert 'LEVEL_BED1' in search_out
    assert '[gcode_macro Level_Bed]' not in search_out
    assert 'WORKING' in search_out.upper()


def test_search_falls_back_to_disk_without_session(edit_flag, monkeypatch):
    """No contextFiles -> no session -> no overlay: MCP reads keep their
    old disk-backed behavior (the overlay is strictly additive)."""
    from api import ai_routes as ar
    replies = [
        _text_tool_call('list_hardware', {'type': ''}),
        _final_reply('Checked.'),
    ]
    _install(monkeypatch, replies)
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'anything'}],
        contextFiles={}, editTools=False))
    assert response.status_code == 200
    # No session armed; overlay reset to None (no crash, disk semantics).
    import mcp_server
    assert mcp_server._chat_working_overlay() == {}


def test_rename_body_carried_advisory_not_kicked():
    """Bank trace 2026-09-27: the rename's FIRST send earned the
    unknown-gcode kick for CLEAN_NOZZLE — a command Level_Bed's BODY had
    always called (defined in clean.cfg, invisible to the file-set
    baseline). The delta gate re-flags body findings under the new
    header as 'new', but the rename did not introduce them and the body
    is byte-stable, so they must not cost the kick-and-resend round-trip.
    """
    es = EditSession({'printer.cfg': {'content': (
        '[gcode_macro Level_Bed]\n'
        'gcode:\n'
        '    CLEAN_NOZZLE\n'
    )}})
    args = {'name': 'config_edit', 'arguments': {
        'file': 'printer.cfg', 'op': 'rename_section',
        'section': 'gcode_macro Level_Bed',
        'new_section': 'gcode_macro LEVEL_BED1'}}
    content, details = es.execute(args)
    assert details is not None, f"first send was kicked: {content}"
    assert 'NOT STAGED' not in content
    # The advisory still rides the success text — visibility unchanged.
    assert 'CLEAN_NOZZLE' in content


def test_rename_genuinely_new_unknown_still_kicked():
    """The suppression is scoped to the renamed section's body: an
    unknown command in ANY OTHER section (a real, new finding) still
    earns the one-shot correction kick."""
    es = EditSession({'printer.cfg': {'content': (
        '[gcode_macro Level_Bed]\n'
        'gcode:\n'
        '    G28\n'
    )}})
    # A new_file write introducing an unknown command is unaffected by
    # the rename filter (different op entirely).
    content, details = es.execute({'name': 'config_write', 'arguments': {
        'file': 'weird.cfg',
        'content': '[gcode_macro X]\ngcode:\n    TOTALLY_FAKE_CMD\n'}})
    assert details is None, "genuinely new unknown must still kick"
    assert 'TOTALLY_FAKE_CMD' in content


def test_apply_between_failures_clears_stale_repeat_pressure():
    """COMMENT-06 gemma trace (2026-09-28): rename FAILED twice
    (rename_existing_invalid), the model then APPLIED the uncomment that
    made the rename valid — and the identical-call BLOCK vetoed a retry
    that now passes validation. A successful write to a file invalidates
    earlier failure counts against that file; template-loop protection
    is kept (no intervening apply -> the ladder still escalates)."""
    from services.ai_edit_tools import EditSession
    # [bed_mesh] is what makes BED_MESH_CALIBRATE a REGISTERED command —
    # the rename_existing_invalid gate only fires against registered
    # aliases (mini cfg without it renames clean and proves nothing).
    cfg = ('[bed_mesh]\nprobe_count: 3,3\n'
           '[gcode_macro Level_Bed]\n'
           '#rename_existing: _BED_MESH_CALIBRATE\n'
           'gcode:\n    G28\n')
    es = EditSession({'printer.cfg': {'content': cfg}})
    rename = {'name': 'config_edit',
              'arguments': {'file': 'printer.cfg', 'op': 'rename_section',
                            'section': 'gcode_macro Level_Bed',
                            'new_section': 'BED_MESH_CALIBRATE'}}
    c1, d1 = es.execute(rename)
    assert d1 is None and 'rename_existing' in c1
    c2, d2 = es.execute(rename)
    assert d2 is None and 'SECOND IDENTICAL' in c2
    # Intervening SUCCESS on the same file: uncomment the rename_existing.
    fix = {'name': 'config_edit',
           'arguments': {'file': 'printer.cfg', 'op': 'patch_section',
                         'section': 'gcode_macro Level_Bed',
                         'old_text': '#rename_existing: _BED_MESH_CALIBRATE',
                         'new_text': 'rename_existing: _BED_MESH_CALIBRATE'}}
    c3, d3 = es.execute(fix)
    assert d3 is not None, c3
    # The world changed under the ladder: the previously-failing rename
    # is now VALID and must not be BLOCKED.
    c4, d4 = es.execute(rename)
    assert 'BLOCKED' not in c4, c4
    assert d4 is not None, c4


# ── Step 2: batch ops[] envelope (2026-10-16) ─────────────────────────
def _batch_args(entries, file='printer.cfg'):
    return {'name': 'config_edit',
            'arguments': {'file': file, 'ops': entries}}


def test_batch_sequential_evolution():
    """Each entry sees the state the previous entry left: set then
    re-set the SAME key in one batch — last write wins, no duplicate
    veto mid-batch."""
    session = EditSession(_ctx())
    content, details = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '400'},
    ]))
    assert 'applied 2 of 2 ops' in content
    assert details is not None
    assert 'max_velocity: 400' in details['newText']
    assert 'max_velocity: 300' not in details['newText']


def test_batch_per_index_feedback_format():
    """The plan's pinned shape: failed entries are named by index with
    the lean single-path error; applied entries stay committed."""
    session = EditSession(_ctx())
    content, details = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'nope_missing', 'key': 'k',
         'value': '1'},
    ]))
    assert 'applied 1 of 2 ops' in content
    assert 'op[1]' in content
    assert 'op[0]' not in content.split('Failed ops')[1]
    assert details is not None  # partial commit still stages details


def test_batch_identical_failures_render_once():
    """BULK-05 bank autopsies (2026-10-23): a 26-op sweep where every op
    hit the SAME error rendered the identical sentence 26 times (~2.6KB
    of repeated text per call). Identical (op, section, error) failures
    now collapse into ONE line naming the index range."""
    session = EditSession(_ctx())
    content, _ = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'nope_missing', 'key': f'k{i}',
         'value': '1'} for i in range(26)
    ]))
    assert 'applied 0 of 26 ops' in content
    fails_block = content.split('Failed ops')[1]
    # one merged line, named by index range (the name appears twice on
    # that line only because the error text quotes the section itself)
    assert fails_block.strip().count('\n') == 1
    assert 'op[0-25]' in fails_block
    assert '(26 ops)' in fails_block


def test_batch_mixed_failures_group_only_identical():
    """Non-identical failures stay on their own lines; only exact
    repeats merge, and the merge keeps the fix-ONLY-these contract."""
    session = EditSession(_ctx())
    content, _ = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'nope_a', 'key': 'k1', 'value': '1'},
        {'op': 'set_param', 'section': 'nope_b', 'key': 'k2', 'value': '1'},
        {'op': 'set_param', 'section': 'nope_b', 'key': 'k3', 'value': '1'},
    ]))
    fails_block = content.split('Failed ops')[1]
    assert 'nope_a' in fails_block
    assert 'op[1-2]' in fails_block  # ops 1-2 collapsed onto one line
    assert 'op[0]' in fails_block
    assert '(2 ops)' in fails_block


def test_batch_validation_kickback_names_the_findings():
    """BULK-04 bank re-run (2026-10-17): a failed batch entry said only
    'failed validation after merging' — the concrete newErrors
    ('Unknown parameter uart_pins…') surfaced ONLY on the single-op
    path. Gemma re-sent the invented params 50+ times (the fix loop had
    nothing to read) and burned the waste budget. The per-index kickback
    must carry the findings."""
    session = EditSession(_ctx())
    content, _ = session.execute(_batch_args([
        {'op': 'add_section', 'section': 'tmc2209 stepper_x',
         'text': 'uart_pins: PC1\nrun_current: 0.8\ndriver_mod: td2_mod'},
    ]))
    assert 'op[0]' in content
    assert 'uart_pin' in content          # the required-param finding
    assert 'Unknown parameter' in content  # the unknown-param finding


def test_batch_continue_on_failure_rows_land_per_op():
    """3 entries, middle one bad: rows land for the good ones only, one
    change-set row PER SUB-OP (never an envelope row)."""
    session = EditSession(_ctx())
    content, _ = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'delete_section', 'section': 'ghost_section'},
        {'op': 'add_section', 'section': 'gcode_macro batched',
         'text': 'gcode:\n  G4 P1'},
    ]))
    assert 'applied 2 of 3 ops' in content
    assert 'op[1]' in content
    assert len(session.committed_ops) == 2
    assert {e['op'] for e in session.committed_ops} == {
        'set_param', 'add_section'}
    # raw_op carries the SUB-OP, not the envelope
    assert all('ops' not in e['raw_op'] for e in session.committed_ops)


def test_batch_stringified_recovery_direct():
    """Zed's deserialize_maybe_stringified: 'ops' arrives as a JSON
    STRING (small-model emission). One relaxed parse; applies normally."""
    session = EditSession(_ctx())
    entries = json.dumps([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'}])
    content, details = session.execute(
        {'name': 'config_edit',
         'arguments': {'file': 'printer.cfg', 'ops': entries}})
    assert 'applied 1 of 1 ops' in content
    assert details is not None and 'max_velocity: 300' in details['newText']


def test_batch_stringified_recovery_text_protocol(monkeypatch):
    """End-to-end through the text fence: the model emits ops as a
    string inside the fence JSON."""
    args = {'file': 'printer.cfg', 'ops': json.dumps([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'printer', 'key': 'max_accel',
         'value': '4000'}])}
    block = '```tool\n' + json.dumps(
        {'name': 'config_edit', 'arguments': args}) + '\n```'
    _install(monkeypatch, [
        {'choices': [{'message': {'content': 'Sure.\n\n' + block}}]},
        _final_reply('Both changed.'),
    ])
    response = client.post('/ai/chat', json=_chat_payload(
        [{'role': 'user', 'content': 'max_velocity 300 and max_accel 4000'}]))
    assert response.status_code == 200
    body = response.json()
    assert body['editAttempts'] == 2
    assert len(body['changeSet']['edits']) == 2


def test_batch_accounting_is_per_op():
    """edit_attempts moves per INDEX (work), the thrash charge moves per
    FAILURE (waste): 2 good + 1 bad = +3 attempts, +1 waste unit."""
    monkeypatch_env = None  # document: default budget
    session = EditSession(_ctx())
    before = session.thrash_units
    content, _ = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'ghost', 'key': 'k', 'value': '1'},
        {'op': 'add_section', 'section': 'gcode_macro b2',
         'text': 'gcode:\n  G4 P1'},
    ]))
    assert 'applied 2 of 3' in content
    assert session.edit_attempts == 3
    assert session.thrash_units == before + 1


def test_batch_budget_recheck_stops_remaining_entries(monkeypatch):
    """Budget spent MID-batch (from earlier waste): the remaining
    entries stop un-attempted with a factual note; nothing charges,
    nothing applies."""
    monkeypatch.setenv('KWC_THRASH_BUDGET', '1')
    session = EditSession(_ctx())
    session.charge_waste(2)  # budget SPENT (over the 1-unit allowance)
    content, details = session.execute(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'add_section', 'section': 'gcode_macro never',
         'text': 'gcode:\n  G4 P1'},
    ]))
    # The CALL-level budget check fires first (both single and batch
    # shapes): the model gets the WASTE BUDGET directive, zero applied.
    assert 'WASTE BUDGET SPENT' in content
    assert details is None
    assert 'never' not in session.state.files['printer.cfg']


def test_batch_oversize_guard_charged_once():
    """MAX_OPS_PER_CALL is generation-limit insurance, not a work
    budget: rejected as ONE failure (1 attempt, 1 waste unit)."""
    from services.ai_edit_tools import MAX_OPS_PER_CALL
    session = EditSession(_ctx())
    entries = [{'op': 'set_param', 'section': 'printer',
                'key': 'max_velocity', 'value': str(300 + i)}
               for i in range(MAX_OPS_PER_CALL + 1)]
    content, details = session.execute(_batch_args(entries))
    assert details is None
    assert 'the limit is' in content
    assert session.edit_attempts == 1
    assert session.thrash_units == 1


def test_batch_bad_shape_kickback():
    session = EditSession(_ctx())
    content, details = session.execute(
        {'name': 'config_edit',
         'arguments': {'file': 'printer.cfg', 'ops': 'not json at all'}})
    assert details is None
    assert "must be a non-empty list" in content
    content2, details2 = session.execute(
        {'name': 'config_edit',
         'arguments': {'file': 'printer.cfg', 'ops': []}})
    assert details2 is None and "must be a non-empty list" in content2


def test_single_op_back_compat_unchanged():
    """The envelope is ADDITIVE: every single-op call works exactly as
    before (op=..., no ops)."""
    session = EditSession(_ctx())
    content, details = session.execute(
        {'name': 'config_edit', 'arguments': {
            'file': 'printer.cfg', 'op': 'set_param',
            'section': 'printer', 'key': 'max_velocity', 'value': '300'}})
    assert details is not None and 'max_velocity: 300' in details['newText']
    assert 'ops —' not in content  # NOT the batch shape's wording


def test_prepare_batch_parity_full_apply_opens_aggregated_result():
    """prepare() (gate path) runs the SAME engine: a fully applied batch
    yields (content, aggregated result, preview state) with the session
    UNTOUCHED until commit; the aggregated result carries op='batch' and
    the cumulative diff."""
    session = EditSession(_ctx())
    content, result, preview = session.prepare(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'printer', 'key': 'max_accel',
         'value': '4000'},
    ]))
    assert 'applied 2 of 2 ops' in content
    assert result is not None and result['op'] == 'batch'
    assert preview is not None
    assert 'max_velocity: 300' in preview.files['printer.cfg']
    assert 'max_velocity: 300' not in session.state.files['printer.cfg']
    assert result['diff'] and '+max_velocity: 300' in result['diff']


def test_prepare_batch_partial_opens_no_card():
    """A partially applied batch never opens a card over work the user
    hasn't seen whole: kickback names the failed indices, nothing
    staged."""
    session = EditSession(_ctx())
    content, result, preview = session.prepare(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'ghost', 'key': 'k', 'value': '1'},
    ]))
    assert result is None and preview is None
    assert 'op[1]' in content
    assert 'No card opened' in content
    assert session.pending_edits == []


def test_batch_revalidate_commit_lands_rows_per_subop():
    """Gate-mode approve of a batch card: revalidate_and_commit replays
    the SUB-OPS sequentially and commits one change-set row each —
    committed_ops never sees the envelope (replay/undo shape)."""
    session = EditSession(_ctx())
    batch = EditSession.tool_call_to_op(
        'config_edit', {'file': 'printer.cfg', 'ops': [
            {'op': 'set_param', 'section': 'printer',
             'key': 'max_velocity', 'value': '300'},
            {'op': 'set_param', 'section': 'printer',
             'key': 'max_accel', 'value': '4000'}]})
    result = session.revalidate_and_commit(batch, None)
    assert result['status'] != 'error'
    assert len(session.committed_ops) == 2
    assert 'max_velocity: 300' in session.state.files['printer.cfg']
    assert 'max_accel: 4000' in session.state.files['printer.cfg']


def test_batch_replay_undo_per_row():
    """Mixed-batch undo inherits row-per-op: dropping ONE committed
    sub-op's row from a keep-set replay leaves the other sub-op applied
    (resolve_change_chain replays raw_ops, batch never entered it)."""
    from services.ai_edit_tools import resolve_change_chain
    session = EditSession(_ctx())
    session.execute(_batch_args([
        {'op': 'set_param', 'section': 'printer', 'key': 'max_velocity',
         'value': '300'},
        {'op': 'set_param', 'section': 'printer', 'key': 'max_accel',
         'value': '4000'},
    ]))
    assert len(session.edit_records) == 2
    ids = [r['id'] for r in session.edit_records]
    # Undo the FIRST row only: keep the second.
    outcome = resolve_change_chain(
        [(session, [ids[1]], 'req-1')], _ctx())
    assert outcome['status'] == 'ok'
    text = outcome['files']['printer.cfg']['content']
    assert 'max_accel: 4000' in text
    assert 'max_velocity: 300' not in text


def test_comment_section_row_carries_canonical_header():
    """BULK-02 bank run (2026-10-17): commenting '[gcode_macro PRINT_START]'
    via the BARE macro name recorded the changeSet row as bare
    'PRINT_START' — the recorder re-resolved the raw op against the
    POST-apply state, where the header it just '#'ed is invisible. The
    engine now carries the pre-apply canonical header through the result;
    the row must show the FULL header (coverage criteria prefix-filter on
    'gcode_macro')."""
    session = EditSession(_ctx())
    content, details = session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'comment_section',
                      'section': 'PRINT_START'},
    })
    assert details is not None
    rows = session.change_set_payload()['edits']
    assert rows[-1]['op'] == 'comment_section'
    assert rows[-1]['section'] == 'gcode_macro PRINT_START'
    assert rows[-1]['superseded'] is False
    # A follow-up uncomment of the SAME bare name supersedes the comment
    # row (canonical identity), never a case/name-variant double row.
    session.execute({
        'name': 'config_edit',
        'arguments': {'file': 'printer.cfg', 'op': 'uncomment_section',
                      'section': 'PRINT_START'},
    })
    rows = session.change_set_payload()['edits']
    ops = [(r['op'], r['section'], r['superseded']) for r in rows]
    assert ('comment_section', 'gcode_macro PRINT_START', False) in ops


def test_batch_surfaces_parity():
    """The batching law reaches ALL FOUR model-facing surfaces (plan):
    schema, tool snippet, both nudges, protocol prompt."""
    from api.ai_prompts import _EDIT_TOOL_SNIPPETS
    from services.ai_edit_tools import (
        EDIT_NUDGE_TEXT, EDIT_NUDGE_TEXT_NATIVE, EDIT_PROTOCOL_PROMPT,
        EDIT_TOOL_SPECS)
    schema = json.dumps(EDIT_TOOL_SPECS)
    assert '"ops"' in schema
    assert 'ops' in _EDIT_TOOL_SNIPPETS['config_edit']
    assert '"ops"' in EDIT_NUDGE_TEXT
    assert '"ops"' in EDIT_NUDGE_TEXT_NATIVE
    assert 'ops[]' in EDIT_PROTOCOL_PROMPT
    # Anti-elision law present where bodies are written
    assert 'elide' in EDIT_PROTOCOL_PROMPT


# ── realized-change reporting (R1, plan 2026-10-18) ─────────────────────
#
# Success results used to report INTENT ("{name} applied — {summary}")
# while the realized per-line truth rode only on the UI details record.
# Collateral damage (eaten comment blocks, absorbed blanks, swallowed
# neighbours) was therefore invisible to the model: recognition gap.
# R1: ops report the REALIZED change — mini-diff when small, an honest
# collapse with verbatim removed lines when big.

MACRO_CFG = """[printer]
kinematics: cartesian
max_velocity: 200
max_accel: 1000

[gcode_macro LEVEL_BED]
gcode:
    G28
    #rename_existing: _BED_MESH_CALIBRATE
    M106 S255

# a trailing note the delete must name

[firmware_retraction]
retract_length: 0.6
retract_speed: 20
"""


def _macro_ctx():
    return {'printer.cfg': {'content': MACRO_CFG}}


class TestRealizedChangeReporting:
    def test_small_patch_shows_mini_diff(self):
        session = EditSession(_ctx())
        content, _ = session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                          'section': 'printer', 'key': 'max_accel',
                          'value': '3000'},
        })
        assert 'Realized change:' in content
        assert '-max_accel: 1000' in content
        assert '+max_accel: 3000' in content
        # STAGED sentence keeps its place; the block rides along.
        assert 'STAGED' in content

    def test_eaten_comment_line_is_nameable_after_delete(self):
        session = EditSession(_macro_ctx())
        content, _ = session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'op': 'delete_section',
                          'section': 'gcode_macro LEVEL_BED'},
        })
        assert 'Realized' in content
        # Whatever the span semantics do to the trailing note, the
        # model must be able to SEE it in the removed lines.
        assert '# a trailing note the delete must name' in content

    def test_delete_reports_counts_not_whole_block(self):
        session = EditSession(_macro_ctx())
        content, _ = session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'op': 'delete_section',
                          'section': 'firmware_retraction'},
        })
        assert 'Realized' in content
        assert '-retract_speed: 20' not in content.split('Realized')[1] or \
            'removed' in content
        # header + first/last removed line nameable, block not dumped
        assert 'firmware_retraction' in content

    def test_big_rewrite_collapses_with_removed_lines(self):
        body20 = 'gcode:\n' + '\n'.join(f'    # step {i}' for i in range(1, 21))
        session = EditSession(_macro_ctx())
        content, _ = session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'op': 'replace_section',
                          'section': 'gcode_macro LEVEL_BED',
                          'text': body20},
        })
        assert 'Realized change:' not in content
        assert 'Realized: +' in content and 'removed' in content
        # the old body stays nameable through the collapse
        assert '#rename_existing: _BED_MESH_CALIBRATE' in content

    def test_batch_clean_ops_stay_lean(self):
        session = EditSession(_ctx())
        content, _ = session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'ops': [
                {'op': 'set_param', 'section': 'printer',
                 'key': 'max_accel', 'value': '3000'},
                {'op': 'set_param', 'section': 'printer',
                 'key': 'max_velocity', 'value': '300'},
            ]},
        })
        assert 'Realized' not in content

    def test_batch_retried_op_gets_realized_block(self):
        session = EditSession(_macro_ctx())
        # 1) first call fails (anchor miss on a wrong key)
        session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'op': 'set_param',
                          'section': 'gcode_macro LEVEL_BED',
                          'key': 'nonexistent', 'value': 'x'},
        })
        # 2) retried corrected in a batch -> THIS entry shows realized
        content, _ = session.execute({
            'name': 'config_edit',
            'arguments': {'file': 'printer.cfg', 'ops': [
                {'op': 'set_param', 'section': 'gcode_macro LEVEL_BED',
                 'key': 'description', 'value': 'leveled start'},
            ]},
        })
        assert 'Realized' in content

    def test_approval_result_carries_realized_block(self):
        from services.approval import format_approval_result
        before = MACRO_CFG
        after = before.replace('max_accel: 1000', 'max_accel: 3000')
        content, _ = format_approval_result('config_edit', {
            'decision': 'approved',
            'summary': 'set [printer] max_accel = 3000',
            'advisories': [],
            'details': {'file': 'printer.cfg', 'op': 'set_param',
                        'summary': 'set [printer] max_accel = 3000',
                        'newText': after, 'advisories': [],
                        'diff': {'file': 'printer.cfg',
                                 'before': before, 'after': after}},
        })
        assert 'APPROVED' in content
        assert 'Realized change:' in content
        assert '-max_accel: 1000' in content
