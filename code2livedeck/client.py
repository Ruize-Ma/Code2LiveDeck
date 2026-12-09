"""OpenAI-compatible multimodal chat and image API transport."""
from __future__ import annotations

import datetime
import gzip
import json
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx


def classify_http_error(status_code: int, body_text: str) -> tuple[str, bool]:
    """Classify server failures separately from requests that need user changes."""
    text = body_text.lower()
    if status_code == 429:
        return "rate_limit", True
    if status_code in {500, 502, 503, 504, 529}:
        return "server_error", True
    if status_code in {401, 403}:
        return "auth_error", False
    if status_code == 400:
        if any(word in text for word in ("context length", "context_length", "maximum context", "too many tokens", "input is too long")):
            return "context_limit", False
        if "repetitive tool" in text:
            return "repetitive_tool_calls", False
        if any(word in text for word in ("content_filter", "content management policy", "data_inspection_failed")):
            return "content_policy", False
        return "invalid_request", False
    return ("client_error", False) if 400 <= status_code < 500 else ("server_error", True)

def redact(text: Any, secret: str | None = None) -> str:
    s = str(text or "")
    if secret:
        s = s.replace(secret, "[REDACTED]")
    s = re.sub(r"(?i)(Bearer\s+)\S+", r"\1[REDACTED]", s)
    s = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[REDACTED]", s)
    return s

def exception_chain(exc: BaseException, secret: str | None = None, limit: int = 6) -> list[str]:
    chain: list[str] = []
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen and len(chain) < limit:
        seen.add(id(cur))
        msg = redact(str(cur), secret)[:240]
        chain.append(f"{type(cur).__name__}: {msg}" if msg else type(cur).__name__)
        cur = cur.__cause__ or cur.__context__
    return chain

