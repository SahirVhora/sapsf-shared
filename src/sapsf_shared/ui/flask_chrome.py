"""Shared Studio top bar, command palette & context endpoints for Flask and HTTP apps.

Strict CSP guarantee:
  - Serves ``tokens.css``, ``theme-init.js``, and ``chrome.js`` from ``/_sapsf_ui/*`` (``'self'``).
  - Injects ZERO inline ``<script>`` tags and ZERO inline ``style=""`` attributes.
  - Preserves ``X-Frame-Options: DENY`` and ``Content-Security-Policy`` headers untouched.
"""

from __future__ import annotations

import html as _html
import re
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sapsf_shared.ui.registry import STUDIO_TOOLS, get_tool
from sapsf_shared.ui.studio_context import (
    StudioContext,
    list_known_tenant_aliases,
    load_context,
    save_context,
)

_ASSET_MIME: dict[str, str] = {
    "tokens.css": "text/css; charset=utf-8",
    "theme-init.js": "application/javascript; charset=utf-8",
    "chrome.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml",
}

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HTML_TAG_RE = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
_HEAD_TAG_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_META_CS_RE = re.compile(r'<meta\s+name=["\']color-scheme["\'][^>]*>', re.IGNORECASE)
_ICON_LINK_RE = re.compile(r'<link\b[^>]*\brel=["\'](?:shortcut\s+)?icon["\']', re.IGNORECASE)
_BODY_OPEN_RE = re.compile(r"<body\b[^>]*>", re.IGNORECASE)
_BODY_CLOSE_RE = re.compile(r"</body\s*>", re.IGNORECASE)


def _assets_dir() -> Path:
    pkg_files = resources.files("sapsf_shared.ui").joinpath("assets")
    return Path(str(pkg_files))


def serve_ui_asset_bytes(name: str) -> tuple[bytes, str] | None:
    """Return ``(bytes, content_type)`` for a whitelisted ``/_sapsf_ui/<name>`` asset."""
    mime = _ASSET_MIME.get(name)
    if mime is None:
        return None
    asset_path = _assets_dir() / name
    if not asset_path.is_file():
        return None
    return asset_path.read_bytes(), mime


def is_same_origin_loopback(origin: str | None, host: str | None) -> bool:
    """Verify Origin (when present) and Host are strictly loopback."""
    host_only = (host or "").split(":", 1)[0].strip().lower()
    if host_only.startswith("[") and host_only.endswith("]"):
        host_only = host_only[1:-1]
    if host_only and host_only not in _LOOPBACK_HOSTS:
        return False
    if not origin:
        return True
    parsed = urlsplit(origin)
    if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
        return False
    return not host_only or parsed.hostname == host_only


def _esc(value: str) -> str:
    return _html.escape(value, quote=True)


def _tool_href(studio_url: str, tool_id: str, path: str = "/") -> str:
    clean_path = path if path.startswith("/") and not path.startswith("//") else "/"
    return f"{studio_url}/launch/{tool_id}?next={_html.escape(clean_path, quote=True)}"


def render_chrome_head(context: StudioContext, *, include_favicon: bool = True) -> str:
    """Render external CSS + FOUC-free theme init tags for ``<head>``."""
    favicon_tag = (
        '<link rel="icon" type="image/svg+xml" href="/_sapsf_ui/favicon.svg">\n'
        if include_favicon
        else ""
    )
    return (
        f'<meta name="color-scheme" content="{_esc(context.color_scheme_meta)}">\n'
        f"{favicon_tag}"
        '<link rel="stylesheet" href="/_sapsf_ui/tokens.css">\n'
        '<script src="/_sapsf_ui/theme-init.js"></script>\n'
    )


