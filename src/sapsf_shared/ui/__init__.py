"""Shared offline UI design system, Studio context, and unified hub."""

from sapsf_shared.ui.flask_chrome import (
    attach_studio_chrome,
    inject_studio_chrome_html,
    is_same_origin_loopback,
    render_chrome_body,
    render_chrome_head,
    serve_ui_asset_bytes,
)
from sapsf_shared.ui.registry import (
    PHASE_ORDER,
    STUDIO_TOOLS,
    TOOLS_BY_PHASE,
    StudioTool,
    SubView,
    get_tool,
)
from sapsf_shared.ui.studio import ProcessManager, create_studio_app
from sapsf_shared.ui.studio_context import (
    StudioContext,
    context_path,
    list_known_tenant_aliases,
    load_context,
    save_context,
)

__all__ = [
    "PHASE_ORDER",
    "STUDIO_TOOLS",
    "TOOLS_BY_PHASE",
    "ProcessManager",
    "StudioContext",
    "StudioTool",
    "SubView",
    "attach_studio_chrome",
    "context_path",
    "create_studio_app",
    "get_tool",
    "inject_studio_chrome_html",
    "is_same_origin_loopback",
    "list_known_tenant_aliases",
    "load_context",
    "render_chrome_body",
    "render_chrome_head",
    "save_context",
    "serve_ui_asset_bytes",
]
