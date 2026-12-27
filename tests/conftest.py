"""Suite-wide guard: the native-tools delta probe must never fire in tests.

The probe is a REAL fire-and-forget HTTP pair against the request's
endpoint; inside the suite that endpoint is a scripted fake, so a probe
would (a) consume scripted replies and (b) race the TestClient loop
shutdown. Tests of the probe/spawn machinery itself patch the spawn (or
the probe) explicitly — every other test gets the no-op here. Same
discipline as never letting platform checks into the request path.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.ai_routes as ai_routes  # noqa: E402
import main as backend_main  # noqa: E402
import api.ai_chat_proxy as ai_chat_proxy  # noqa: E402 (LF-B1 seam repoint)


@pytest.fixture(autouse=True)
def _no_native_tools_probes(monkeypatch):
    monkeypatch.setattr(ai_chat_proxy, '_spawn_native_tools_probe',
                        lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _no_startup_self_heal(monkeypatch):
    """The ASGI lifespan (with TestClient blocks only, in this
    starlette) runs a REAL sidebar self-heal: host discovery + a sidebar
    rebuild against whatever config layout this machine happens to have
    (integrity audit: hermeticity leak — results depended on the dev
    box's ~/printer_data). Patched suite-wide as a superset so no
    future with-block can leak; tests of the startup heal itself
    re-patch the real function (test_mainsail_sidebar) or call the
    service directly."""
    monkeypatch.setattr(backend_main, 'self_heal_sidebar',
                        lambda *a, **k: 'skipped(test)')


# ── Shared test factories (D-25) ────────────────────────────────────────

def make_config_dict(text: str, filename: str = "printer.cfg") -> dict:
    """Exactly what the frontend store sends: ConfigFile.to_dict() + raw_text."""
    from parser.config_parser import parse_config

    d = parse_config(text, filename).to_dict()
    d["raw_text"] = text
    return d


def make_project_body(files: dict[str, str]) -> dict:
    """The /validate-project request body built from raw config texts."""
    return {"config_files": [make_config_dict(t, fn) for fn, t in files.items()]}


def call_mcp_tool(server, name: str, arguments: dict) -> str:
    """Invoke an MCP tool via the JSON-RPC surface and return its text result."""
    response = server.handle_jsonrpc({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert response is not None
    assert "result" in response, response
    content = response["result"].get("content", [])
    return "\n".join(item.get("text", "") for item in content)


def isolate_mcp_dirs(tmp_path, *, config_examples: bool = False):
    """Point mcp_server's module-level config dirs at an isolated tmp_path.

    Suite convention is plain assignment (nothing restores it between tests;
    each test re-patches before use)."""
    import mcp_server

    mcp_server.LOCAL_CONFIGS_DIR = tmp_path / "user_configs"
    mcp_server._system_config_path = lambda: tmp_path / "system_config"
    if config_examples:
        mcp_server.CONFIG_EXAMPLES_DIR = tmp_path / "config"
        (tmp_path / "config").mkdir(parents=True, exist_ok=True)
