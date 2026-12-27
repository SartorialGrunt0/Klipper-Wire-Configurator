"""Boot warm-up: the FIRST /config-files/read after service start should not
pay the cold caches (jinja macro compiles, board-detect reference scan).

Measured on the Pi (16-file Hotkey project): cold first read 1.38 s vs warm
0.16 s — the difference is `_compile_macro_template`'s LRU starting empty.
The fix is a daemon thread launched in the app lifespan that runs the SAME
loader/validator the read route uses, so the browser's first read lands on
warm caches. These tests pin that behavior.
"""
from pathlib import Path

WARM_MACRO = (
    "[gcode_macro WARM_PROBE]\n"
    "variable_x: 1\n"
    "gcode:\n"
    "    {% if params.A|int > 0 %}\n"
    "        G1 X{params.A}\n"
    "    {% endif %}\n"
)


def _make_cfg_dir(tmp_path: Path) -> Path:
    (tmp_path / "printer.cfg").write_text(WARM_MACRO)
    return tmp_path


def test_warm_populates_the_macro_compile_cache(tmp_path, monkeypatch):
    from api import native_routes
    from parser import gcode_scan
    import main

    monkeypatch.setattr(
        native_routes, "_stored_config_root", lambda: str(_make_cfg_dir(tmp_path))
    )
    gcode_scan._compile_macro_template.cache_clear()

    main._warm_native_read_caches()

    assert gcode_scan._compile_macro_template.cache_info().currsize > 0, (
        "warm-up ran but no macro template was compiled — the thread would "
        "buy nothing and the first read stays cold"
    )


def test_warm_is_silent_and_safe_when_there_is_nothing_to_read(tmp_path, monkeypatch):
    from api import native_routes
    import main

    monkeypatch.setattr(native_routes, "_stored_config_root", lambda: str(tmp_path))

    # No exception may escape: the warm-up is opportunistic and the real
    # request path stays the contract even when the host has no configs.
    main._warm_native_read_caches()


def test_warm_swallows_a_broken_config_dir(tmp_path, monkeypatch):
    """A hostile/broken root must never crash the daemon thread."""
    from api import native_routes
    import main

    monkeypatch.setattr(native_routes, "_stored_config_root", lambda: str(tmp_path))
    (tmp_path / "printer.cfg").write_bytes(b"\x00\x01\x02 not text \xff")

    main._warm_native_read_caches()  # must not raise


def test_warm_logs_its_failure(tmp_path, monkeypatch, caplog):
    """A warm-up that stops working must say so (PR #50 C1).

    The thread swallows every exception BY DESIGN (boot must never fail
    because of it) — but a silent swallow means a broken warm-up is
    indistinguishable from a machine with nothing to read: the first read
    is just quietly cold again. The swallow must therefore log.
    """
    import logging
    from api import native_routes
    import main

    monkeypatch.setattr(
        native_routes, "_stored_config_root", lambda: (_ for _ in ()).throw(OSError("hostile root"))
    )

    with caplog.at_level(logging.WARNING):
        main._warm_native_read_caches()  # must not raise

    assert any("warm" in r.getMessage().lower() for r in caplog.records), (
        "warm-up failed silently — nothing in the log says the head start is gone"
    )


def test_lifespan_launches_the_warm_thread(monkeypatch):
    """The warm function being correct is worthless if nothing starts it
    (PR #50 C2) — pin the lifespan wiring itself."""
    import time
    import main
    from fastapi.testclient import TestClient

    started = []
    monkeypatch.setattr(main, "_warm_native_read_caches", lambda: started.append(True))

    with TestClient(main.app):  # enters lifespan (startup + shutdown)
        pass

    deadline = time.time() + 2.0
    while not started and time.time() < deadline:
        time.sleep(0.01)
    assert started, "lifespan never launched the read-cache warm-up thread"
