"""Moonraker HTTP queries.

Split out of ``services/native_services.py`` (LF-B6): base-URL / API-key resolution
and the print-status / klippy-state probes against Moonraker's HTTP API.
Settings resolve through ``native_services.load_settings`` so patches on that
owner stay live. Tests patch these symbols HERE.
"""
from __future__ import annotations

import os

import httpx
from typing import Any

from services import native_services


def _moonraker_base_urls() -> list[str]:
    env_url = os.environ.get("KWC_MOONRAKER_URL")
    candidates = [
        env_url,
        "http://127.0.0.1:7125",
        "http://localhost:7125",
    ]
    urls: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        normalized = candidate.rstrip("/")
        if normalized in seen:
            continue
        seen.add(normalized)
        urls.append(normalized)
    return urls


def _moonraker_api_key() -> str:
    """The Moonraker auth token: env override first, settings second."""
    env_key = os.environ.get("KWC_MOONRAKER_API_KEY", "").strip()
    if env_key:
        return env_key
    key = native_services.load_settings().get("moonraker_api_key")
    return key.strip() if isinstance(key, str) else ""


def _query_moonraker_print_status(timeout: float = 2.0) -> dict[str, Any]:
    """Query Moonraker for the active print state.

    Honesty rules (security-work 2.0/2.1), all measured failure modes:
    - 401 (locked-down Moonraker, [authorization] with trusted_clients
      not covering us) → print_state 'unknown' + moonraker_auth_required;
      attaching the configured X-Api-Key avoids this on healthy setups.
    - EMPTY status dict, an empty print_stats, a non-401 HTTP error
      (403/5xx from a fronting proxy), or a non-JSON body → 'unknown':
      Moonraker ANSWERED and the state is unreadable, which is never a
      fake not-printing (PR #48).
    - Unreachable BY NETWORK (no Moonraker at all — standalone installs)
      → the not-printing FALLBACK stays at THIS layer (is_printing False,
      print_state None): a missing Moonraker is never faked as printing.
      Downstream, the flash guard classifies print_state None as
      'unreadable' — an explicit Proceed/Cancel confirmation, never a
      silent proceed (PR #55 F2). SECURITY.md "Print state honesty"
      describes both layers.
    """
    fallback = {
        "is_printing": False,
        "print_state": None,
        "print_filename": None,
    }
    auth_required = False
    misconfigured = False

    api_key = _moonraker_api_key()
    headers = {"X-Api-Key": api_key} if api_key else None

    for base_url in _moonraker_base_urls():
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.get(
                    f"{base_url}/printer/objects/query?print_stats",
                    headers=headers,
                )
                response.raise_for_status()
            try:
                payload = response.json()
            except ValueError:
                # Answered with a non-JSON body (WAF/proxy HTML): an
                # ANSWERED call whose shape we can't read must never land
                # in the not-printing fallback (PR #48: only 401 got the
                # honesty fix; 403/5xx/malformed still lied 'not
                # printing'). Unreachable-by-network stays the fallback.
                misconfigured = True
                continue
            result = payload.get("result", {}) if isinstance(payload, dict) else {}
            status = result.get("status", {}) if isinstance(result, dict) else {}
            if not status:
                # Moonraker answered but klippy gave it nothing.
                misconfigured = True
                continue
            print_stats = status.get("print_stats")
            if not isinstance(print_stats, dict) or not print_stats:
                # An EMPTY print_stats object is klippy saying nothing,
                # not klippy saying "idle" (round-2: the docstring
                # claimed unknown; the code said not-printing).
                misconfigured = True
                continue

            raw_state = print_stats.get("state")
            print_state = str(raw_state).strip().lower() if raw_state is not None else None
            filename = print_stats.get("filename")
            return {
                "is_printing": print_state in {"printing", "paused"},
                "print_state": print_state or None,
                "print_filename": str(filename).strip() or None if filename is not None else None,
            }
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 401:
                auth_required = True
            else:
                # 403/5xx: Moonraker (or something in front of it)
                # answered — an unreadable print state is 'unknown', not
                # a fake 'not printing' (PR #48 L-01).
                misconfigured = True
            continue
        except (httpx.HTTPError, ValueError, TypeError):
            continue

    if auth_required or misconfigured:
        unknown: dict[str, Any] = {
            "is_printing": False,
            "print_state": "unknown",
            "print_filename": None,
        }
        if auth_required:
            unknown["moonraker_auth_required"] = True
        return unknown
    return fallback


def _query_moonraker_klippy_state(timeout: float = 1.0) -> str | None:
    """klippy's connection state as Moonraker reports it ('ready',
    'startup', 'disconnected', ...), or None when UNKNOWN.

    Deliberately stricter than _query_moonraker_print_status's
    unreachable-fallback: an unreachable Moonraker stays UNKNOWN here. The
    only current caller (the CAN scan leg) treats unknown as "klippy might
    own the bus", because what it prevents — a CLEAR_NODE_ID broadcast on a
    live bus — is disruptive, while the cost of being conservative is only
    a thinner candidate list.
    """
    api_key = _moonraker_api_key()
    headers = {"X-Api-Key": api_key} if api_key else None

    for base_url in _moonraker_base_urls():
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.get(f"{base_url}/printer/info", headers=headers)
                response.raise_for_status()
            state = response.json().get("result", {}).get("state")
        except (httpx.HTTPError, ValueError, AttributeError):
            continue
        if isinstance(state, str) and state.strip():
            return state.strip().lower()
    return None
