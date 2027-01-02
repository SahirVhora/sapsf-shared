"""Unit tests for sapsf_shared.ui — context, registry, chrome injection, and Studio Hub."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from flask import Flask, Response

from sapsf_shared.cli import main as cli_main
from sapsf_shared.ui import (
    PHASE_ORDER,
    STUDIO_TOOLS,
    attach_studio_chrome,
    create_studio_app,
    get_tool,
    inject_studio_chrome_html,
    list_known_tenant_aliases,
    load_context,
    save_context,
    serve_ui_asset_bytes,
)
from sapsf_shared.ui.studio import _safe_next_path


@pytest.fixture
def isolated_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ctx_file = tmp_path / "studio_context.json"
    monkeypatch.setenv("SAPSF_STUDIO_CONTEXT", str(ctx_file))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return ctx_file


def test_registry_has_12_unique_tools_and_ports() -> None:
    assert len(STUDIO_TOOLS) == 12
    ids = [t.id for t in STUDIO_TOOLS]
    ports = [t.port for t in STUDIO_TOOLS]
    assert len(set(ids)) == 12
    assert len(set(ports)) == 12
    assert 5080 not in ports  # the Data Migration Utility, which the launcher does not start
    assert "data-migration-utility" not in ids
    assert {t.phase for t in STUDIO_TOOLS} == set(PHASE_ORDER)
    assert get_tool("sf-scope-prep") is not None
    assert get_tool("nonexistent") is None


def test_context_roundtrip_validation_and_permissions(isolated_ctx: Path) -> None:
    default = load_context()
    assert default.theme == "system"
    assert default.label == "Set engagement"

    saved = save_context(
        {
            "client_name": "Acme Global",
            "engagement_name": "Wave 2\nRollout",
            "active_tenant_alias": "preview-eu10",
            "theme": "dark",
            "studio_url": "http://127.0.0.1:5059",
        }
    )
    assert saved.client_name == "Acme Global"
    assert saved.engagement_name == "Wave 2 Rollout"
    assert saved.color_scheme_meta == "dark"
    assert saved.label == "Acme Global — Wave 2 Rollout"
    assert isolated_ctx.exists()
    mode = stat.S_IMODE(os.stat(isolated_ctx).st_mode)
    assert mode == 0o600

    reloaded = load_context()
    assert reloaded.active_tenant_alias == "preview-eu10"
    assert reloaded.studio_url == "http://127.0.0.1:5059"

    with pytest.raises(ValueError, match="Invalid theme"):
        save_context({"theme": "neon"})
    with pytest.raises(ValueError, match="loopback"):
        save_context({"studio_url": "https://evil.example.com"})


def test_list_known_tenant_aliases_never_leaks_secrets(isolated_ctx: Path, tmp_path: Path) -> None:
    cfg = tmp_path / "xdg" / "sapsf"
    cfg.mkdir(parents=True)
    fake_secrets = {
        "preview-eu:password": "super-secret-value",  # pragma: allowlist secret
        "dev1:client_secret": "nope",  # pragma: allowlist secret
    }
    (cfg / "secrets.json").write_text(json.dumps(fake_secrets), encoding="utf-8")
    aliases = list_known_tenant_aliases()
    assert aliases == ["dev1", "preview-eu"]
    assert "super-secret-value" not in " ".join(aliases)


def test_ui_assets_are_whitelisted_and_offline() -> None:
    for name in ("tokens.css", "theme-init.js", "chrome.js", "favicon.svg"):
        loaded = serve_ui_asset_bytes(name)
        assert loaded is not None
        raw, mime = loaded
        text = raw.decode("utf-8")
        assert len(text) > 50
        assert "cdn.jsdelivr.net" not in text
        assert "fonts.googleapis.com" not in text
        if name.endswith(".css"):
            assert "css" in mime
        elif name.endswith(".svg"):
            assert mime == "image/svg+xml"
            assert "<svg" in text
        else:
            assert "javascript" in mime
    assert serve_ui_asset_bytes("../studio.py") is None
    assert serve_ui_asset_bytes("unknown.js") is None


def test_inject_studio_chrome_has_no_inline_scripts_or_styles(isolated_ctx: Path) -> None:
    save_context({"client_name": "Northwind", "theme": "dark"})
    raw_html = (
        '<!doctype html><html lang="en"><head>'
        '<meta name="color-scheme" content="light"><title>Demo</title></head>'
        "<body><main>Hello</main></body></html>"
    )
    out = inject_studio_chrome_html(raw_html, tool_id="sf-rule-tester", current_path="/map/")
    assert 'data-sapsf-bar="1"' in out
    assert 'content="dark"' in out
    assert 'content="light"' not in out
    assert "/_sapsf_ui/tokens.css" in out
    assert "/_sapsf_ui/theme-init.js" in out
    assert "/_sapsf_ui/chrome.js" in out
    assert "/_sapsf_ui/favicon.svg" in out
    assert "Northwind" in out
    assert 'aria-current="page"' in out
    # No inline <script> bodies or inline style attributes injected.
    assert "<script>" not in out.lower()
    assert 'style="' not in out.lower()
    # Idempotent if applied twice.
    assert inject_studio_chrome_html(out, tool_id="sf-rule-tester") == out

    # Preserves a tool's own favicon instead of injecting the Studio default.
    with_own_icon = (
        '<!doctype html><html lang="en"><head>'
        '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">'
        "<title>Demo</title></head><body><main>Hello</main></body></html>"
    )
    out_own = inject_studio_chrome_html(with_own_icon, tool_id="sf-rule-tester")
    assert "/static/favicon.svg" in out_own
    assert "/_sapsf_ui/favicon.svg" not in out_own


def test_flask_attach_studio_chrome_and_context_api(isolated_ctx: Path) -> None:
    app = Flask(__name__)
    app.secret_key = "test-secret"  # pragma: allowlist secret

    @app.get("/")
    def home() -> str:
        return "<html><head><title>App</title></head><body><h1>Home</h1></body></html>"

    @app.get("/api/data")
    def api_data() -> Response:
        return Response('{"ok":true}', content_type="application/json")

    @app.get("/export")
    def export() -> Response:
        r = Response("<html><body>Download</body></html>", content_type="text/html")
        r.headers["Content-Disposition"] = 'attachment; filename="report.html"'
        return r

    attach_studio_chrome(app, tool_id="sf-scope-prep")
    # Calling twice is safe/idempotent.
    attach_studio_chrome(app, tool_id="sf-scope-prep")

    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"sapsf-bar" in resp.data

    assert b"sapsf-bar" not in client.get("/api/data").data
    assert b"sapsf-bar" not in client.get("/export").data

    css = client.get("/_sapsf_ui/tokens.css")
    assert css.status_code == 200
    assert b"color-scheme: light dark" in css.data

    upd = client.post(
        "/_sapsf_ui/context",
        data={"client_name": "Contoso", "theme": "light"},
        base_url="http://127.0.0.1:5055",
        headers={"Origin": "http://127.0.0.1:5055"},
    )
    assert upd.status_code == 200
    assert upd.get_json()["context"]["client_name"] == "Contoso"

    blocked = client.post(
        "/_sapsf_ui/context",
        json={"client_name": "Evil"},
        headers={"Origin": "https://attacker.example"},
    )
    assert blocked.status_code == 403


def test_studio_app_renders_all_tools_and_enforces_security(
    isolated_ctx: Path, tmp_path: Path
) -> None:
    app = create_studio_app(sapsf_root=tmp_path, studio_port=5099)
    client = app.test_client()

    home = client.get("/")
    assert home.status_code == 200
    assert home.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in home.headers["Content-Security-Policy"]
    assert "script-src 'self'" in home.headers["Content-Security-Policy"]
    body = home.get_data(as_text=True)
    assert "/_sapsf_ui/favicon.svg" in body
    fav = client.get("/_sapsf_ui/favicon.svg")
    assert fav.status_code == 200
    assert fav.mimetype == "image/svg+xml"
    assert b"<svg" in fav.data
    for tool in STUDIO_TOOLS:
        assert tool.name in body
    assert "<script>" not in body.lower()
    assert 'style="' not in body.lower()

    api = client.get("/api/studio/tools")
    assert api.status_code == 200
    assert len(api.get_json()["tools"]) == 12

    assert client.get("/launch/unknown-tool").status_code == 404
    assert client.post("/api/studio/tools/sf-scope-prep/stop").status_code == 403

    assert _safe_next_path("/see/") == "/see/"
    assert _safe_next_path("https://evil.com") == "/"
    assert _safe_next_path("//evil.com") == "/"
    assert _safe_next_path("/\\evil") == "/"


def test_cli_studio_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_main(["studio", "--help"])
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert "--port" in captured.out
    assert "--no-browser" in captured.out
