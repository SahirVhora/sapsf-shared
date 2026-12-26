"""SAP SF Studio — Single-front-door local hub for the 12 flagship tools."""

from __future__ import annotations

import atexit
import html as _html
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from threading import Lock
from typing import Any

from flask import Flask, abort, jsonify, redirect, request, session

from sapsf_shared.ui.flask_chrome import attach_studio_chrome, is_same_origin_loopback
from sapsf_shared.ui.registry import PHASE_ORDER, STUDIO_TOOLS, TOOLS_BY_PHASE, StudioTool, get_tool
from sapsf_shared.ui.studio_context import (
    context_path,
    list_known_tenant_aliases,
    load_context,
    save_context,
)


def _is_port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _wait_for_port(port: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_port_open(port):
            return True
        time.sleep(0.2)
    return False


def _default_sapsf_root() -> Path:
    # _shared/src/sapsf_shared/ui/studio.py -> parents[4] == sapsf/
    return Path(__file__).resolve().parents[4]


def _safe_next_path(raw: str | None) -> str:
    if not raw:
        return "/"
    candidate = raw.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return "/"
    return candidate


class ProcessManager:
    """Supervises child flagship web tools launched on demand by Studio Hub."""

    def __init__(self, sapsf_root: Path, studio_url: str) -> None:
        self.sapsf_root = sapsf_root
        self.studio_url = studio_url
        self._lock = Lock()
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        atexit.register(self.shutdown_all)

    def _prune_dead(self) -> None:
        dead = [tid for tid, proc in self._procs.items() if proc.poll() is not None]
        for tid in dead:
            self._procs.pop(tid, None)

    def status_for(self, tool: StudioTool) -> dict[str, Any]:
        with self._lock:
            self._prune_dead()
            managed = tool.id in self._procs
        running = managed or _is_port_open(tool.port)
        return {
            **tool.to_dict(),
            "running": running,
            "managed": managed,
            "installed": (self.sapsf_root / tool.repo_dir / ".venv" / "bin" / "python").is_file(),
        }

    def list_statuses(self) -> list[dict[str, Any]]:
        return [self.status_for(tool) for tool in STUDIO_TOOLS]

    def start_tool(self, tool_id: str, *, wait_timeout: float = 15.0) -> tuple[bool, str]:
        tool = get_tool(tool_id)
        if tool is None:
            return False, f"Unknown tool: {tool_id}"
        if _is_port_open(tool.port):
            return True, f"{tool.name} is already running on port {tool.port}."

        argv, cwd = tool.launch_command(self.sapsf_root)
        py_bin = Path(argv[0])
        if not py_bin.is_file():
            return False, f"Missing virtualenv for {tool.name}: {py_bin}"

        env = dict(os.environ)
        env["PORT"] = str(tool.port)
        env["HOST"] = "127.0.0.1"
        env["SAPSF_STUDIO_URL"] = self.studio_url
        env["SAPSF_STUDIO_CONTEXT"] = str(context_path())

        with self._lock:
            self._prune_dead()
            if tool.id not in self._procs:
                self._procs[tool.id] = subprocess.Popen(
                    argv,
                    cwd=str(cwd),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

        if _wait_for_port(tool.port, timeout=wait_timeout):
            return True, f"Started {tool.name} on port {tool.port}."
        return (
            False,
            f"{tool.name} did not become ready on port {tool.port} within {wait_timeout:.0f}s.",
        )

    def stop_tool(self, tool_id: str) -> tuple[bool, str]:
        with self._lock:
            proc = self._procs.pop(tool_id, None)
        if proc is None:
            return False, "Tool is not managed by this Studio session."
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        return True, f"Stopped {tool_id}."

    def shutdown_all(self) -> None:
        with self._lock:
            items = list(self._procs.items())
            self._procs.clear()
        for _, proc in items:
            if proc.poll() is None:
                proc.terminate()
        for _, proc in items:
            if proc.poll() is None:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def _esc(value: str) -> str:
    return _html.escape(value, quote=True)


def _render_studio_html(
    manager: ProcessManager, ctx_label: str, tenants: list[str], theme: str
) -> str:
    statuses = {item["id"]: item for item in manager.list_statuses()}
    running_count = sum(1 for item in statuses.values() if item["running"])

    phase_buttons = [
        '<button type="button" class="sapsf-phase-tab" data-phase-filter="All" aria-pressed="true">All phases (12)</button>'
    ]
    for phase in PHASE_ORDER:
        count = len(TOOLS_BY_PHASE[phase])
        phase_buttons.append(
            f'<button type="button" class="sapsf-phase-tab" data-phase-filter="{_esc(phase)}" aria-pressed="false">{_esc(phase)} ({count})</button>'
        )

    sections_html: list[str] = []
    for phase in PHASE_ORDER:
        cards: list[str] = []
        for tool in TOOLS_BY_PHASE[phase]:
            st = statuses[tool.id]
            badge_cls = "sapsf-badge sapsf-badge-ok" if st["running"] else "sapsf-badge"
            badge_txt = "Running" if st["running"] else "Stopped"
            stop_hidden = "" if st["managed"] else " hidden"
            views_html = "".join(
                f'<a class="sapsf-tool-view" href="/launch/{_esc(tool.id)}?next={_esc(sv.path)}">{_esc(sv.label)}</a>'
                for sv in tool.sub_views
            )
            search_hay = f"{tool.name} {tool.phase} {tool.tagline} {tool.id} " + " ".join(
                sv.label for sv in tool.sub_views
            )
            cards.append(
                f'<article class="sapsf-card sapsf-tool-card" data-tool-card="{_esc(tool.id)}" data-search="{_esc(search_hay)}">'
                '<div class="sapsf-tool-top">'
                f'<h3 class="sapsf-tool-title">{_esc(tool.name)}</h3>'
                f'<span class="{badge_cls}" data-tool-status="{_esc(tool.id)}">{badge_txt}</span>'
                "</div>"
                f'<p class="sapsf-tool-desc">{_esc(tool.tagline)}</p>'
                f'<div class="sapsf-tool-views">{views_html}</div>'
                '<div class="sapsf-tool-actions">'
                f'<a class="sapsf-btn sapsf-btn-primary sapsf-btn-sm" href="/launch/{_esc(tool.id)}">Launch / Open</a>'
                f'<button type="button" class="sapsf-btn sapsf-btn-danger sapsf-btn-sm" data-tool-stop="{_esc(tool.id)}"{stop_hidden}>Stop</button>'
                f'<span class="sapsf-tool-port">:{tool.port}</span>'
                "</div></article>"
            )
        sections_html.append(
            f'<section class="sapsf-phase-section" data-phase="{_esc(phase)}">'
            f'<h2 class="sapsf-phase-heading">{_esc(phase)}</h2>'
            f'<div class="sapsf-grid">{"".join(cards)}</div></section>'
        )

    tenant_note = (
        f"{len(tenants)} saved tenant alias(es)" if tenants else "No saved tenant aliases detected"
    )
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>SAP SF Studio — Assurance &amp; Migration Hub</title>\n"
        "</head>\n"
        '<body class="sapsf-studio-body">\n'
        '<main class="sapsf-container">\n'
        '<section class="sapsf-hero">'
        "<div><h1>SAP SF Studio</h1>"
        "<p>One local front door for all 12 consolidated SuccessFactors tools. "
        "Launch any app on demand, share engagement context and theme across every port, "
        "and switch quickly with <strong>Cmd+K</strong>. Works 100% offline.</p></div>"
        '<div class="sapsf-card">'
        f"<div><strong>Active engagement:</strong> <span data-sapsf-ctx-label>{_esc(ctx_label)}</span></div>"
        f'<div class="rm-muted">{running_count}/12 running &middot; {tenant_note} &middot; theme: {_esc(theme)}</div>'
        "</div></section>\n"
        '<div class="sapsf-studio-controls">'
        f'<div class="sapsf-phase-tabs" role="group" aria-label="Filter by delivery phase">{"".join(phase_buttons)}</div>'
        '<div class="rm-actions">'
        '<input id="sapsf-studio-search" class="sapsf-search-input" type="search" placeholder="Filter tools or modules…" aria-label="Filter tools">'
        '<button type="button" id="sapsf-studio-refresh" class="sapsf-btn sapsf-btn-sm">Refresh</button>'
        "</div></div>\n"
        f'<div id="sapsf-studio-grid">{"".join(sections_html)}</div>\n'
        "</main>\n</body>\n</html>\n"
    )


def create_studio_app(
    sapsf_root: Path | None = None,
    studio_port: int = 5000,
    *,
    process_manager: ProcessManager | None = None,
) -> Flask:
    """Create the SAP SF Studio Hub Flask application."""
    root = (sapsf_root or _default_sapsf_root()).resolve()
    studio_url = f"http://127.0.0.1:{studio_port}"
    manager = process_manager or ProcessManager(root, studio_url)

    app = Flask(__name__)
    app.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
    app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1", "[::1]"]
    app.extensions["sapsf_studio_manager"] = manager

    def _ensure_csrf() -> str:
        token = session.get("csrf_token")
        if not isinstance(token, str) or not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
        return token

    app.jinja_env.globals["csrf_token"] = _ensure_csrf

    def _check_csrf() -> None:
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        expected = session.get("csrf_token", "")
        if not expected or not supplied or not secrets.compare_digest(str(supplied), str(expected)):
            abort(403, "CSRF token missing or invalid")

    @app.after_request
    def _security_headers(response: Any) -> Any:
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        return response

    @app.get("/")
    def index() -> Any:
        _ensure_csrf()
        ctx = load_context()
        return _render_studio_html(
            manager,
            ctx.label,
            list_known_tenant_aliases(),
            ctx.theme,
        )

    @app.get("/api/health")
    def health() -> Any:
        return jsonify({"status": "ok", "service": "sapsf-studio", "tools": len(STUDIO_TOOLS)})

    @app.get("/api/studio/tools")
    def list_tools() -> Any:
        return jsonify({"tools": manager.list_statuses(), "context": load_context().to_dict()})

    @app.get("/launch/<tool_id>")
    def launch_tool(tool_id: str) -> Any:
        tool = get_tool(tool_id)
        if tool is None:
            abort(404, "Unknown Studio tool")
        next_path = _safe_next_path(request.args.get("next"))
        ok, message = manager.start_tool(tool_id)
        if not ok:
            return jsonify({"error": message, "tool_id": tool_id}), 503
        # Keep persisted studio_url fresh so standalone relaunches point back here.
        save_context({"studio_url": studio_url})
        return redirect(f"{tool.base_url()}{next_path}", code=302)

    @app.post("/api/studio/tools/<tool_id>/start")
    def start_tool_api(tool_id: str) -> Any:
        if not is_same_origin_loopback(request.headers.get("Origin"), request.host):
            abort(403, "Cross-origin request blocked")
        _check_csrf()
        ok, message = manager.start_tool(tool_id)
        code = 200 if ok else 503
        return jsonify(
            {
                "ok": ok,
                "message": message,
                "tool": manager.status_for(get_tool(tool_id)) if get_tool(tool_id) else None,
            }
        ), code

    @app.post("/api/studio/tools/<tool_id>/stop")
    def stop_tool_api(tool_id: str) -> Any:
        if not is_same_origin_loopback(request.headers.get("Origin"), request.host):
            abort(403, "Cross-origin request blocked")
        _check_csrf()
        ok, message = manager.stop_tool(tool_id)
        return jsonify({"ok": ok, "message": message}), 200 if ok else 404

    attach_studio_chrome(app, tool_id="studio", studio_url=studio_url, dark_compat=False)
    return app
