import io
import logging
from contextlib import closing
from unittest.mock import Mock

import pytest

from sapsf_shared.client import SFClient
from sapsf_shared.exceptions import SFClientError
from sapsf_shared.logging_config import CredentialRedactionFilter


def capture():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(CredentialRedactionFilter())
    logger = logging.Logger("synthetic")
    logger.addHandler(handler)
    return logger, stream


@pytest.mark.parametrize(
    "message",
    [
        "password=%s",
        "client_secret: %s",
        "access_token=%s",
        "refresh_token=%s",
        "Authorization: Basic %s",
        "Bearer %s",
        "Cookie: session=%s; mode=test",
        "Set-Cookie: id=%s; Secure",
        "X-API-Key: %s",
        "SAMLResponse=%s",
        "<saml:Assertion>%s</saml:Assertion>",
        "https://name:%s@example.invalid/api",  # pragma: allowlist secret
        "-----BEGIN RSA PRIVATE KEY-----\n%s\n-----END RSA PRIVATE KEY-----",  # pragma: allowlist secret
        '{"password":"two words %s"}',  # pragma: allowlist secret
        "assertion=%s",
        "session_cookie=%s",
    ],
)
def test_credentials_are_removed_after_formatting(message):
    logger, stream = capture()
    logger.warning("retry " + message, "dummyMarker")
    assert "retry" in stream.getvalue()
    assert "dummyMarker" not in stream.getvalue()


def test_mapping_args_and_traceback():
    logger, stream = capture()
    try:
        raise ValueError("password=dummyMarker")
    except ValueError:
        logger.exception("HTTP %(code)d token=%(value)s", {"code": 401, "value": "dummyMarker"})
    output = stream.getvalue()
    assert "HTTP 401" in output and "ValueError" in output
    assert "dummyMarker" not in output


def test_structured_fields_are_not_mutated_in_place():
    fields = {"headers": {"Authorization": "Bearer dummyMarker"}, "status": 403}
    record = logging.makeLogRecord({"msg": fields, "extra_data": [fields]})
    CredentialRedactionFilter().filter(record)
    assert "dummyMarker" not in str((record.msg, record.extra_data))
    assert record.msg["status"] == 403
    assert "dummyMarker" in str(fields)


def test_client_error_keeps_status_and_diagnostic_code():
    error = SFClientError("LGN0015 password=dummyMarker", status_code=401)
    assert error.status_code == 401 and "LGN0015" in str(error)
    assert "dummyMarker" not in str(error)


def test_connection_error_is_safe_for_ui():
    client = Mock(base_url="https://tenant.invalid")
    client._request_with_retry.return_value.status_code = 401
    client._extract_error_body.return_value = "LGN0015 token=dummyMarker"
    ok, message = SFClient.test_connection(client)
    assert not ok and "LGN0015" in message and "dummyMarker" not in message


def test_setup_twice_preserves_handler_and_file_format(tmp_path):
    from sapsf_shared.logging_config import ColoredFormatter, protect_handlers

    logger = logging.Logger("offline")
    stream = logging.StreamHandler(io.StringIO())
    stream.setFormatter(ColoredFormatter("%(levelname)s %(message)s"))
    logger.addHandler(stream)
    with closing(logging.FileHandler(tmp_path / "app.log")) as destination:
        destination.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(destination)
        protect_handlers(logger)
        protect_handlers(logger)
        logger.warning("password=%s", "dummyMarker")
        assert len(destination.filters) == 1
        assert len(stream.filters) == 1
    assert (tmp_path / "app.log").read_text() == "WARNING password=[REDACTED]\n"


def test_flask_error_and_file_logging(tmp_path):
    from flask import abort

    from sapsf_shared.flask_base import create_app

    app = create_app("offline", log_dir=tmp_path)

    @app.get("/invalid")
    def invalid():
        app.logger.error("client_secret=%s", "dummyMarker")
        abort(400, description="password=dummyMarker")

    response = app.test_client().get("/invalid")
    assert response.status_code == 400
    assert b"dummyMarker" not in response.data
    output = (tmp_path / "app.log").read_text()
    assert "client_secret" in output and "dummyMarker" not in output


def test_error_attributes_do_not_disclose_credentials():
    error = SFClientError(
        "failed",
        body='{"refresh_token":"dummyMarker"}',
        url="https://tenant.invalid/odata/v2/X?api_key=dummyMarker",
    )
    assert "dummyMarker" not in str(vars(error))


def test_safe_mapping_argument_and_malformed_format():
    logger, stream = capture()
    logger.warning("context=%s", {"cookie": "dummyMarker"})
    logger.warning("password=%d", "dummyMarker")
    assert "dummyMarker" not in stream.getvalue()
    assert "context" in stream.getvalue()


def test_password_with_whitespace():
    logger, stream = capture()
    logger.error("password=%s", "two words dummyMarker")
    assert "dummyMarker" not in stream.getvalue()


def test_repeated_app_start_does_not_duplicate_file_records(tmp_path):
    from sapsf_shared.flask_base import create_app

    for _ in range(2):
        app = create_app("repeated", log_dir=tmp_path)
    app.logger.warning("diagnostic-probe")
    assert (tmp_path / "app.log").read_text().count("diagnostic-probe") == 1


@pytest.mark.parametrize(
    "message",
    [
        "auth_token=%s",
        "csrf_token=%s",
        "report_token=%s",
        "X-Report-Token: %s",
        "X-Auth-Token: %s",
        "X-CSRF-Token: %s",
        "X-SF-API-Key: %s",
        "JSESSIONID=%s; path=/",
        "MYSAPSSO2=%s; Secure",
        '{"accessToken": "%s"}',
        '{"clientSecret": "%s"}',
    ],
)
def test_portfolio_and_sap_tokens_are_redacted(message):
    logger, stream = capture()
    logger.warning(message, "dummyMarker")
    assert "dummyMarker" not in stream.getvalue()


def test_portfolio_and_sap_token_dict_fields_are_redacted():
    from sapsf_shared.redaction import redact_fields

    data = {
        "auth_token": "dummyMarker",
        "csrf_token": "dummyMarker",
        "report_token": "dummyMarker",
        "X-Report-Token": "dummyMarker",
        "X-Auth-Token": "dummyMarker",
        "X-CSRF-Token": "dummyMarker",
        "X-SF-API-Key": "dummyMarker",
        "JSESSIONID": "dummyMarker",
        "MYSAPSSO2": "dummyMarker",
        "accessToken": "dummyMarker",
        "clientSecret": "dummyMarker",  # pragma: allowlist secret
        "status": 200,
    }
    redacted = redact_fields(data)
    assert redacted["status"] == 200
    assert "dummyMarker" not in str(redacted)
    assert "dummyMarker" in str(data)


def test_trailing_diagnostic_fields_are_preserved():
    logger, stream = capture()
    logger.warning("token=%s status=200 entity=User", "dummyMarker")
    output = stream.getvalue()
    assert "dummyMarker" not in output
    assert "token=[REDACTED]" in output
    assert "status=200 entity=User" in output


def test_create_app_protects_existing_root_handlers():
    from sapsf_shared.flask_base import create_app

    root = logging.getLogger()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.addHandler(handler)
    try:
        create_app("root-protect-test")
        logging.getLogger("sapsf_shared.client").warning("auth_token=%s", "dummyMarker")
        output = stream.getvalue()
        assert "auth_token=[REDACTED]" in output
        assert "dummyMarker" not in output
    finally:
        root.removeHandler(handler)
