"""Shared OData upsert response parsing, timeouts, and production tenant guards."""

from __future__ import annotations

from typing import Any

UPSERT_TIMEOUT_SEC = 300
NOT_SAVED_MESSAGE = (
    "Not saved: another row in this batch caused SF to reject the whole batch. Resend this row."
)
UNCONFIRMED_PREFIX = "Not confirmed by SF: "
PROD_TENANT_HINTS: tuple[str, ...] = ("prod", "prd", "live")


def is_production_tenant(*values: str) -> bool:
    """Return True when any tenant identifier/URL looks like a production environment."""
    haystack = " ".join(str(v).strip() for v in values if v and str(v).strip()).lower()
    if not haystack:
        return False
    return any(hint in haystack for hint in PROD_TENANT_HINTS)


def _extract_error_message(status_code: int, body: Any) -> str:
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            if isinstance(msg, dict) and msg.get("value"):
                return str(msg["value"])
            if msg:
                return str(msg)
        if err:
            return str(err)
    return f"HTTP {status_code}"


def parse_upsert_response(
    status_code: int,
    body: Any,
    row_count: int,
) -> list[tuple[str, str]]:
    """Parse an SF OData ``/upsert`` response into ``(status, message)`` per row sent.

    Statuses returned:
      - ``OK``: SF explicitly accepted the row.
      - ``WARNING``: SF accepted the row with a warning message.
      - ``NOT_SAVED``: SF returned ``ACCEPTED`` (rolled back because another row in the
        batch failed); safe to resend without counting as a row failure.
      - ``UNCONFIRMED``: SF did not give a clear per-row status; reconcile before retrying.
      - ``ERROR``: SF explicitly rejected the row or returned a non-2xx HTTP error.
    """
    if row_count <= 0:
        return []
    raw_results = body.get("d") if isinstance(body, dict) else None
    if isinstance(raw_results, dict) and isinstance(raw_results.get("results"), list):
        raw_results = raw_results["results"]
    elif isinstance(raw_results, dict) and "status" in raw_results:
        raw_results = [raw_results]

    if isinstance(raw_results, list) and len(raw_results) == row_count:
        outcomes: list[tuple[str, str]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                outcomes.append(("ERROR", str(item)))
                continue
            st = str(item.get("status") or "").strip().upper()
            msg = str(item.get("message") or "").strip()
            if st in {"OK", "SUCCESS"}:
                outcomes.append(("OK", ""))
            elif st == "WARNING":
                outcomes.append(("WARNING", msg))
            elif st == "ACCEPTED":
                outcomes.append(("NOT_SAVED", NOT_SAVED_MESSAGE))
            elif not st:
                outcomes.append(("UNCONFIRMED", UNCONFIRMED_PREFIX + "SF gave this row no status."))
            else:
                outcomes.append(("ERROR", msg or f"SF returned status '{st}'"))
        return outcomes

    if 200 <= status_code < 300:
        given = len(raw_results) if isinstance(raw_results, list) else 0
        reason = UNCONFIRMED_PREFIX + f"SF answered for {given} of {row_count} rows in this batch."
        return [("UNCONFIRMED", reason)] * row_count

    err_msg = _extract_error_message(status_code, body)
    return [("ERROR", err_msg)] * row_count
