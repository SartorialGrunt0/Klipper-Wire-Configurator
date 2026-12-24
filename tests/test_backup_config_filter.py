"""Backup config file filtering.

Klipper's SAVE_CONFIG writes timestamped backups (printer-YYYYMMDD_HHMMSS.cfg)
into the config directory. KWC treats those as noise everywhere configs are
listed: the native listing endpoint (native_services.list_config_files) and
the MCP user-config tools (list_user_configs, search_user_configs,
read_user_config via _resolve_user_config_file).
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import mcp_server  # noqa: E402
from services.native_services import is_backup_config_file, list_config_files  # noqa: E402


# ── is_backup_config_file unit tests ────────────────────────────


def test_matches_klipper_save_config_backup():
    assert is_backup_config_file("printer-20250810_142619.cfg")


def test_matches_case_insensitively():
    assert is_backup_config_file("PRINTER-20250810_142619.CFG")


def test_matches_paths_by_basename():
    assert is_backup_config_file("backups/printer-20250810_142619.cfg")
    assert is_backup_config_file("config/backup/printer-20250810_142619.cfg")


def test_rejects_regular_configs():
    for name in ("printer.cfg", "aux_fan.cfg", "macros.cfg", "PIS.cfg"):
        assert not is_backup_config_file(name)


def test_rejects_lookalike_names():
    # No underscore-time component, wrong date width, wrong extension, and
    # example-config naming (printer-<model>-<year>.cfg) must not match.
    for name in (
        "printer-20250810.cfg",
        "printer-2025081_142619.cfg",
        "printer-20250810_142619.bak",
        "printer-voron-2021.cfg",
        "printer-voron2-350.cfg",
    ):
        assert not is_backup_config_file(name)


# ── list_config_files (native listing endpoint) ─────────────────


def test_list_config_files_excludes_backups(tmp_path):
    (tmp_path / "printer.cfg").write_text("[printer]\n")
    (tmp_path / "aux_fan.cfg").write_text("[fan_generic Aux_Fan]\n")
    (tmp_path / "printer-20250810_142619.cfg").write_text("[printer]\n")
    (tmp_path / "backup").mkdir()
    (tmp_path / "backup" / "printer-20250901_120000.cfg").write_text("[printer]\n")

    names = [f["name"] for f in list_config_files(str(tmp_path))]

    assert "printer.cfg" in names
    assert "aux_fan.cfg" in names
    assert "printer-20250810_142619.cfg" not in names
    assert "backup/printer-20250901_120000.cfg" not in names


# ── MCP user-config tools ───────────────────────────────────────


def _make_server_with_configs(tmp_path):
    """McpServer whose local user-config dir contains a backup file."""
    docs = tmp_path / "docs"
    docs.mkdir()
    server = mcp_server.McpServer(index=mcp_server.DocIndex(docs_dir=docs))
    server.index.load()
    configs = tmp_path / "user_configs"
    configs.mkdir()
    (configs / "printer.cfg").write_text("[printer]\n# main config\n")
    (configs / "printer-20250810_142619.cfg").write_text("[printer]\n# main config\n")
    mcp_server.LOCAL_CONFIGS_DIR = configs
    return server


def _call_tool(server, name, arguments):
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


def test_list_user_configs_excludes_backups(tmp_path):
    server = _make_server_with_configs(tmp_path)
    out = _call_tool(server, "list_user_configs", {})
    assert "printer.cfg" in out
    assert "printer-20250810_142619.cfg" not in out


def test_search_user_configs_excludes_backups(tmp_path):
    server = _make_server_with_configs(tmp_path)
    # "main" hits the content of both files; only printer.cfg may surface.
    out = _call_tool(server, "search_user_configs", {"query": "main"})
    assert "printer.cfg" in out
    assert "printer-20250810_142619.cfg" not in out


def test_read_user_config_cannot_target_backup(tmp_path):
    server = _make_server_with_configs(tmp_path)
    out = _call_tool(server, "read_user_config", {"filename": "printer-20250810_142619.cfg"})
    assert "not found" in out.lower()
    # Normal configs remain readable.
    out2 = _call_tool(server, "read_user_config", {"filename": "printer.cfg"})
    assert "[printer]" in out2


# ── canonical user-config inventory precedence (D-02) ───────────

from services.native_services import iter_user_config_files  # noqa: E402


def test_iter_user_config_files_local_first_canonical_order(tmp_path):
    """The single inventory iterator owns root precedence (imported local
    dir FIRST, system dir second — the order the read resolver serves in),
    the backup filter, sorted per-root order, and the per-root labels."""
    local = tmp_path / "user_configs"
    system = tmp_path / "system_config"
    (local / "sub").mkdir(parents=True)
    system.mkdir()
    (local / "shared.cfg").write_text("LOCAL")
    (local / "sub" / "nested.cfg").write_text("NESTED")
    (local / "printer-20250810_142619.cfg").write_text("BAK")
    (system / "shared.cfg").write_text("SYSTEM")
    (system / "native.cfg").write_text("NATIVE")
    (system / "printer-20250901_120000.cfg").write_text("BAK2")

    files = list(iter_user_config_files(scan_dir=local, system_path=system))
    assert files == [
        (local / "shared.cfg", "shared.cfg", "imported"),
        (local / "sub" / "nested.cfg", "sub/nested.cfg", "imported"),
        (system / "native.cfg", "native.cfg", "pi-native"),
        (system / "shared.cfg", "shared.cfg", "pi-native"),
    ]


def test_iter_user_config_files_skips_missing_and_none_roots(tmp_path):
    system = tmp_path / "system_config"
    system.mkdir()
    (system / "a.cfg").write_text("A")
    assert list(iter_user_config_files(
        scan_dir=tmp_path / "missing", system_path=system,
    )) == [(system / "a.cfg", "a.cfg", "pi-native")]
    assert list(iter_user_config_files(scan_dir=None, system_path=None)) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses mode bits")
def test_iter_user_config_files_warns_and_skips_unreadable_root(tmp_path, caplog):
    """A REAL unreadable (mode 000) root is skipped WITH a warning.
    Path.rglob swallows PermissionError and returns [] (pathlib probe),
    so os.walk's onerror is what keeps the diagnostic alive."""
    system = tmp_path / "system_config"
    system.mkdir()
    (system / "a.cfg").write_text("A")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "hidden.cfg").write_text("H")
    bad.chmod(0)
    try:
        with caplog.at_level("WARNING"):
            files = list(iter_user_config_files(scan_dir=bad, system_path=system))
    finally:
        bad.chmod(0o755)
    assert files == [(system / "a.cfg", "a.cfg", "pi-native")]
    assert any(
        "iter_user_config_files: skipping unreadable path" in rec.message
        for rec in caplog.records
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses mode bits")
def test_iter_user_config_files_warns_unreadable_subdir_keeps_readable_files(
    tmp_path, caplog,
):
    root = tmp_path / "root"
    locked = root / "locked"
    locked.mkdir(parents=True)
    (root / "ok.cfg").write_text("O")
    (locked / "x.cfg").write_text("X")
    locked.chmod(0)
    try:
        with caplog.at_level("WARNING"):
            files = list(iter_user_config_files(scan_dir=root))
    finally:
        locked.chmod(0o755)
    assert [(path.name, rel) for path, rel, _ in files] == [("ok.cfg", "ok.cfg")]
    assert any(
        "iter_user_config_files: skipping unreadable path" in rec.message
        for rec in caplog.records
    )


def test_listing_search_and_resolution_agree_on_duplicate_name(tmp_path, monkeypatch):
    """Law: for a filename present in BOTH roots, the read resolver, the
    listing, and the search must all serve the SAME file (the imported local
    one — resolver precedence)."""
    local = tmp_path / "user_configs"
    system = tmp_path / "system_config"
    local.mkdir()
    system.mkdir()
    (local / "printer.cfg").write_text(
        "[printer]\nquadrature LOCAL_ONLY_MARKER: 1\n")
    (system / "printer.cfg").write_text(
        "[printer]\nquadrature SYSTEM_ONLY_MARKER: 1\n")
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", local)
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: system)
    docs = tmp_path / "docs"
    docs.mkdir()
    server = mcp_server.McpServer(index=mcp_server.DocIndex(docs_dir=docs))
    server.index.load()

    read_out = _call_tool(server, "read_user_config", {"filename": "printer.cfg"})
    assert "LOCAL_ONLY_MARKER" in read_out
    assert "SYSTEM_ONLY_MARKER" not in read_out

    list_out = _call_tool(server, "list_user_configs", {})
    assert "printer.cfg  (imported)" in list_out
    assert "printer.cfg  (pi-native)" not in list_out

    search_out = _call_tool(server, "search_user_configs", {"query": "quadrature"})
    assert "LOCAL_ONLY_MARKER" in search_out
    assert "SYSTEM_ONLY_MARKER" not in search_out
