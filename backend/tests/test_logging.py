import json

import pytest
import structlog

from app.observability.logging import REDACTED, configure_logging


def test_sensitive_keys_are_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    structlog.reset_defaults()
    configure_logging("INFO", json=True)

    structlog.get_logger("test").info(
        "login_attempt",
        password="hunter2",
        refresh_token="rt-abc",
        authorization="Bearer xyz",
        email_count=3,
    )

    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["password"] == REDACTED
    assert line["refresh_token"] == REDACTED
    assert line["authorization"] == REDACTED
    assert line["email_count"] == 3