def render_chrome_body(
    *,
    tool_id: str,
    current_path: str = "/",
    context: StudioContext | None = None,
    csrf_token: str = "",
    known_tenants: list[str] | None = None,
) -> str:
    """Render the unified Studio top bar plus native Command Palette and Context dialogs."""
    ctx = context or load_context()
    tool = get_tool(tool_id)
    is_studio = tool_id == "studio"
    studio_url = ctx.studio_url.rstrip("/")
    tenants = known_tenants if known_tenants is not None else list_known_tenant_aliases()

    if is_studio:
        phase_html = '<span class="sapsf-bar-phase">Suite Hub</span>'
        tool_html = ""
        nav_html = ""
        brand_href = "/"
    elif tool is not None:
        phase_html = f'<span class="sapsf-bar-phase">{_esc(tool.phase)}</span>'
        tool_html = f'<span class="sapsf-bar-tool">{_esc(tool.name)}</span>'
        links: list[str] = []
        norm_path = current_path or "/"
        best_match = ""
        for sv in tool.sub_views:
            if sv.path == "/":
                if norm_path == "/" and not best_match:
                    best_match = sv.path
            elif norm_path.startswith(sv.path) and len(sv.path) > len(best_match):
                best_match = sv.path
        for sv in tool.sub_views:
            current_attr = ' aria-current="page"' if sv.path == best_match else ""
            links.append(
                f'<a class="sapsf-bar-link" href="{_esc(sv.path)}"{current_attr}>{_esc(sv.label)}</a>'
            )
        nav_html = f'<nav class="sapsf-bar-nav" aria-label="Tool sections">{"".join(links)}</nav>'
        brand_href = studio_url + "/"
    else:
        phase_html = ""
        tool_html = f'<span class="sapsf-bar-tool">{_esc(tool_id)}</span>'
        nav_html = ""
        brand_href = studio_url + "/"

    sun_svg = (
        '<span class="sapsf-icon-sun" aria-hidden="true">'
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41'
        'm11.32 11.32 1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'
        "</svg></span>"
    )
    moon_svg = (
        '<span class="sapsf-icon-moon" aria-hidden="true">'
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>'
        "</svg></span>"
    )

    cmd_items: list[str] = [
        '<li class="sapsf-cmd-item" data-search="studio hub home suite dashboard all tools">'
        f'<a href="{_esc(studio_url + "/")}">'
        '<span class="sapsf-cmd-meta"><span class="sapsf-cmd-name">SAP SF Studio Hub</span>'
        '<span class="sapsf-cmd-desc">View all 12 consolidated tools &amp; status</span></span>'
        '<span class="sapsf-badge">Hub</span></a></li>',
        '<li class="sapsf-cmd-item" data-search="engagement packs dossier excel xlsx assurance zip export report">'
        f'<a href="{_esc("/packs" if is_studio else studio_url + "/packs")}">'
        '<span class="sapsf-cmd-meta"><span class="sapsf-cmd-name">Engagement Pack Studio</span>'
        '<span class="sapsf-cmd-desc">Preview &amp; export 4-artifact packs (.zip, PDF dossier, XLSX, JSON)</span></span>'
        '<span class="sapsf-badge">Packs</span></a></li>',
    ]
    for item in STUDIO_TOOLS:
        hay = f"{item.name} {item.phase} {item.tagline} {item.id}"
        href = f"{studio_url}/launch/{item.id}"
        cmd_items.append(
            f'<li class="sapsf-cmd-item" data-search="{_esc(hay)}">'
            f'<a href="{_esc(href)}">'
            f'<span class="sapsf-cmd-meta"><span class="sapsf-cmd-name">{_esc(item.name)}</span>'
            f'<span class="sapsf-cmd-desc">{_esc(item.tagline)}</span></span>'
            f'<span class="sapsf-badge">{_esc(item.phase)}</span></a></li>'
        )
        for sv in item.sub_views[1:]:
            sub_hay = f"{item.name} {sv.label} {item.phase} {sv.path}"
            sub_href = (
                f"/launch/{item.id}?next={sv.path}"
                if is_studio
                else f"{studio_url}/launch/{item.id}?next={sv.path}"
            )
            cmd_items.append(
                f'<li class="sapsf-cmd-item" data-search="{_esc(sub_hay)}">'
                f'<a href="{_esc(sub_href)}">'
                f'<span class="sapsf-cmd-meta"><span class="sapsf-cmd-name">{_esc(item.name)} &rarr; {_esc(sv.label)}</span>'
                f'<span class="sapsf-cmd-desc">{_esc(sv.path)}</span></span>'
                f'<span class="sapsf-badge">{_esc(item.phase)}</span></a></li>'
            )

    datalist_opts = "".join(f'<option value="{_esc(t)}"></option>' for t in tenants)
    checked_sys = " checked" if ctx.theme == "system" else ""
    checked_light = " checked" if ctx.theme == "light" else ""
    checked_dark = " checked" if ctx.theme == "dark" else ""

    return (
        f'<header class="sapsf-bar" data-sapsf-bar="1" data-tool="{_esc(tool_id)}" data-csrf="{_esc(csrf_token)}">'
        f'<a class="sapsf-bar-brand" href="{_esc(brand_href)}">'
        '<span class="sapsf-bar-mark" aria-hidden="true">SF</span>'
        "<span>Studio</span></a>"
        '<span class="sapsf-bar-sep" aria-hidden="true"></span>'
        f"{phase_html}{tool_html}{nav_html}"
        '<div class="sapsf-bar-actions">'
        '<button type="button" class="sapsf-bar-btn" id="sapsf-ctx-open" aria-haspopup="dialog">'
        f'<span class="sapsf-ctx-text" data-sapsf-ctx-label>{_esc(ctx.label)}</span></button>'
        '<button type="button" class="sapsf-bar-btn" id="sapsf-cmd-open" aria-haspopup="dialog">'
        '<span>Switch</span><kbd class="sapsf-kbd">⌘K</kbd></button>'
        '<button type="button" class="sapsf-bar-btn" id="sapsf-theme-toggle">'
        f"{moon_svg}{sun_svg}"
        '<span class="sapsf-sr-only sapsf-theme-label-dark">Switch to dark theme</span>'
        '<span class="sapsf-sr-only sapsf-theme-label-light">Switch to light theme</span>'
        "</button>"
        "</div></header>\n"
        '<dialog id="sapsf-cmd-palette" class="sapsf-dialog" closedby="any" aria-labelledby="sapsf-cmd-title">'
        '<div class="sapsf-dialog-head">'
        '<h1 id="sapsf-cmd-title" class="sapsf-dialog-title">Switch Studio Tool</h1>'
        '<button type="button" class="sapsf-dialog-close" data-sapsf-cmd-close>Esc</button>'
        "</div>"
        '<div class="sapsf-dialog-body">'
        '<input type="text" role="searchbox" autocomplete="off" spellcheck="false" id="sapsf-cmd-input" class="sapsf-cmd-input" placeholder="Search tools, phases, or views…" aria-label="Search Studio tools" autofocus>'
        f'<ul id="sapsf-cmd-list" class="sapsf-cmd-list">{"".join(cmd_items)}</ul>'
        '<p id="sapsf-cmd-empty" class="sapsf-cmd-empty" hidden>No matching tools or views.</p>'
        "</div></dialog>\n"
        '<dialog id="sapsf-ctx-dialog" class="sapsf-dialog" closedby="any" aria-labelledby="sapsf-ctx-title">'
        '<div class="sapsf-dialog-head">'
        '<h1 id="sapsf-ctx-title" class="sapsf-dialog-title">Engagement Context &amp; Theme</h1>'
        '<button type="button" class="sapsf-dialog-close" data-sapsf-ctx-close>Close</button>'
        "</div>"
        '<form id="sapsf-ctx-form">'
        '<div class="sapsf-dialog-body">'
        '<p class="sapsf-alert sapsf-alert-bad" id="sapsf-ctx-status" role="alert" hidden></p>'
        '<div class="sapsf-field"><label for="sapsf-ctx-client">Client Name</label>'
        f'<input id="sapsf-ctx-client" name="client_name" type="text" maxlength="120" value="{_esc(ctx.client_name)}" placeholder="e.g. Acme Global" autofocus></div>'
        '<div class="sapsf-field"><label for="sapsf-ctx-engagement">Engagement / Wave</label>'
        f'<input id="sapsf-ctx-engagement" name="engagement_name" type="text" maxlength="120" value="{_esc(ctx.engagement_name)}" placeholder="e.g. EC Rollout Wave 2"></div>'
        '<div class="sapsf-field"><label for="sapsf-ctx-tenant">Active Tenant Alias</label>'
        f'<input id="sapsf-ctx-tenant" name="active_tenant_alias" type="text" maxlength="120" list="sapsf-tenant-list" value="{_esc(ctx.active_tenant_alias)}" placeholder="e.g. preview-eu10">'
        f'<datalist id="sapsf-tenant-list">{datalist_opts}</datalist></div>'
        '<div class="sapsf-field"><label>Appearance</label>'
        '<div class="sapsf-theme-radios">'
        f'<label><input type="radio" name="sapsf_theme_choice" value="system"{checked_sys}> System</label>'
        f'<label><input type="radio" name="sapsf_theme_choice" value="light"{checked_light}> Light</label>'
        f'<label><input type="radio" name="sapsf_theme_choice" value="dark"{checked_dark}> Dark</label>'
        "</div></div></div>"
        '<div class="sapsf-dialog-foot">'
        '<button type="button" class="sapsf-btn" data-sapsf-ctx-close>Cancel</button>'
        '<button type="submit" class="sapsf-btn sapsf-btn-primary">Save Context</button>'
        "</div></form></dialog>\n"
    )


