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


@pytest.fixture(autouse=True)
def _no_native_tools_probes(monkeypatch):
    monkeypatch.setattr(ai_routes, '_spawn_native_tools_probe',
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
