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
    from parser import validator
    import main

    monkeypatch.setattr(
        native_routes, "_stored_config_root", lambda: str(_make_cfg_dir(tmp_path))
    )
    validator._compile_macro_template.cache_clear()

    main._warm_native_read_caches()

    assert validator._compile_macro_template.cache_info().currsize > 0, (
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