def inject_studio_chrome_html(
    html_text: str,
    *,
    tool_id: str,
    current_path: str = "/",
    csrf_token: str = "",
    dark_compat: bool = True,
    context: StudioContext | None = None,
) -> str:
    """Inject Studio CSS, theme-init script, top bar, dialogs, and chrome JS into HTML."""
    if 'data-sapsf-bar="1"' in html_text:
        return html_text
    if "<body" not in html_text.lower() or "<head" not in html_text.lower():
        return html_text

    ctx = context or load_context()
    compat_attr = ' data-sapsf-dark-compat="1"' if dark_compat else ""
    extra_attrs = (
        f' data-sapsf-tool="{_esc(tool_id)}" data-sapsf-theme="{_esc(ctx.theme)}"{compat_attr}'
    )

    updated = _HTML_TAG_RE.sub(
        lambda m: f"<html{m.group(1)}{extra_attrs}>",
        html_text,
        count=1,
    )
    # Remove any hardcoded color-scheme meta tag so our Studio meta wins cleanly.
    updated = _META_CS_RE.sub("", updated)
    has_icon = bool(_ICON_LINK_RE.search(updated))
    head_snippet = render_chrome_head(ctx, include_favicon=not has_icon)
    updated = _HEAD_TAG_RE.sub(lambda m: f"{m.group(0)}\n{head_snippet}", updated, count=1)

    body_snippet = render_chrome_body(
        tool_id=tool_id,
        current_path=current_path,
        context=ctx,
        csrf_token=csrf_token,
    )
    updated = _BODY_OPEN_RE.sub(lambda m: f"{m.group(0)}\n{body_snippet}", updated, count=1)

    script_tag = '<script src="/_sapsf_ui/chrome.js" defer></script>\n'
    if _BODY_CLOSE_RE.search(updated):
        updated = _BODY_CLOSE_RE.sub(lambda m: f"{script_tag}{m.group(0)}", updated, count=1)
    else:
        updated += script_tag
    return updated


