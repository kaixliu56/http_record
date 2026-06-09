from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urljoin, urlsplit, urlunsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl, field_validator

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
REQUESTS_FILE = DATA_DIR / "requests.json"
RESULTS_FILE = DATA_DIR / "replay_results.json"
ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
BODY_TYPES = {"none", "json", "form-data", "x-www-form-urlencoded", "text"}
BODY_SUMMARY_LIMIT = 2000


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_data_files() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for path in (REQUESTS_FILE, RESULTS_FILE):
        if not path.exists():
            path.write_text("[]", encoding="utf-8")


def read_json_list(path: Path) -> list[dict[str, Any]]:
    ensure_data_files()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"Invalid JSON storage: {path.name}") from exc
    if not isinstance(data, list):
        raise HTTPException(status_code=500, detail=f"Storage file must contain a JSON array: {path.name}")
    return data


def write_json_list(path: Path, data: list[dict[str, Any]]) -> None:
    ensure_data_files()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class RequestInput(BaseModel):
    name: str = Field(default="", max_length=120)
    method: str
    url: HttpUrl
    query_params: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    content_type: str = ""
    body_type: str = "none"
    body: Any = None
    raw_packet: str = ""
    tags: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=2000)

    @field_validator("method")
    @classmethod
    def validate_method(cls, value: str) -> str:
        method = value.upper()
        if method not in ALLOWED_METHODS:
            raise ValueError(f"method must be one of: {', '.join(sorted(ALLOWED_METHODS))}")
        return method

    @field_validator("body_type")
    @classmethod
    def validate_body_type(cls, value: str) -> str:
        body_type = value.strip().lower()
        if body_type not in BODY_TYPES:
            raise ValueError(f"body_type must be one of: {', '.join(sorted(BODY_TYPES))}")
        return body_type

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, value: dict[str, str]) -> dict[str, str]:
        return {str(k): str(v) for k, v in value.items()}

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        return [str(item).strip() for item in value if str(item).strip()]


class RequestRecord(RequestInput):
    id: str
    created_at: str


class ReplayOptions(BaseModel):
    interval_seconds: float = Field(default=0, ge=0, le=10)
    timeout_seconds: float = Field(default=10, gt=0, le=60)
    retry_count: int = Field(default=0, ge=0, le=3)


class UpdateRequest(RequestInput):
    pass


class RawRequestInput(BaseModel):
    name: str = Field(default="", max_length=120)
    url: HttpUrl
    raw_packet: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=2000)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        return [str(item).strip() for item in value if str(item).strip()]


def normalize_header_name(name: str) -> str:
    return "-".join(part.capitalize() for part in name.strip().split("-"))


def split_raw_packet(raw_packet: str) -> tuple[list[str], str]:
    normalized = raw_packet.replace("\r\n", "\n").replace("\r", "\n")
    if "\n\n" in normalized:
        head, body = normalized.split("\n\n", 1)
    else:
        head, body = normalized, ""
    lines = [line for line in head.split("\n") if line.strip()]
    if not lines:
        raise ValueError("raw packet must include a request line")
    return lines, body


def detect_body_type(content_type: str, body: str) -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if not body:
        return "none"
    if media_type == "application/json":
        return "json"
    if media_type == "multipart/form-data":
        return "form-data"
    if media_type == "application/x-www-form-urlencoded":
        return "x-www-form-urlencoded"
    return "text"


def parse_body(body_type: str, body: str) -> Any:
    if body_type == "none":
        return None
    if body_type == "json":
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body
    if body_type == "x-www-form-urlencoded":
        return dict(parse_qsl(body, keep_blank_values=True))
    return body


def merge_url_and_target(base_url: str, target: str) -> tuple[str, dict[str, Any]]:
    if target.startswith(("http://", "https://")):
        final_url = target
    elif target.startswith("/"):
        parsed_base = urlsplit(base_url)
        origin = urlunsplit((parsed_base.scheme, parsed_base.netloc, "", "", ""))
        final_url = urljoin(origin + "/", target.lstrip("/"))
    else:
        final_url = str(base_url)

    split_url = urlsplit(final_url)
    query_params = {
        key: values[0] if len(values) == 1 else values
        for key, values in parse_qs(split_url.query, keep_blank_values=True).items()
    }
    clean_url = urlunsplit((split_url.scheme, split_url.netloc, split_url.path, "", split_url.fragment))
    return clean_url, query_params


