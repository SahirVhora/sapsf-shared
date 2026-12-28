"""sapsf-shared - Shared Python SDK for SAP SuccessFactors tools.

Top-level re-exports are resolved lazily via PEP 562 ``__getattr__`` so
consumers importing a focused submodule (for example ``sapsf_shared.assurance``
or ``sapsf_shared.auth``) do not pull in unrelated dependencies such as Flask,
PyYAML, Rich, or requests. Every symbol in ``__all__`` and ``_LAZY_FLASK_ATTRS``
remains directly importable via ``from sapsf_shared import <name>``.
"""

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, str] = {
    "ASSURANCE_SCHEMA": "sapsf_shared.assurance",
    "AssuranceValidationError": "sapsf_shared.assurance",
    "new_assurance_document": "sapsf_shared.assurance",
    "validate_assurance_document": "sapsf_shared.assurance",
    "audit": "sapsf_shared.audit",
    "audit_log": "sapsf_shared.audit",
    "AuthConfig": "sapsf_shared.auth",
    "AuthError": "sapsf_shared.auth",
    "BasicAuth": "sapsf_shared.auth",
    "CertificateAuth": "sapsf_shared.auth",
    "CredentialStore": "sapsf_shared.auth",
    "OAuth2Auth": "sapsf_shared.auth",
    "build_auth_headers": "sapsf_shared.auth",
    "build_requests_auth": "sapsf_shared.auth",
    "with_timeout": "sapsf_shared.auth",
    "SFClient": "sapsf_shared.client",
    "SFEnvConfig": "sapsf_shared.config",
    "load_config": "sapsf_shared.config",
    "load_yaml": "sapsf_shared.config",
    "AmbiguousWriteError": "sapsf_shared.exceptions",
    "SFClientError": "sapsf_shared.exceptions",
    "SFConfigError": "sapsf_shared.exceptions",
    "SFError": "sapsf_shared.exceptions",
    "CredentialRedactionFilter": "sapsf_shared.logging_config",
    "setup_logging": "sapsf_shared.logging_config",
    "trusted_pagination_url": "sapsf_shared.pagination",
    "app_data_dir": "sapsf_shared.paths",
    "PermissionAnalyzer": "sapsf_shared.permissions",
    "PermissionCatalogue": "sapsf_shared.permissions",
    "PermissionRole": "sapsf_shared.permissions",
    "PermissionScanReport": "sapsf_shared.permissions",
    "UserRoleAssignment": "sapsf_shared.permissions",
    "get_with_retry": "sapsf_shared.retry",
    "ServerHealth": "sapsf_shared.server_health",
    "code_fingerprint": "sapsf_shared.server_health",
    "sdk_problem": "sapsf_shared.server_health",
    "SnapshotDiff": "sapsf_shared.snapshot",
    "SnapshotRef": "sapsf_shared.snapshot",
    "SnapshotStore": "sapsf_shared.snapshot",
    "parse_only": "sapsf_shared.snapshot",
    "NOT_SAVED_MESSAGE": "sapsf_shared.upsert",
    "PROD_TENANT_HINTS": "sapsf_shared.upsert",
    "UNCONFIRMED_PREFIX": "sapsf_shared.upsert",
    "UPSERT_TIMEOUT_SEC": "sapsf_shared.upsert",
    "is_production_tenant": "sapsf_shared.upsert",
    "parse_upsert_response": "sapsf_shared.upsert",
    "build_odata_filter": "sapsf_shared.utils",
    "flatten_record": "sapsf_shared.utils",
    "is_active_today": "sapsf_shared.utils",
    "odata_escape": "sapsf_shared.utils",
    "parse_sf_date": "sapsf_shared.utils",
    "encode_capped_body": "sapsf_shared.workshop_proxy",
    "filter_forward_headers": "sapsf_shared.workshop_proxy",
    "is_loopback_address": "sapsf_shared.workshop_proxy",
    "is_public_static_path": "sapsf_shared.workshop_proxy",
    "read_capped_response": "sapsf_shared.workshop_proxy",
    "validate_provider_url": "sapsf_shared.workshop_proxy",
    # Flask helpers (PEP 562 lazy export per ADR-0003)
    "check_local_token": "sapsf_shared.flask_base",
    "require_local_token": "sapsf_shared.flask_base",
}

_LAZY_ATTRS = frozenset({"check_local_token", "require_local_token"})


def __getattr__(name: str) -> Any:  # pragma: no cover - introspection helper
    module_name = _EXPORTS.get(name)
    if module_name is not None:
        value = getattr(import_module(module_name), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module 'sapsf_shared' has no attribute {name!r}")


def __dir__() -> list[str]:  # pragma: no cover - introspection helper
    return sorted(set(globals()) | set(__all__) | _LAZY_ATTRS)


__all__ = sorted(name for name in _EXPORTS if name not in _LAZY_ATTRS)
