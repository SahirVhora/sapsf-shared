"""OData v2 HTTP client for SAP SuccessFactors.

Features:
  - requests.Session with configurable auth (Basic, OAuth, Certificate)
  - 3 retries with exponential back-off on 429 and 5xx
  - Automatic OData __next pagination
  - Configurable per-request timeout
  - Context-manager support for automatic cleanup
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterator, Mapping
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from sapsf_shared.auth import AuthConfig, build_requests_auth
from sapsf_shared.exceptions import AmbiguousWriteError, SFClientError
from sapsf_shared.pagination import trusted_pagination_url
from sapsf_shared.utils import odata_escape

from .redaction import redact

logger = logging.getLogger(__name__)

# HTTP status codes that trigger a retry
RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_RETRIES = 3
BACKOFF_SECONDS = (1, 2, 4)
MAX_RETRY_AFTER_SECONDS = 60
RETRYABLE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def retry_wait_seconds(resp: requests.Response | None, attempt: int) -> float:
    """Return the back-off before the next attempt.

    A numeric ``Retry-After`` header on a 429/503 is honoured (capped at
    MAX_RETRY_AFTER_SECONDS) so throttled calls wait as long as the tenant
    asks instead of burning the remaining attempts. Otherwise the fixed
    exponential schedule applies.
    """
    fallback = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
    if resp is None:
        return fallback
    headers = getattr(resp, "headers", None)
    value = headers.get("Retry-After") if isinstance(headers, Mapping) else None
    if isinstance(value, str) and value.strip().isdigit():
        return float(min(int(value.strip()), MAX_RETRY_AFTER_SECONDS))
    return fallback


class SFClient:
    """Thin OData v2 client bound to ONE SuccessFactors tenant.

    Usage:
        config = AuthConfig(base_url="https://api.sapsf.com", username="...", password="...")
        with SFClient(config) as client:
            records = client.get_entity_by_code("FODepartment", "IT")
    """

    def __init__(
        self,
        auth_config: AuthConfig,
        *,
        # SuccessFactors serves up to 1000 records per OData v2 page; smaller
        # pages only multiply round trips.
        default_top: int = 1000,
        json_indent: int | None = None,
        pool_connections: int = 10,
        pool_maxsize: int = 20,
    ) -> None:
        self.config = auth_config
        raw_url = auth_config.base_url.rstrip("/")
        # Auto-append /odata/v2 if the URL doesn't already include an OData path
        if "/odata" not in raw_url.lower():
            self.base_url = f"{raw_url}/odata/v2"
        else:
            self.base_url = raw_url
        self.default_top = default_top
        self.json_indent = json_indent

        auth_obj, cert = build_requests_auth(auth_config)

        self._session = requests.Session()
        self._session.auth = auth_obj  # type: ignore[assignment]
        if cert:
            self._session.cert = cert
        self._session.headers.update(
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
        )

        # Connection pooling for reuse across requests
        adapter = HTTPAdapter(
            pool_connections=pool_connections,
            pool_maxsize=pool_maxsize,
            max_retries=0,  # we handle retries ourselves
        )
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _url(self, entity_set: str) -> str:
        return f"{self.base_url}/{entity_set}"

    def _trusted_pagination_url(self, candidate: str, current_url: str) -> str:
        """Resolve a next link and fail closed before credentials are reused."""
        return trusted_pagination_url(self.base_url, candidate, current_url)

    def _request_with_retry(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> requests.Response:
        """Execute a request, retrying transient failures only for safe methods.

        A failed write response is ambiguous: the server may have committed the
        mutation before the response was lost. Replaying it here could create a
        duplicate, so callers must reconcile target state instead.
        """
        method = method.upper()
        may_retry = method in RETRYABLE_METHODS
        kwargs.setdefault("allow_redirects", False)
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = self._session.request(method, url, timeout=self.config.timeout_sec, **kwargs)
                if resp.status_code not in RETRY_STATUS_CODES:
                    return resp
                if not may_retry:
                    raise AmbiguousWriteError(
                        f"{method} outcome is unknown after HTTP {resp.status_code}; "
                        "reconcile target state before retrying",
                        method=method,
                        status_code=resp.status_code,
                        body=resp.text[:2000],
                        url=url,
                    )
                wait = retry_wait_seconds(resp, attempt)
                logger.warning(
                    "HTTP %s from %s (attempt %d/%d) - retrying in %ds",
                    resp.status_code,
                    redact(url),
                    attempt + 1,
                    MAX_RETRIES,
                    wait,
                )
                last_exc = None
                if attempt < MAX_RETRIES - 1:
                    time.sleep(wait)
            except AmbiguousWriteError:
                raise
            except requests.exceptions.RequestException as exc:
                if not may_retry:
                    raise AmbiguousWriteError(
                        f"{method} outcome is unknown after a network error; "
                        "reconcile target state before retrying",
                        method=method,
                        url=url,
                    ) from exc
                wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
                logger.warning(
                    "Request error on %s (attempt %d/%d): %s - retrying in %ds",
                    redact(url),
                    attempt + 1,
                    MAX_RETRIES,
                    type(exc).__name__,
                    wait,
                )
                last_exc = exc
                if attempt < MAX_RETRIES - 1:
                    time.sleep(wait)

        if last_exc:
            raise SFClientError(
                f"Request failed after {MAX_RETRIES} attempts: {last_exc}",
                url=url,
            )
        # All retries exhausted, return the last (still bad) response
        return resp

    def _check_response(self, resp: requests.Response, url: str) -> dict[str, Any]:
        """Parse JSON, handle auth errors, and return the OData payload dict."""
        self._raise_for_status(resp, url)
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise SFClientError(
                f"Non-JSON response from {url}: {exc}",
                body=resp.text[:500],
                url=url,
            ) from exc

    def _raise_for_status(self, resp: requests.Response, url: str) -> None:
        """Raise SFClientError for redirects, auth failures and other HTTP errors."""
        if 300 <= resp.status_code < 400:
            raise SFClientError(
                "Rejected redirect from credentialed SuccessFactors request",
                status_code=resp.status_code,
                url=url,
            )
        if resp.status_code == 401:
            body = self._extract_error_body(resp)
            message = "Authentication failed - check username, password, and company_id"
            if body:
                message = f"Authentication failed: {body}"
            raise SFClientError(
                message,
                status_code=401,
                body=body,
                url=url,
            )
        if resp.status_code == 403:
            body = self._extract_error_body(resp)
            message = "Access denied - check API user permissions"
            if body:
                message = f"Access denied: {body}"
            raise SFClientError(
                message,
                status_code=403,
                body=body,
                url=url,
            )
        if resp.status_code >= 400:
            body = resp.text[:2000]
            raise SFClientError(
                f"HTTP {resp.status_code} from {url}",
                status_code=resp.status_code,
                body=body,
                url=url,
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_metadata(self, entity_set: str | None = None) -> str:
        """Return the OData ``$metadata`` XML for one entity set, or the whole service.

        Uses the same credentials, retries and redirect refusal as ``get``. The XML
        describes fields (type, length, required, visible, picklist); it holds no
        employee data.
        """
        url = self._url(f"{entity_set}/$metadata" if entity_set else "$metadata")
        resp = self._request_with_retry("GET", url, headers={"Accept": "application/xml"})
        self._raise_for_status(resp, url)
        return resp.text

    def get_count(
        self,
        entity_set: str,
        *,
        filter_expr: str | None = None,
        params: dict[str, str] | None = None,
    ) -> int:
        """Return the integer count from ``<entity_set>/$count``."""
        url = self._url(f"{entity_set}/$count")
        query: dict[str, str] = dict(params) if params else {}
        if filter_expr:
            query["$filter"] = filter_expr
        resp = self._request_with_retry("GET", url, params=query or None)
        self._raise_for_status(resp, url)
        raw = (resp.text or "").strip().lstrip("\ufeff")
        try:
            return int(raw)
        except ValueError as exc:
            raise SFClientError(
                f"Non-integer $count response from {url}: {raw[:120]!r}",
                body=raw[:500],
                url=url,
            ) from exc

    def get(
        self,
        entity_set: str,
        *,
        top: int | None = None,
        skip: int = 0,
        select: list[str] | None = None,
        expand: list[str] | None = None,
        filter_expr: str | None = None,
        orderby: str | None = None,
        params: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch all records for *entity_set* with automatic pagination.

        Args:
            entity_set: OData entity set name (e.g. "FODepartment")
            top: Max records per page (default: self.default_top)
            skip: Initial $skip value
            select: Fields to $select
            expand: Navigation properties to $expand
            filter_expr: OData $filter expression
            orderby: OData $orderby expression
            params: Any additional query parameters

        Returns:
            Flat list of record dicts from d.results across all pages.
        """
        url = self._url(entity_set)
        query: dict[str, str] = {
            "$format": "json",
            "$top": str(top or self.default_top),
            "$skip": str(skip),
        }
        if select:
            query["$select"] = ",".join(select)
        if expand:
            query["$expand"] = ",".join(expand)
        if filter_expr:
            query["$filter"] = filter_expr
        if orderby:
            query["$orderby"] = orderby
        if params:
            query.update(params)

        return self._paginate(url, query)

    def get_iter(
        self,
        entity_set: str,
        *,
        top: int | None = None,
        skip: int = 0,
        select: list[str] | None = None,
        expand: list[str] | None = None,
        filter_expr: str | None = None,
        orderby: str | None = None,
        params: dict[str, str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield records one at a time with constant memory.

        Identical to get() but returns a generator instead of loading
        all pages into a single list. Use this for large datasets
        (500k+ records) to avoid O(n) memory.

        Args:
            entity_set: OData entity set name
            top: Max records per page
            skip: Initial $skip value
            select: Fields to $select
            expand: Navigation properties to $expand
            filter_expr: OData $filter expression
            orderby: OData $orderby expression
            params: Any additional query parameters

        Yields:
            One record dict at a time.
        """
        url = self._url(entity_set)
        query: dict[str, str] = {
            "$format": "json",
            "$top": str(top or self.default_top),
            "$skip": str(skip),
        }
        if select:
            query["$select"] = ",".join(select)
        if expand:
            query["$expand"] = ",".join(expand)
        if filter_expr:
            query["$filter"] = filter_expr
        if orderby:
            query["$orderby"] = orderby
        if params:
            query.update(params)

        for batch in self._iter_pages(url, query):
            yield from batch

    def get_entity_by_code(
        self,
        entity_set: str,
        external_code: str,
        *,
        expand: str | None = None,
        extra_params: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch all records where externalCode = *external_code*.

        Args:
            expand: comma-separated navigation properties to $expand
            extra_params: additional OData query params to merge in
        """
        url = self._url(entity_set)
        params: dict[str, str] = {
            "$filter": f"externalCode eq '{odata_escape(external_code)}'",
            "$format": "json",
            "$top": str(self.default_top),
        }
        if expand:
            params["$expand"] = expand
        if extra_params:
            params.update(extra_params)
        return self._paginate(url, params)

    def _paginate(
        self,
        url: str,
        params: dict[str, str] | None,
    ) -> list[dict[str, Any]]:
        """Collect every page returned by the OData endpoint."""
        results: list[dict[str, Any]] = []
        for batch in self._iter_pages(url, params):
            results.extend(batch)
        return results

    def _iter_pages(
        self,
        url: str,
        params: dict[str, str] | None,
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield pages, with a numeric-$skip fallback for SF endpoints without __next.

        Some SuccessFactors OData v2 endpoints return a full ``$top`` page but
        omit ``d.__next``. In that case, continue from the next numeric
        ``$skip`` offset until a short or empty page is returned. If the server
        supplies ``__next`` at any point, its trusted same-origin link remains
        authoritative and the numeric fallback is disabled.
        """
        next_url: str | None = url
        base_params = dict(params) if params else None
        request_params = dict(base_params) if base_params else None
        page_size = int(base_params.get("$top", "0")) if base_params else 0
        numeric_skip = int(base_params.get("$skip", "0")) if base_params else 0
        server_pagination = False
        seen_requests: set[tuple[str, tuple[tuple[str, str], ...]]] = set()

        while next_url:
            request_key = (
                next_url,
                tuple(sorted((request_params or {}).items())),
            )
            if request_key in seen_requests:
                raise SFClientError("Detected OData pagination cycle", url=next_url)
            seen_requests.add(request_key)
            resp = self._request_with_retry(
                "GET",
                next_url,
                params=request_params,
            )
            payload = self._check_response(resp, next_url or url)
            data = payload.get("d", {})
            batch = data.get("results", [])
            yield batch

            candidate = data.get("__next")
            if candidate:
                server_pagination = True
                next_url = self._trusted_pagination_url(candidate, next_url)
                request_params = None
                continuation = " [has next]"
            elif (
                not server_pagination
                and base_params is not None
                and page_size > 0
                and len(batch) >= page_size
            ):
                numeric_skip += len(batch)
                request_params = {**base_params, "$skip": str(numeric_skip)}
                next_url = url
                continuation = " [numeric $skip fallback]"
            else:
                next_url = None
                request_params = None
                continuation = ""
            logger.debug(
                "GET %s → %d records%s",
                redact(next_url or url),
                len(batch),
                continuation,
            )

    def post(
        self,
        entity_set: str,
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        """POST *payload* to *entity_set*.

        Returns (http_status_code, response_body_dict).
        Raises SFClientError on network / parsing failures only.
        """
        url = self._url(entity_set)
        logger.debug("POST %s", redact(url))
        resp = self._request_with_retry("POST", url, json=payload)
        body = self._check_response(resp, url)
        return resp.status_code, body

    def patch(
        self,
        entity_set: str,
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        """PATCH (upsert) *payload* to *entity_set*.

        Returns (http_status_code, response_body_dict).
        """
        url = self._url(entity_set)
        logger.debug("PATCH %s", redact(url))
        resp = self._request_with_retry("PATCH", url, json=payload)
        body = self._check_response(resp, url)
        return resp.status_code, body

    def delete(
        self,
        entity_set: str,
        key: str,
    ) -> int:
        """DELETE a record by key. Returns HTTP status code."""
        url = f"{self._url(entity_set)}('{odata_escape(key)}')"
        resp = self._request_with_retry("DELETE", url)
        return resp.status_code

    def delete_uri(self, entity_uri: str) -> tuple[int, str]:
        """DELETE an OData entity by relative URI (supports composite dated keys).

        Never retries ambiguous writes; returns ``(http_status_code, error_message)``.
        """
        url = self._url(entity_uri)
        logger.debug("DELETE %s", redact(url))
        resp = self._request_with_retry("DELETE", url)
        if resp.status_code >= 400:
            return resp.status_code, self._extract_error_body(resp) or f"HTTP {resp.status_code}"
        return resp.status_code, ""

    def entity_exists(
        self,
        entity_set: str,
        external_code: str,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Check whether an active record exists in *entity_set*.

        Returns (exists: bool, first_record: dict | None).
        The caller should apply effective-dating logic to select the active record.
        """
        records = self.get_entity_by_code(entity_set, external_code)
        if not records:
            return False, None
        return True, records[0]

    def test_connection(self) -> tuple[bool, str]:
        """Quick connectivity check. Returns (ok, message).

        On failure, includes the SF error body so the user can see WHY
        (e.g. "[LGN0015]Authentication failed" vs "Connection refused").
        Body is trimmed to 200 chars to keep the message UI-friendly.
        """
        try:
            # Use User/$count - returns a simple JSON number, avoids
            # Accept header issues with the XML-only $metadata endpoint
            url = f"{self.base_url}/User/$count"
            resp = self._request_with_retry("GET", url)
            if resp.status_code == 200:
                return True, "Connected successfully"
            if resp.status_code == 404:
                # Some tenants don't expose User; try $metadata as fallback
                url = f"{self.base_url}/$metadata"
                resp = self._request_with_retry("GET", url)
                if resp.status_code in (200, 201):
                    return True, "Connected successfully"
            body = self._extract_error_body(resp)
            if body:
                return False, redact(f"HTTP {resp.status_code} - {body}")
            return False, f"HTTP {resp.status_code}"
        except SFClientError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, redact(f"Connection error: {exc}")

    @staticmethod
    def _extract_error_body(resp) -> str:
        """Pull a short, UI-friendly error message out of a failed response.

        SuccessFactors returns XML like:
          <error xmlns="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata">
            <code>LGN0015</code>
            <message xml:lang="en">Authentication failed...</message>
          </error>
        We want "[CODE] message" so the user can both identify the error
        (LGN0015) and read the human explanation. For non-XML bodies,
        fall back to the raw text.
        """
        try:
            raw = (resp.text or "").strip()
            if not raw:
                return ""
            code = ""
            message = ""
            code_m = re.search(r"<code[^>]*>(.*?)</code>", raw, re.S | re.I)
            if code_m:
                code = code_m.group(1).strip()
            msg_m = re.search(r"<message[^>]*>(.*?)</message>", raw, re.S | re.I)
            if msg_m:
                message = re.sub(r"\s+", " ", msg_m.group(1)).strip()
            if code and message:
                return f"[{code}] {message}"[:240]
            if message:
                return message[:200]
            if code:
                return f"[{code}]"[:200]
            # Plain text body (no XML structure)
            return re.sub(r"\s+", " ", raw).strip()[:200]
        except Exception as exc:
            logger.warning("Failed to extract error body: %s", exc)
            return ""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> SFClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