def parse_raw_request(payload: RawRequestInput) -> RequestInput:
    try:
        lines, body_text = split_raw_packet(payload.raw_packet)
        request_line = lines[0].split()
        if len(request_line) < 2:
            raise ValueError("request line must include method and path")
        method = request_line[0].upper()
        if method not in ALLOWED_METHODS:
            raise ValueError(f"method must be one of: {', '.join(sorted(ALLOWED_METHODS))}")
        target = request_line[1]

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" not in line:
                raise ValueError(f"invalid header line: {line}")
            key, value = line.split(":", 1)
            headers[normalize_header_name(key)] = value.strip()

        final_url, query_params = merge_url_and_target(str(payload.url), target)
        content_type = headers.get("Content-Type", "")
        body_type = detect_body_type(content_type, body_text)
        return RequestInput(
            name=payload.name,
            method=method,
            url=final_url,
            query_params=query_params,
            headers=headers,
            content_type=content_type,
            body_type=body_type,
            body=parse_body(body_type, body_text),
            raw_packet=payload.raw_packet,
            tags=payload.tags,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_data_files()
    yield


app = FastAPI(title="HTTP Request Recorder and Replay", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return (BASE_DIR / "app" / "static" / "index.html").read_text(encoding="utf-8")


def get_record_or_404(record_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    records = read_json_list(REQUESTS_FILE)
    for record in records:
        if record.get("id") == record_id:
            return records, record
    raise HTTPException(status_code=404, detail="request record not found")


@app.get("/api/requests")
async def list_requests() -> list[dict[str, Any]]:
    return read_json_list(REQUESTS_FILE)


@app.post("/api/requests")
async def create_request(payload: RawRequestInput) -> dict[str, Any]:
    parsed = parse_raw_request(payload)
    records = read_json_list(REQUESTS_FILE)
    record = RequestRecord(
        id=str(uuid4()),
        created_at=utc_now(),
        **parsed.model_dump(mode="json"),
    ).model_dump(mode="json")
    records.append(record)
    write_json_list(REQUESTS_FILE, records)
    return record


@app.get("/api/requests/{record_id}")
async def get_request(record_id: str) -> dict[str, Any]:
    _, record = get_record_or_404(record_id)
    return record


@app.put("/api/requests/{record_id}")
async def update_request(record_id: str, payload: RawRequestInput) -> dict[str, Any]:
    records, old_record = get_record_or_404(record_id)
    parsed = parse_raw_request(payload)
    updated = {
        **parsed.model_dump(mode="json"),
        "id": old_record["id"],
        "created_at": old_record["created_at"],
    }
    for index, record in enumerate(records):
        if record.get("id") == record_id:
            records[index] = updated
            break
    write_json_list(REQUESTS_FILE, records)
    return updated


@app.delete("/api/requests/{record_id}")
async def delete_request(record_id: str) -> dict[str, str]:
    records, _ = get_record_or_404(record_id)
    write_json_list(REQUESTS_FILE, [record for record in records if record.get("id") != record_id])
    return {"status": "deleted"}


@app.get("/api/requests-file")
async def download_requests() -> FileResponse:
    ensure_data_files()
    return FileResponse(REQUESTS_FILE, filename="requests.json", media_type="application/json")


@app.post("/api/requests-import")
async def import_requests(file: UploadFile = File(...)) -> dict[str, int]:
    content = await file.read()
    try:
        imported = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="uploaded file must be a valid JSON array") from exc
    if not isinstance(imported, list):
        raise HTTPException(status_code=400, detail="uploaded file must contain a JSON array")

    normalized: list[dict[str, Any]] = []
    for item in imported:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="every imported item must be an object")
        if item.get("id") and item.get("created_at"):
            payload = RequestRecord(**item)
            normalized.append(payload.model_dump(mode="json"))
        else:
            payload = parse_raw_request(RawRequestInput(**item))
            normalized.append(
                RequestRecord(
                    id=str(uuid4()),
                    created_at=utc_now(),
                    **payload.model_dump(mode="json"),
                ).model_dump(mode="json")
            )

    existing = read_json_list(REQUESTS_FILE)
    existing_ids = {item.get("id") for item in existing}
    for item in normalized:
        if item["id"] in existing_ids:
            item["id"] = str(uuid4())
        existing.append(item)
    write_json_list(REQUESTS_FILE, existing)
    return {"imported": len(normalized), "total": len(existing)}


def build_request_kwargs(record: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
    body_type = record.get("body_type") or "none"
    body = record.get("body")
    headers = dict(record.get("headers") or {})
    headers.pop("Content-Length", None)
    headers.pop("content-length", None)

    kwargs: dict[str, Any] = {
        "method": record["method"],
        "url": record["url"],
        "params": record.get("query_params") or {},
        "headers": headers,
        "timeout": timeout_seconds,
    }
    if body_type == "json" and body is not None:
        if isinstance(body, str):
            kwargs["content"] = body
        else:
            kwargs["json"] = body
    elif body_type in {"form-data", "x-www-form-urlencoded"} and body is not None:
        kwargs["data"] = body
    elif body_type == "text" and body is not None:
        kwargs["content"] = str(body)
    return kwargs


async def send_http_request(record: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
    started = time.perf_counter()
    async with httpx.AsyncClient(follow_redirects=False) as client:
        response = await client.request(**build_request_kwargs(record, timeout_seconds))
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    body_text = response.text
    response_text = "\n".join(
        [
            f"{response.http_version} {response.status_code} {response.reason_phrase}",
            *[f"{key}: {value}" for key, value in response.headers.items()],
            "",
            body_text,
        ]
    )
    return {
        "request_id": record.get("id"),
        "name": record.get("name", ""),
        "method": record.get("method"),
        "url": record.get("url"),
        "status_code": response.status_code,
        "elapsed_ms": elapsed_ms,
        "response_headers": dict(response.headers),
        "response_body_summary": body_text[:BODY_SUMMARY_LIMIT],
        "response_text": response_text,
        "success": response.status_code < 400,
        "error": "",
        "executed_at": utc_now(),
    }


async def execute_with_retries(record: dict[str, Any], options: ReplayOptions) -> dict[str, Any]:
    attempts = options.retry_count + 1
    last_error = ""
    for attempt in range(1, attempts + 1):
        try:
            result = await send_http_request(record, options.timeout_seconds)
            result["attempts"] = attempt
            return result
        except Exception as exc:  # noqa: BLE001 - failures must not stop batch replay.
            last_error = str(exc)
            if attempt < attempts:
                await asyncio.sleep(min(1, options.interval_seconds))
    return {
        "request_id": record.get("id"),
        "name": record.get("name", ""),
        "method": record.get("method"),
        "url": record.get("url"),
        "status_code": None,
        "elapsed_ms": None,
        "response_headers": {},
        "response_body_summary": "",
        "response_text": "",
        "success": False,
        "error": last_error,
        "executed_at": utc_now(),
        "attempts": attempts,
    }


@app.post("/api/test-request")
async def test_request(payload: RawRequestInput) -> dict[str, Any]:
    parsed = parse_raw_request(payload)
    record = {
        "id": "test",
        "created_at": utc_now(),
        **parsed.model_dump(mode="json"),
    }
    return await execute_with_retries(record, ReplayOptions())


@app.post("/api/requests/{record_id}/replay")
async def replay_one(record_id: str, options: ReplayOptions) -> dict[str, Any]:
    _, record = get_record_or_404(record_id)
    result = await execute_with_retries(record, options)
    results = read_json_list(RESULTS_FILE)
    results.append(result)
    write_json_list(RESULTS_FILE, results)
    return result


@app.post("/api/replay")
async def replay_all(options: ReplayOptions) -> list[dict[str, Any]]:
    records = read_json_list(REQUESTS_FILE)
    batch_results: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        if index > 0 and options.interval_seconds:
            await asyncio.sleep(options.interval_seconds)
        batch_results.append(await execute_with_retries(record, options))
    stored_results = read_json_list(RESULTS_FILE)
    stored_results.extend(batch_results)
    write_json_list(RESULTS_FILE, stored_results)
    return batch_results


@app.get("/api/replay-results")
async def replay_results() -> list[dict[str, Any]]:
    return read_json_list(RESULTS_FILE)
