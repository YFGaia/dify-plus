import logging

import pytest
import requests
from flask import Flask, Response

from models.ai_draw_extnd import ForwardingExtend
from services.billing_extend import AiDrawBilling


def _forward(app: Flask, monkeypatch: pytest.MonkeyPatch, result: requests.Response | Exception) -> Response:
    """Run the real forwarding path with a fixed charge and no external service."""

    def send(_session: requests.Session, _request: requests.PreparedRequest, **_kwargs: object) -> requests.Response:
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(AiDrawBilling, "calculate_user_billing_information", lambda *_args: (0.25, ""))
    forwarding = ForwardingExtend(address="https://example.invalid/", header="[]")
    with app.test_request_context("/extend/draw/task?param=private-query"):
        return AiDrawBilling.billing_forward(forwarding, ["draw", "task"], {}, "Bearer private-token", "draw/task")


@pytest.mark.parametrize("content_type", ["text/html", "image/svg+xml", "text/html\r\nX-Unsafe: value", ""])
def test_active_or_unknown_content_is_downloaded_without_upstream_headers(
    app: Flask, monkeypatch: pytest.MonkeyPatch, content_type: str
) -> None:
    result = requests.Response()
    result.status_code = 403
    result.headers.update(
        {
            "Content-Type": content_type,
            "Set-Cookie": "session=value",
            "Location": "https://example.invalid/",
            "X-Upstream": "x\r\nX-Unsafe: value",
        }
    )
    result._content = b"<html>private-response</html>"

    response = _forward(app, monkeypatch, result)

    assert response.status_code == 403
    assert response.data == result.content
    assert response.mimetype == "application/octet-stream"
    assert response.headers["Content-Disposition"] == "attachment"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response.headers["Content-Security-Policy"]
    for key in ("Set-Cookie", "Location", "X-Upstream", "X-Unsafe"):
        assert key not in response.headers


def test_forward_updates_json_charge_without_logging_private_data(
    app: Flask, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    result = requests.Response()
    result.status_code = 201
    result.headers.update({"Content-Type": "application/json; charset=utf-8", "Content-Length": "1"})
    result._content = b'{"value":"private-response","metadata":{"usage":{"tokens":5}}}'

    with caplog.at_level(logging.WARNING):
        response = _forward(app, monkeypatch, result)

    assert response.status_code == 201
    assert response.get_json() == {
        "value": "private-response",
        "metadata": {"usage": {"total_price": 0.25, "tokens": 5}},
    }
    assert response.content_length == len(response.data)
    assert "private-" not in caplog.text


def test_forward_preserves_raster_image_bytes(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    result = requests.Response()
    result.status_code = 200
    result.headers["Content-Type"] = "image/png"
    result._content = b"\x89PNG\r\n\x1a\n"
    response = _forward(app, monkeypatch, result)
    assert response.mimetype == "image/png"
    assert response.data == result.content
    assert "Content-Disposition" not in response.headers


def test_forward_failure_does_not_disclose_request_or_exception(
    app: Flask, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    response = _forward(app, monkeypatch, requests.ConnectionError("private-exception"))
    assert response.status_code == 500
    assert response.get_data(as_text=True) == "Forward request failed"
    assert "private-" not in caplog.text
