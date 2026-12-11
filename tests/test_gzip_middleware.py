"""Wire compression: the prod server ships a ~1.6 MB JS bundle and a ~216 KB
reference JSON identity-encoded, so a first page load pays raw LAN bytes
before React even mounts (measured 2-5 s on Pi hosts, 2026-12-11).
GZipMiddleware must compress sizable responses and leave small ones alone."""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from main import app  # noqa: E402


def test_large_json_response_is_gzipped():
    client = TestClient(app)
    response = client.get(
        '/api/reference/config-reference',
        headers={'Accept-Encoding': 'gzip'},
    )
    assert response.status_code == 200
    assert response.headers.get('content-encoding') == 'gzip'
    # still valid, complete JSON after the middleware round-trip
    assert response.json()['source'] in ('installed', 'bundled')


def test_small_response_is_not_gzipped():
    # THE health route, not /api/health — that path doesn't exist, and on a
    # dev box the SPA catch-all answers it with index.html (which happens to
    # be small), hiding the typo. CI, with no dist/, correctly 404s.
    # Route EXISTENCE is pinned via the openapi map — a plain 200 is not
    # evidence the route is real (the catch-all lesson, round-1 B suggestion).
    client = TestClient(app)
    assert '/health' in app.openapi()['paths']
    response = client.get('/health', headers={'Accept-Encoding': 'gzip'})
    assert response.status_code == 200
    assert 'content-encoding' not in response.headers


def test_compression_actually_saves_wire_bytes():
    client = TestClient(app)
    response = client.get(
        '/api/reference/config-reference',
        headers={'Accept-Encoding': 'gzip'},
    )
    # num_bytes_downloaded counts what crossed the wire; .content is the
    # decompressed payload — the gap IS the compression win.
    assert response.headers.get('content-encoding') == 'gzip'
    assert response.num_bytes_downloaded < len(response.content)
