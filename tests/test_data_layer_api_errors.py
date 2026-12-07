from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import data_layer


@pytest.mark.parametrize("token", [None, {}, {"access_token": "offline"}, "", "   "])
def test_execute_dax_query_rejects_invalid_token_before_http(token, monkeypatch) -> None:
    monkeypatch.setattr(
        data_layer.requests, "post",
        lambda *args, **kwargs: pytest.fail("Invalid token must not reach HTTP."),
    )
    expected = TypeError if not isinstance(token, str) else ValueError
    with pytest.raises(expected, match="access_token must"):
        data_layer.execute_dax_query(token, "workspace", "dataset", 'EVALUATE ROW("Value", 1)', True)


def _response(*, status_code: int, body: dict | None = None, text: str = "") -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.url = "https://api.powerbi.com/test"
    if body is not None:
        response._content = json.dumps(body).encode("utf-8")
        response.headers["Content-Type"] = "application/json"
    else:
        response._content = text.encode("utf-8")
    return response


def test_execute_dax_query_surfaces_power_bi_error_body(monkeypatch) -> None:
    response = _response(
        status_code=400,
        body={
            "error": {
                "code": "DatasetExecuteQueriesError",
                "message": "Column 'Group' cannot be found.",
            }
        },
    )
    monkeypatch.setattr(data_layer.requests, "post", lambda *args, **kwargs: response)

    with pytest.raises(RuntimeError) as error_info:
        data_layer.execute_dax_query(
            access_token="token",
            workspace_id="workspace",
            dataset_id="dataset-123",
            dax_query="EVALUATE ROW(\"Value\", 1)",
            verify_ssl=True,
        )

    message = str(error_info.value)
    assert "dataset-123" in message
    assert "HTTP 400" in message
    assert "Column 'Group' cannot be found." in message


def test_execute_dax_query_surfaces_non_json_http_error(monkeypatch) -> None:
    response = _response(status_code=503, text="Service temporarily unavailable")
    posts: list[int] = []
    sleeps: list[float] = []
    monkeypatch.setattr(data_layer.requests, "post", lambda *args, **kwargs: posts.append(1) or response)
    monkeypatch.setattr(data_layer.time, "sleep", sleeps.append)

    with pytest.raises(RuntimeError, match="Service temporarily unavailable"):
        data_layer.execute_dax_query(
            access_token="token",
            workspace_id="workspace",
            dataset_id="dataset-456",
            dax_query="EVALUATE ROW(\"Value\", 1)",
            verify_ssl=True,
        )
    # A transient service error is retried twice before it is reported.
    assert len(posts) == 3 and sleeps == list(data_layer.EXECUTE_QUERIES_RETRY_DELAYS)


def test_execute_dax_query_recovers_from_a_transient_server_error(monkeypatch) -> None:
    responses = [
        _response(status_code=500, body={"Message": "An error has occurred."}),
        _response(status_code=200, body={"results": [{"tables": [{"rows": [{"[Value]": 1}]}]}]}),
    ]
    sleeps: list[float] = []
    monkeypatch.setattr(data_layer.requests, "post", lambda *args, **kwargs: responses.pop(0))
    monkeypatch.setattr(data_layer.time, "sleep", sleeps.append)
    frame = data_layer.execute_dax_query("token", "workspace", "dataset", 'EVALUATE ROW("Value", 1)', True)
    assert frame.iloc[0, 0] == 1 and sleeps == [data_layer.EXECUTE_QUERIES_RETRY_DELAYS[0]]


def test_execute_dax_query_does_not_retry_query_errors(monkeypatch) -> None:
    posts: list[int] = []
    response = _response(status_code=400, body={"error": {"code": "DatasetExecuteQueriesError", "message": "Bad query"}})
    monkeypatch.setattr(data_layer.requests, "post", lambda *args, **kwargs: posts.append(1) or response)
    monkeypatch.setattr(data_layer.time, "sleep", lambda seconds: pytest.fail("a query error must not be retried"))
    with pytest.raises(RuntimeError, match="Bad query"):
        data_layer.execute_dax_query("token", "workspace", "dataset", 'EVALUATE ROW("Value", 1)', True)
    assert len(posts) == 1


def test_execute_dax_query_identifies_dataset_on_transport_failure(monkeypatch) -> None:
    def fail_request(*args, **kwargs):
        raise requests.ReadTimeout("read timed out")

    monkeypatch.setattr(data_layer.requests, "post", fail_request)

    with pytest.raises(RuntimeError) as error_info:
        data_layer.execute_dax_query(
            access_token="token",
            workspace_id="workspace",
            dataset_id="dataset-timeout",
            dax_query="EVALUATE ROW(\"Value\", 1)",
            verify_ssl=True,
        )

    message = str(error_info.value)
    assert "dataset-timeout" in message
    assert "read timed out" in message