class APIError(RuntimeError):
    """Structured API/transport error with explicit retryability and diagnostic metadata."""

    def __init__(
        self,
        message: str,
        *,
        category: str,
        retryable: bool,
        status_code: int | None = None,
        request_id: str | None = None,
        stage: str = "http",
        payload_bytes_raw: int | None = None,
        payload_bytes_wire: int | None = None,
        elapsed_s: float | None = None,
        attempts: int = 1,
        error_chain: list[str] | None = None,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
        self.request_id = request_id
        self.stage = stage
        self.payload_bytes_raw = payload_bytes_raw
        self.payload_bytes_wire = payload_bytes_wire
        self.elapsed_s = elapsed_s
        self.attempts = attempts
        self.error_chain = error_chain or []
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return dict(
            category=self.category,
            retryable=self.retryable,
            status_code=self.status_code,
            request_id=self.request_id,
            stage=self.stage,
            payload_bytes_raw=self.payload_bytes_raw,
            payload_bytes_wire=self.payload_bytes_wire,
            elapsed_s=self.elapsed_s,
            attempts=self.attempts,
            error_chain=self.error_chain,
            detail=self.detail[:800],
            message=str(self)[:1000],
        )

class StreamIncompleteError(RuntimeError):
    """Raised when an SSE stream closes without a terminal event or valid tool JSON."""

def _classify_transport_error(exc: Exception) -> tuple[str, str, bool]:
    """Return (stage, category, retryable) for an httpx / stream exception."""
    if isinstance(exc, StreamIncompleteError):
        return "stream", "stream_incomplete", True
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect", "transport_timeout", True
    if isinstance(exc, httpx.WriteTimeout):
        return "write", "transport_timeout", True
    if isinstance(exc, httpx.ReadTimeout):
        return "read", "transport_timeout", True
    if isinstance(exc, httpx.PoolTimeout):
        return "pool", "transport_timeout", True
    if isinstance(exc, httpx.TimeoutException):
        return "timeout", "transport_timeout", True
    if isinstance(exc, httpx.ConnectError):
        return "connect", "transport_connection", True
    if isinstance(exc, httpx.WriteError):
        return "write", "transport_connection", True
    if isinstance(exc, httpx.ReadError):
        return "read", "transport_connection", True
    if isinstance(exc, httpx.RemoteProtocolError):
        return "protocol", "transport_connection", True
    if isinstance(exc, (httpx.TransportError, httpx.HTTPError)):
        return "transport", "transport_connection", True
    return "parse", "response_parse_error", True

def _iter_sse_lines(response: httpx.Response):
    """Yield UTF-8 decoded SSE lines split strictly on ASCII LF (0x0A).

    Avoids str.splitlines(), which silently splits inside UTF-8 payloads on
    U+0085 (NEL), U+2028 (LS), and U+2029 (PS).
    """
    buf = b""
    for chunk in response.iter_bytes():
        if not chunk:
            continue
        buf += chunk
        while b"\n" in buf:
            line_b, buf = buf.split(b"\n", 1)
            yield line_b.rstrip(b"\r").decode("utf-8", errors="replace")
    if buf:
        yield buf.rstrip(b"\r").decode("utf-8", errors="replace")

def _parse_openai_sse(response: httpx.Response, secret: str | None = None) -> dict[str, Any]:
    resp_id = ""
    model = ""
    usage: dict[str, Any] = {}
    finish_reason: str | None = None
    saw_done = False
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_by_idx: dict[int, dict[str, Any]] = {}

    for line in _iter_sse_lines(response):
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw:
            continue
        if raw == "[DONE]":
            saw_done = True
            break
        try:
            obj = json.loads(raw)
        except ValueError as ex:
            raise StreamIncompleteError(f"malformed OpenAI SSE JSON: {str(ex)[:160]}") from ex

        if "error" in obj and obj["error"]:
            detail = redact(json.dumps(obj["error"], ensure_ascii=False), secret)[:700]
            cat, retryable = classify_http_error(500, detail)
            raise APIError(
                f"API stream error ({cat}): {detail}",
                category=cat,
                retryable=retryable,
                stage="stream",
                detail=detail,
            )

        resp_id = obj.get("id") or resp_id
        model = obj.get("model") or model
        if obj.get("usage"):
            usage = obj["usage"]
        choices = obj.get("choices") or []
        if not choices:
            continue
        c0 = choices[0]
        if c0.get("finish_reason") is not None:
            finish_reason = c0["finish_reason"]
        delta = c0.get("delta") or {}
        if delta.get("content"):
            content_parts.append(delta["content"])
        if delta.get("reasoning_content"):
            reasoning_parts.append(delta["reasoning_content"])
        for tc in delta.get("tool_calls") or []:
            idx = int(tc.get("index", len(tool_calls_by_idx)))
            entry = tool_calls_by_idx.setdefault(
                idx,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if tc.get("id"):
                entry["id"] = tc["id"]
            if tc.get("type"):
                entry["type"] = tc["type"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                entry["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                entry["function"]["arguments"] += fn["arguments"]

    if finish_reason is None and not saw_done:
        raise StreamIncompleteError("OpenAI SSE stream ended without finish_reason or [DONE]")

    tool_calls: list[dict[str, Any]] = []
    for idx in sorted(tool_calls_by_idx.keys()):
        tc = tool_calls_by_idx[idx]
        arg_s = tc["function"]["arguments"]
        if not arg_s.strip():
            tc["function"]["arguments"] = "{}"
        else:
            try:
                json.loads(arg_s)
            except ValueError as ex:
                if finish_reason == "length":
                    # Truncated mid tool_call by max_tokens; let caller classify output_limit.
                    tool_calls = []
                    break
                raise StreamIncompleteError(
                    f"incomplete OpenAI tool_call JSON for {tc['function'].get('name')}: {str(ex)[:120]}"
                ) from ex
        tool_calls.append(tc)

    msg: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        msg["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls:
        msg["tool_calls"] = tool_calls

    return {
        "id": resp_id,
        "model": model,
        "choices": [{"index": 0, "message": msg, "finish_reason": finish_reason}],
        "usage": usage,
    }

def openai_messages(messages):
    out = []
    images = []
    for m in messages:
        if m["role"] != "tool" and images:
            out.append({"role": "user", "content": images})
            images = []
        row = {
            k: v
            for k, v in m.items()
            if not k.startswith("_") and k in {"role", "content", "tool_calls", "tool_call_id", "reasoning_content"}
        }
        if m["role"] == "tool" and isinstance(m["content"], list):
            row["content"] = "\n".join(b["text"] for b in m["content"] if b["type"] == "text")
            images += [b for b in m["content"] if b["type"] == "image_url"]
        out.append(row)
    if images:
        out.append({"role": "user", "content": images})
    return out


def _append_event(path: Path | None, record: dict[str, Any]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def request_json(
    url: str,
    body: dict[str, Any],
    key: str | None = None,
    attempts: int = 8,
    *,
    stream: bool = False,
    connect_timeout: float = 30.0,
    write_timeout: float = 300.0,
    read_timeout: float = 600.0,
    use_gzip: bool = False,
    event_log: Path | None = None,
    telemetry_sink: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send JSON or SSE requests with bounded retries and redacted diagnostics."""
    if attempts < 1:
        raise ValueError("attempts must be positive")
    payload = dict(body)
    if stream:
        payload["stream"] = True
        payload.setdefault("stream_options", {"include_usage": True})
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    wire = gzip.compress(raw, compresslevel=6) if use_gzip and len(raw) >= 1024 else raw
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if wire is not raw:
        headers["Content-Encoding"] = "gzip"
    timeout = httpx.Timeout(connect=connect_timeout, write=write_timeout, read=read_timeout, pool=30.0)
    last_error = None

    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            record = {
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "attempt": attempt,
                "max_attempts": attempts,
                "url_path": urlsplit(url).path,
                "model": payload.get("model"),
                "stream": stream,
                "requested_max_tokens": payload.get("max_tokens"),
                "payload_bytes_raw": len(raw),
                "payload_bytes_wire": len(wire),
                **(meta or {}),
            }
            try:
                with client.stream("POST", url, headers=headers, content=wire) as response:
                    request_id = response.headers.get("x-request-id", "")
                    record.update(status_code=response.status_code, request_id=request_id)
                    if not response.is_success:
                        detail = redact(response.read().decode("utf-8", errors="replace"), key)
                        category, retryable = classify_http_error(response.status_code, detail)
                        raise APIError(
                            f"API HTTP {response.status_code} ({category}): {detail[:700]}",
                            category=category,
                            retryable=retryable,
                            status_code=response.status_code,
                            request_id=request_id,
                            detail=detail[:700],
                        )
                    if stream:
                        data = _parse_openai_sse(response, key)
                    else:
                        response.read()
                        data = response.json()
                    if not isinstance(data, dict):
                        raise ValueError("API response must be a JSON object")
                    choices = data.get("choices") or [{}]
                    record.update(ok=True, stage="done", usage=data.get("usage", {}), finish_reason=choices[0].get("finish_reason"))
            except APIError as error:
                last_error = error
            except Exception as error:
                stage, category, retryable = _classify_transport_error(error)
                chain = exception_chain(error, key)
                last_error = APIError(
                    f"{category} at {stage}: {' <- '.join(chain[:3])}",
                    category=category, retryable=retryable, stage=stage,
                    error_chain=chain, detail=" <- ".join(chain[:3]),
                )
            else:
                record["elapsed_s"] = round(time.monotonic() - started, 2)
                _append_event(event_log, record)
                if telemetry_sink is not None:
                    telemetry_sink.append(record)
                return data

            last_error.attempts = attempt
            last_error.elapsed_s = round(time.monotonic() - started, 2)
            last_error.payload_bytes_raw = len(raw)
            last_error.payload_bytes_wire = len(wire)
            record.update(
                ok=False, elapsed_s=last_error.elapsed_s, stage=last_error.stage,
                error_category=last_error.category, retryable=last_error.retryable,
                error_chain=last_error.error_chain, detail=last_error.detail,
            )
            _append_event(event_log, record)
            if telemetry_sink is not None:
                telemetry_sink.append(record)
            if not last_error.retryable or attempt == attempts:
                raise last_error
            time.sleep(min(60, 2 ** (attempt - 1)) + random.random() * 2)

    raise RuntimeError("API request ended without a response")


class Client:
    """Connect the authoring loop to an OpenAI-compatible vision/tool endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        *,
        max_tokens: int = 131072,
        max_model_len: int = 0,
        temperature: float | None = None,
        stream: bool = True,
        event_log: Path | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.max_model_len = max_model_len
        self.temperature = temperature
        self.stream = stream
        self.event_log = event_log
        self.events: list[dict[str, Any]] = []
        self.last_prompt_tokens = 0
        if not self.max_model_len:
            self._discover_context_length()

    def _discover_context_length(self) -> None:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            response = httpx.get(self.base_url + "/models", headers=headers, timeout=10.0)
            response.raise_for_status()
            for model in response.json().get("data") or []:
                if model.get("id") == self.model and model.get("max_model_len"):
                    self.max_model_len = int(model["max_model_len"])
                    break
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass

    def __call__(self, messages, tools):
        requested = self.max_tokens
        if self.max_model_len:
            budget = self.max_model_len - self.last_prompt_tokens - 4096
            requested = min(requested, max(1024, budget))
        payload = {
            "model": self.model,
            "messages": openai_messages(messages),
            "tools": tools,
            "max_tokens": requested,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        started = time.monotonic()

        def send():
            return request_json(
                self.base_url + "/chat/completions", payload, self.api_key,
                stream=self.stream, event_log=self.event_log,
            )

        try:
            response = send()
        except APIError as error:
            match = re.search(r"maximum context length is (\d+).*?(\d+) input tokens", str(error), re.S)
            if not match:
                raise
            remaining = int(match[1]) - int(match[2]) - 256
            if remaining < 1024:
                raise
            payload["max_tokens"] = min(requested, remaining)
            response = send()
        usage = response.get("usage") or {}
        if usage.get("prompt_tokens"):
            self.last_prompt_tokens = int(usage["prompt_tokens"])
        self.events.append({
            "elapsed_s": round(time.monotonic() - started, 2),
            "usage": usage,
            "requested_max_tokens": payload["max_tokens"],
            "temperature": self.temperature,
            "stream": self.stream,
        })
        try:
            choice = response["choices"][0]
            message = dict(choice["message"])
            message["_finish_reason"] = choice.get("finish_reason")
            return message
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise APIError("API response has no assistant message", category="response_parse_error", retryable=False) from error