def attach_studio_chrome(
    app: Any,
    *,
    tool_id: str,
    studio_url: str | None = None,
    dark_compat: bool = True,
) -> None:
    """Attach the shared ``/_sapsf_ui/*`` assets, context API, and HTML chrome to a Flask app."""
    if app.extensions.get("sapsf_ui_attached"):
        return
    app.extensions["sapsf_ui_attached"] = True

    from flask import Blueprint, Response, abort, jsonify, request, session

    bp = Blueprint("sapsf_ui", __name__, url_prefix="/_sapsf_ui")

    @bp.get("/<asset_name>")
    def ui_asset(asset_name: str) -> Response:
        loaded = serve_ui_asset_bytes(asset_name)
        if loaded is None:
            abort(404)
        payload, content_type = loaded
        resp = Response(payload, content_type=content_type)
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @bp.get("/context")
    def get_ui_context() -> Any:
        ctx = load_context()
        return jsonify(
            {
                "tool_id": tool_id,
                "context": ctx.to_dict(),
                "known_tenants": list_known_tenant_aliases(),
                "tools": [t.to_dict() for t in STUDIO_TOOLS],
            }
        )

    @bp.post("/context")
    def post_ui_context() -> Any:
        if not is_same_origin_loopback(request.headers.get("Origin"), request.host):
            abort(403, "Cross-origin context updates are blocked")
        payload = request.get_json(silent=True) or {} if request.is_json else request.form.to_dict()
        if not isinstance(payload, dict):
            abort(400, "Invalid context payload")
        allowed_keys = ("client_name", "engagement_name", "active_tenant_alias", "theme")
        updates = {k: payload[k] for k in allowed_keys if k in payload}
        try:
            ctx = save_context(updates)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"context": ctx.to_dict()})

    app.register_blueprint(bp)

    # Exempt Studio UI static assets & context endpoints from Flask-Limiter
    # default limits so chrome CSS/JS never 429s after repeated page loads.
    limiters = app.extensions.get("limiter")
    if limiters:
        for lim in limiters if isinstance(limiters, (set, list, tuple)) else (limiters,):
            exempt_fn = getattr(lim, "exempt", None)
            if callable(exempt_fn):
                exempt_fn(bp)

    def _resolve_csrf_token() -> str:
        for key in ("csrf_token", "sf_reference_csrf", "csrf"):
            val = session.get(key)
            if isinstance(val, str) and val:
                return val
        csrf_global = app.jinja_env.globals.get("csrf_token")
        if callable(csrf_global):
            try:
                val = csrf_global()
                if isinstance(val, str):
                    return val
            except Exception:
                return ""
        return ""

    @app.after_request
    def _inject_chrome(response: Any) -> Any:
        try:
            if request.path.startswith("/_sapsf_ui/"):
                return response
            if response.status_code != 200:
                return response
            if response.mimetype != "text/html":
                return response
            if response.direct_passthrough:
                return response
            disposition = response.headers.get("Content-Disposition", "")
            if "attachment" in disposition.lower():
                return response
            body = response.get_data(as_text=True)
            if not body or 'data-sapsf-bar="1"' in body:
                return response

            ctx = load_context()
            if studio_url:
                ctx.studio_url = studio_url
            csrf = _resolve_csrf_token()
            full_path = (request.script_root or "") + (request.path or "/")
            injected = inject_studio_chrome_html(
                body,
                tool_id=tool_id,
                current_path=full_path,
                csrf_token=csrf,
                dark_compat=dark_compat,
                context=ctx,
            )
            if injected != body:
                response.set_data(injected)
                response.headers.pop("Content-Length", None)
        except Exception:
            return response
        return response
