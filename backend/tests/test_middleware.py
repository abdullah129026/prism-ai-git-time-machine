"""Tests for the security middlewares (rate limit, headers, host guard)."""

import time

from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from app.middleware import (
    CrossSitePostGuardMiddleware,
    HostGuardMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    _client_ip,
)


def test_client_ip_unknown_without_client_or_forwarded_for():
    assert _client_ip({"headers": []}) == "unknown"


async def _ok_app(scope, receive, send):
    assert scope["type"] == "http"
    await JSONResponse({"ok": True})(scope, receive, send)


def test_rate_limit_blocks_third_ingest_per_hour():
    app = RateLimitMiddleware(_ok_app, ingest_per_hour=2, intent_per_hour=100)
    client = TestClient(app)
    assert client.post("/repos").status_code == 200
    assert client.post("/repos").status_code == 200
    resp = client.post("/repos")
    assert resp.status_code == 429
    assert "retry-after" in resp.headers


def test_rate_limit_ignores_unrelated_paths():
    app = RateLimitMiddleware(_ok_app, ingest_per_hour=1, intent_per_hour=100)
    client = TestClient(app)
    for _ in range(3):
        assert client.get("/health").status_code == 200


def test_rate_limit_buckets_are_per_ip():
    app = RateLimitMiddleware(_ok_app, ingest_per_hour=1, intent_per_hour=100)
    client = TestClient(app)
    assert client.post("/repos").status_code == 200
    assert client.post("/repos").status_code == 429
    other = {"X-Forwarded-For": "203.0.113.9"}
    assert client.post("/repos", headers=other).status_code == 200


def test_rate_limit_covers_intent_endpoints():
    app = RateLimitMiddleware(_ok_app, ingest_per_hour=100, intent_per_hour=1)
    client = TestClient(app)
    assert client.get("/repos/abc/intent/def").status_code == 200
    assert client.get("/repos/abc/intent/def").status_code == 429
    assert client.post("/repos/abc/intent/analyze").status_code == 429


def test_rate_limit_prunes_expired_buckets_over_cap():
    # Past 5000 tracked buckets the limiter drops fully-expired ones, so a
    # long-lived process never grows its hit table without bound.
    app = RateLimitMiddleware(_ok_app, ingest_per_hour=20, intent_per_hour=120)
    stale = time.monotonic() - 4000  # older than the 1h window
    app._hits = {(f"10.0.0.{i}", "ingest"): [stale] for i in range(5001)}
    assert app._check(("203.0.113.7", "ingest"), "ingest") == 0
    assert list(app._hits) == [("203.0.113.7", "ingest")]


def test_security_headers_present():
    client = TestClient(SecurityHeadersMiddleware(_ok_app))
    resp = client.get("/repos/abc")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"


def test_hsts_only_for_remote_hosts():
    """HSTS is a remote-host signal — never sent back to local dev hosts."""
    client = TestClient(SecurityHeadersMiddleware(_ok_app))
    remote = client.get("/repos/abc", headers={"host": "api.example.com"})
    assert (remote.headers["strict-transport-security"]
            == "max-age=31536000; includeSubDomains")
    local = client.get("/repos/abc", headers={"host": "localhost"})
    assert "strict-transport-security" not in local.headers


def test_host_guard_rejects_unknown_host():
    app = HostGuardMiddleware(_ok_app, allowed_hosts=["example.com"])
    client = TestClient(app)
    assert client.get("/repos", headers={"host": "evil.com"}).status_code == 400
    assert client.get("/repos", headers={"host": "example.com"}).status_code == 200


def test_host_guard_exempts_health_probes():
    app = HostGuardMiddleware(_ok_app, allowed_hosts=["example.com"])
    client = TestClient(app)
    assert client.get("/health", headers={"host": "evil.com"}).status_code == 200
    assert client.get("/ready", headers={"host": "evil.com"}).status_code == 200


def test_rate_limit_covers_job_retry():
    # A failed-clone retry re-clones in full, so it draws from the
    # ingest bucket; before this it matched no bucket at all.
    app = RateLimitMiddleware(_ok_app, ingest_per_hour=2, intent_per_hour=100)
    client = TestClient(app)
    assert client.post("/repos/job-1/retry").status_code == 200
    assert client.post("/repos/job-1/retry").status_code == 200
    assert client.post("/repos/job-1/retry").status_code == 429
    # The shared bucket: ingest is now limited too.
    assert client.post("/repos").status_code == 429


def test_cross_site_post_guard():
    app = CrossSitePostGuardMiddleware(
        _ok_app, allowed_origins=["https://prism.example.com"])
    client = TestClient(app)
    evil = {"Origin": "https://evil.example"}
    assert client.post("/repos/job-1/retry", headers=evil).status_code == 403
    good = {"Origin": "https://prism.example.com"}
    assert client.post("/repos/job-1/retry", headers=good).status_code == 200
    # Non-browser clients send no Origin and pass.
    assert client.post("/repos/job-1/retry").status_code == 200
    # Reads are not guarded here; the intent GET is a separate call.
    assert client.get("/repos/abc/intent/def", headers=evil).status_code == 200
