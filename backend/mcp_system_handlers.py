"""Live-context MCP handlers: connected devices, section schema, klippy status

Split out of mcp_server.py (LF-B2). Methods are byte-identical except that
references to mcp_server module globals go through _mcp.<name>, so test
monkeypatches on mcp_server stay live (no compat re-exports).
"""
from __future__ import annotations

from typing import Any

import mcp_server as _mcp


class McpSystemHandlers:
    def _handle_list_connected_devices(self, args: dict[str, Any]) -> str:
        """Serial/CAN devices — the same data as the comm-line dropdowns."""
        import services.native_services as ns

        scan_uuids = bool(args.get("scan_can_uuids", True))
        devices = ns.get_all_devices()

        parts: list[str] = ["# Connected devices\n"]

        usb = devices.get("usb_serial", [])
        parts.append(f"## USB serial ({len(usb)})")
        if usb:
            for d in usb:
                by_id = d.get("by_id") or d["path"]
                parts.append(f"- {d['description']} → {by_id}")
            parts.append(
                "Use the /dev/serial/by-id/ path as the [mcu] serial: value."
            )
        else:
            parts.append("- none detected")
        parts.append("")

        uart = devices.get("uart", [])
        parts.append(f"## UART ({len(uart)})")
        if uart:
            for d in uart:
                parts.append(f"- {d['path']} ({d['description']})")
        else:
            parts.append("- none detected")
        parts.append("")

        can = devices.get("can", [])
        parts.append(f"## CAN interfaces ({len(can)})")
        if not can:
            parts.append("- none detected")
        for iface in can:
            bitrate = iface.get("bitrate")
            extra = f", {bitrate} bps" if bitrate else ""
            parts.append(f"- {iface['name']} ({iface.get('state', 'unknown')}{extra})")
            if scan_uuids:
                query = ns.query_canbus_uuids(iface["name"])
                if query.get("error"):
                    parts.append(f"  UUID scan: {query['error']}")
                elif query.get("uuids"):
                    for uuid in query["uuids"]:
                        parts.append(f"  canbus_uuid: {uuid}")
                else:
                    parts.append("  UUID scan: no Klipper CAN nodes answered")
        parts.append(
            "\nFor a [mcu_canbus]-style device use canbus_uuid: <uuid> with "
            "interface: <can0>."
            if scan_uuids and can else
            "\nSet scan_can_uuids=true (default) to probe interfaces for Klipper CAN UUIDs."
        )
        return "\n".join(parts)

    def _handle_get_section_schema(self, args: dict[str, Any]) -> str:
        """Typed parameter spec for one or more sections from config_schema."""
        from parser.config_schema import get_all_section_types, get_section_def

        raw_single = str(args.get("section") or args.get("section_name") or "").strip()
        sections_raw = args.get("sections")
        names: list[str] = []
        if sections_raw:
            names = self._coerce_name_list(sections_raw)
        if raw_single:
            names.insert(0, raw_single.strip("[]"))
        if not names:
            return (
                "Please provide a section (section='bed_mesh') or "
                "sections=['bed_mesh', 'input_shaper']."
            )

        parts: list[str] = []
        for raw in names:
            key = raw.strip("[]").strip()
            sec = get_section_def(key)
            if sec is None:
                import difflib

                close = difflib.get_close_matches(key, get_all_section_types(), n=3)
                hint = f" Close matches: {', '.join(close)}." if close else ""
                parts.append(
                    f"'{key}' is not a known section type.{hint} Use "
                    "list_config_reference_sections for the full list.\n"
                )
                continue

            header = f"## [{sec.section_type}] — {sec.display_name}"
            meta_bits: list[str] = []
            if sec.is_named:
                ref = f" (a {sec.name_references})" if sec.name_references else ""
                meta_bits.append(f"named section{ref}: write [{sec.section_type} your_name]")
            if sec.max_instances == 1:
                meta_bits.append("only ONE instance allowed across the config")
            elif sec.max_instances > 1:
                meta_bits.append(f"max {sec.max_instances} instances")
            if sec.requires:
                meta_bits.append("requires sections: " + ", ".join(f"[{r}]" for r in sec.requires))
            if sec.description:
                meta_bits.append(sec.description)

            parts.append(header)
            for bit in meta_bits:
                parts.append(f"- {bit}")
            if sec.params:
                parts.append(f"\nParameters ({len(sec.params)}):")
                for p in sec.params:
                    bits = [p.param_type.value]
                    if p.required:
                        bits.append("required")
                    if p.default not in (None, ""):
                        bits.append(f"default: {p.default}")
                    if p.enum_values:
                        bits.append("one of: " + ", ".join(p.enum_values))
                    bounds: list[str] = []
                    if p.min_val is not None:
                        bounds.append(f">= {p.min_val}")
                    if p.max_val is not None:
                        bounds.append(f"<= {p.max_val}")
                    if p.strict_above is not None:
                        bounds.append(f"> {p.strict_above} (strict)")
                    if p.strict_below is not None:
                        bounds.append(f"< {p.strict_below} (strict)")
                    if bounds:
                        bits.append(" / ".join(bounds) + (f" {p.unit}" if p.unit else ""))
                    if p.rel_above:
                        bits.append(f"must be > {p.rel_above}")
                    if p.rel_below:
                        bits.append(f"must be < {p.rel_below}")
                    if p.rel_between:
                        bits.append(f"between {p.rel_between[0]} and {p.rel_between[1]}")
                    if p.rel_min:
                        bits.append(f">= {p.rel_min}")
                    if p.rel_max:
                        bits.append(f"<= {p.rel_max}")
                    line = f"- {p.name} ({'; '.join(bits)})"
                    if p.description:
                        line += f" — {p.description}"
                    parts.append(line)
            else:
                parts.append("- (no parameters)")
            parts.append("")

        return "\n".join(parts)

    def _handle_get_klippy_status(self, args: dict[str, Any]) -> str:
        """Live klippy state + print state; failure context auto-attaches."""
        import services.native_services as ns

        include_excerpt = bool(args.get("include_log_excerpt", False))
        section_name = str(args.get("section_name") or "").strip() or None
        error_text = str(args.get("error_text") or "").strip() or None

        try:
            status = ns.query_klipper_status()
        except FileNotFoundError as exc:
            # Klipper not reachable — still try the log; it survives crashes.
            excerpt = ""
            try:
                log = ns.get_klippy_log_excerpt(
                    section_name=section_name, error_text=error_text
                )
                excerpt = log.get("excerpt") or ""
            except (RuntimeError, OSError):
                pass
            parts = [
                f"Klipper is not responding: {exc}",
                "Klipper may be stopped or failing at startup.",
            ]
            if excerpt:
                parts.append(f"\n## klippy.log excerpt\n```\n{excerpt}\n```")
            return "\n".join(parts)
        except RuntimeError as exc:
            return f"Klipper status query failed: {exc}"

        state = status.get("state", "unknown")
        parts = [f"Klipper state: {state}"]
        if status.get("state_message"):
            parts.append(f"State message: {status['state_message']}")

        if status.get("is_printing"):
            name = status.get("print_filename") or "a job"
            parts.append(
                f"⚠️ An ACTIVE print is running ({name}, "
                f"state: {status.get('print_state')}). A FIRMWARE_RESTART or "
                "config apply will interrupt it — warn the user first."
            )

        recent = status.get("recent_errors") or []
        if recent:
            parts.append(f"\n## Recent klippy errors ({len(recent)})")
            for err in recent[:8]:
                parts.append(f"- {err}")

        want_excerpt = include_excerpt or (state != "ready")
        if want_excerpt and not error_text and status.get("state_message"):
            error_text = status["state_message"]
        if want_excerpt:
            try:
                log = ns.get_klippy_log_excerpt(
                    section_name=section_name, error_text=error_text
                )
                if log.get("excerpt"):
                    matched = log.get("matched_on") or "recent"
                    parts.append(
                        f"\n## klippy.log excerpt (matched: {matched}, "
                        f"from {log.get('log_path')})\n```\n{log['excerpt']}\n```"
                    )
            except (RuntimeError, OSError) as exc:
                parts.append(f"\n(klippy.log excerpt unavailable: {exc})")

        return "\n".join(parts)
