# Changelog

All notable changes to `sapsf-shared` are documented here. This project follows
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- `sapsf_shared.foundation_push`: one engine to create foundation records across 24
  entities (legal entity, geozone, location group, frequency, pay grade, compensation type,
  pay component group, pay component, business unit, division, department, sub-department,
  location, cost center, pay group, pay range, pay scale type/area/group/level/pay components,
  job classification, job classification country, and bank), plus reference-only validation for
  `FOJobFunction`, `cust_jobSubFunction`, `Currency`, and `Country`. Supports metadata-resolved
  field/link aliases, undated/status-less entities, composite child keys with exact-date
  checks, decimal/boolean read-back normalization, and percent-encoded DELETE URIs for codes
  containing `/`. Create only, approved records only, never production, one request per
  record, a journal per send, and `settle` for a send that was cut off.
- `sapsf_shared.foundation_push.plan_remove` / `remove_approved` and `SFClient.delete_uri`:
  safe non-production rollback of created foundation records in reverse dependency order
  (children before parents), checking active child and `Position` references before deletion,
  reading SF back to confirm removal, and writing `Foundation_Remove_Result_*.json` journals.

### Changed
- Studio launcher: Config Compare EC runs on port 5081. Port 5080 is the Data Migration
  Utility's, so the launcher took DMU for a running Config Compare.

## [0.3.0] - 2026-12-26

### Added
- `sapsf_shared.ui`: zero-CDN offline design system (`tokens.css`, `theme-init.js`,
  `chrome.js`), persistent chmod-600 `studio_context.json` (client, engagement,
  active tenant alias, light/dark/system theme), native `<dialog>` **Cmd+K**
  command palette and engagement context modal, and unified `sf studio` hub.
- `sapsf_shared.reporting`: universal 4-artifact Client Engagement Pack engine
  (`sapsf-engagement-pack/v1`): offline Executive HTML / Print-to-PDF Dossier,
  styled 4-tab Excel Action Workbook (with pure-Python stdlib OOXML fallback),
  Control-Tower-validated `sapsf-assurance/v1` JSON, and SHA-256 `manifest.json`.
- Engagement Pack Studio UI at `/packs` (1-click demo preview/downloads and
  CSRF-protected JSON upload builder).
- New CLI commands: `sf studio`, `sf pack build`, `sf doctor`, and `sf demo`.

### Security
- Excel formula-injection neutralization and email/credential redaction across
  all generated assurance documents and workbooks.
- Strict CSP (`script-src 'self'`, `style-src 'self'`, `frame-ancestors 'none'`)
  and `X-Frame-Options: DENY` preserved on Studio Hub and all 12 flagship apps.

## [0.2.0] - 2026-08-23

### Added
- Versioned assurance and engagement-pack schemas, validation helpers, and
  synthetic examples for exchanging aggregate evidence between tools.
- RBP permission catalogue, role and assignment models, and permission scan
  reporting.
- Tenant snapshot storage, comparison helpers, audit logging, trusted
  pagination validation, retry helpers, and the `sf` command-line entry point.
- Header-first local-token controls and lazy top-level access to Flask helpers.

### Security
- **Fix OData injection in `$filter` builders.** `SFClient.get_entity_by_code()`
  and `build_odata_filter()` interpolated values into OData `$filter`
  expressions without escaping single quotes, allowing query manipulation and
  breaking on benign values (e.g. `O'Brien`). Added `odata_escape()` (doubles
  `'` per the OData v2 spec) and applied it at both call sites. Users on 0.1.0
  should upgrade.
- Prevent ambiguous write retries, constrain pagination URLs to the configured
  tenant, enforce CORS/CSRF and local-token boundaries, redact credentials from
  logs, use timing-safe token comparison, and create fallback credential files
  atomically with mode `0600`.

### Changed
- Add connection pooling, OAuth token caching, streamed iteration, structured
  SuccessFactors error handling, and explicit transient-read retry semantics.
- Parse XML through `defusedxml` and expose the new APIs from the package root
  without importing Flask for non-web consumers.
- Tests run from a clean checkout without an editable install.

## [0.1.0] - 2026-06-11

### Added
- Initial release: OData v2 `SFClient`, `AuthConfig` (basic / OAuth2 /
  certificate), `CredentialStore` (keyring with chmod-600 fallback), config
  loading, Flask base, and reporting utilities.
