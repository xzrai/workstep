"""Tests for /p2p-bootstrap/ content-hash caching and /p2p/ entry headers."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from workstep_gateway_protocol.static_assets import StaticAssetCompressionMiddleware
from workstep_webrtc_signal.bootstrap import install_bootstrap_routes


def _make_app(tmp_path: Path) -> tuple[FastAPI, Path]:
    bootstrap = tmp_path / "rtc-bootstrap"
    bootstrap.mkdir(parents=True)
    js_body = "console.log('bootstrap');" * 120
    css_body = "body{background:#f5f5f7}" * 80
    js_hash = hashlib.sha256(js_body.encode()).hexdigest()[:12]
    css_hash = hashlib.sha256(css_body.encode()).hexdigest()[:12]
    (bootstrap / "bootstrap.js").write_text(js_body, encoding="utf-8")
    (bootstrap / "style.css").write_text(css_body, encoding="utf-8")
    (bootstrap / "worker.js").write_text("/* worker */", encoding="utf-8")
    (bootstrap / "index.html").write_text(
        f'<link rel="stylesheet" href="/p2p-bootstrap/style.css?v={css_hash}">'
        f'<script type="module" src="/p2p-bootstrap/bootstrap.js?v={js_hash}"></script>',
        encoding="utf-8",
    )

    app = FastAPI()
    install_bootstrap_routes(app, tmp_path)
    app.add_middleware(StaticAssetCompressionMiddleware, prefixes=("/p2p-bootstrap/",))
    return app, bootstrap


def test_p2p_bootstrap_immutable_cache_when_hash_matches(tmp_path: Path) -> None:
    app, bootstrap = _make_app(tmp_path)
    js_hash = hashlib.sha256((bootstrap / "bootstrap.js").read_bytes()).hexdigest()[:12]
    css_hash = hashlib.sha256((bootstrap / "style.css").read_bytes()).hexdigest()[:12]

    with TestClient(app) as client:
        html = client.get("/p2p/dev-1/")
        assert html.status_code == 200
        assert "no-store" in html.headers.get("cache-control", "")

        worker = client.get("/p2p/rtc-worker.js")
        assert worker.status_code == 200
        assert "no-store" in worker.headers.get("cache-control", "")

        js = client.get(f"/p2p-bootstrap/bootstrap.js?v={js_hash}")
        assert js.status_code == 200
        assert js.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert js.headers.get("content-encoding") == "gzip"

        css = client.get(f"/p2p-bootstrap/style.css?v={css_hash}")
        assert css.status_code == 200
        assert css.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert css.headers.get("content-encoding") == "gzip"


def test_p2p_bootstrap_falls_back_to_revalidation_when_version_missing_or_stale(tmp_path: Path) -> None:
    app, _bootstrap = _make_app(tmp_path)

    with TestClient(app) as client:
        plain = client.get("/p2p-bootstrap/bootstrap.js")
        assert plain.status_code == 200
        assert plain.headers.get("cache-control") == "public, no-cache"
        etag = plain.headers.get("etag")
        assert etag

        not_modified = client.get("/p2p-bootstrap/bootstrap.js", headers={"If-None-Match": etag})
        assert not_modified.status_code == 304

        stale = client.get("/p2p-bootstrap/bootstrap.js?v=000000000000")
        assert stale.status_code == 200
        assert stale.headers.get("cache-control") == "public, no-cache"
