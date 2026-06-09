import pytest

import app.main as main


@pytest.fixture()
def data_files(tmp_path, monkeypatch):
    requests_file = tmp_path / "requests.json"
    results_file = tmp_path / "replay_results.json"
    requests_file.write_text("[]", encoding="utf-8")
    results_file.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "REQUESTS_FILE", requests_file)
    monkeypatch.setattr(main, "RESULTS_FILE", results_file)
    return requests_file, results_file


def sample_payload():
    return {
        "name": "local api",
        "url": "https://example.com",
        "raw_packet": (
            "POST /api?debug=1 HTTP/2\n"
            "Host: example.com\n"
            "Authorization: Bearer test\n"
            "Content-Type: application/json\n"
            "\n"
            '{"name": "demo"}'
        ),
        "tags": ["dev"],
        "notes": "example",
    }


@pytest.mark.anyio
async def test_create_list_update_delete_request(data_files):
    created = await main.create_request(main.RawRequestInput(**sample_payload()))
    record = created
    assert record["id"]
    assert record["created_at"]
    assert record["method"] == "POST"
    assert record["url"] == "https://example.com/api"
    assert record["query_params"] == {"debug": "1"}
    assert record["content_type"] == "application/json"
    assert record["body"] == {"name": "demo"}

    listed = await main.list_requests()
    assert len(listed) == 1

    payload = sample_payload()
    payload["name"] = "updated"
    updated = await main.update_request(record["id"], main.RawRequestInput(**payload))
    assert updated["name"] == "updated"
    assert updated["created_at"] == record["created_at"]

    deleted = await main.delete_request(record["id"])
    assert deleted == {"status": "deleted"}
    assert await main.list_requests() == []


def test_invalid_method_is_rejected(data_files):
    payload = sample_payload()
    payload["raw_packet"] = "TRACE /api HTTP/1.1\nHost: example.com"
    with pytest.raises(main.HTTPException):
        main.parse_raw_request(main.RawRequestInput(**payload))


@pytest.mark.anyio
async def test_replay_all_persists_results(data_files, monkeypatch):
    async def fake_send_http_request(item, timeout_seconds):
        return {
            "request_id": item["id"],
            "name": item["name"],
            "method": item["method"],
            "url": item["url"],
            "status_code": 200,
            "elapsed_ms": 1.2,
            "response_headers": {"content-type": "application/json"},
            "response_body_summary": '{"ok": true}',
            "success": True,
            "error": "",
            "executed_at": main.utc_now(),
        }

    monkeypatch.setattr(main, "send_http_request", fake_send_http_request)
    record = await main.create_request(main.RawRequestInput(**sample_payload()))
    results = await main.replay_all(
        main.ReplayOptions(interval_seconds=0, timeout_seconds=10, retry_count=0)
    )

    assert results[0]["request_id"] == record["id"]
    assert results[0]["status_code"] == 200
    stored_results = await main.replay_results()
    assert stored_results[0]["success"] is True
