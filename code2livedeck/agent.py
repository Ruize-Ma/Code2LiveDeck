"""Resumable authoring loop with native tool and image feedback."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from .client import APIError, redact


_API_CATEGORY_TO_STATUS = {
    "repetitive_tool_calls": "tool_loop_rejected",
    "invalid_parameter": "invalid_request",
    "invalid_request": "invalid_request",
    "client_error": "invalid_request",
    "context_limit": "context_limit",
    "content_policy": "content_filtered",
    "auth_error": "auth_failed",
}


def atomic(path: Path, data) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def run(case, system, schemas, runtime, complete, max_rounds=0, resume=False, max_identical_streak=0):
    trace = runtime.ws / "_trace"
    trace.mkdir(exist_ok=True)
    state = trace / "messages.json"
    messages = (
        json.loads(state.read_text(encoding="utf-8"))
        if resume and state.exists()
        else [{"role": "system", "content": system}, {"role": "user", "content": case["prompt"]}]
    )
    if messages[:2] != [{"role": "system", "content": system}, {"role": "user", "content": case["prompt"]}]:
        raise ValueError("Cannot resume with a different system or user prompt.")
    previous = trace / "agent_audit.json"
    prior_api_calls = []
    previous_report = None
    if resume and previous.exists():
        a = json.loads(previous.read_text(encoding="utf-8"))
        previous_report = a
        prior_api_calls = a.get("api_calls", [])
        runtime.images = a.get("generated_images", 0)
        runtime.audit = a.get("events", [])
    status = "running"
    last_error = None
    turn = sum(m["role"] == "assistant" for m in messages)

    def _trailing_identical_streak() -> int:
        assistants = [m for m in messages if m["role"] == "assistant"]
        if not assistants:
            return 0
        def _sig(m):
            tcs = m.get("tool_calls") or []
            if not tcs:
                return None
            return tuple((tc["function"]["name"], str(tc["function"]["arguments"])) for tc in tcs)
        last_sig = _sig(assistants[-1])
        if last_sig is None:
            return 0
        streak = 0
        for m in reversed(assistants):
            if _sig(m) == last_sig:
                streak += 1
            else:
                break
        return streak

    def save():
        report = dict(
            pair_id=case["pair_id"],
            status=status,
            rounds=turn,
            target_pages=case.get("target_pages"),
            generated_images=runtime.images,
            events=runtime.audit,
            dependency_attempts=sum(x["event"].startswith("dependency_") for x in runtime.audit),
            api_calls=prior_api_calls + getattr(complete, "events", []),
        )
        if last_error is not None:
            report["error"] = last_error
        atomic(state, messages)
        atomic(previous, report)
        return report

    def tools_pending():
        assistants = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
        if not assistants:
            return
        idx = assistants[-1]
        done = {m.get("tool_call_id") for m in messages[idx + 1 :] if m["role"] == "tool"}
        for call in messages[idx].get("tool_calls") or []:
            if call["id"] in done:
                continue
            fn = call["function"]
            try:
                args = json.loads(fn["arguments"]) if isinstance(fn["arguments"], str) else fn["arguments"]
            except (ValueError, TypeError):
                result = "tool error: invalid JSON arguments"
            else:
                result = runtime.dispatch(fn["name"], args)
            messages.append(dict(role="tool", tool_call_id=call["id"], content=result))
            save()

    if previous_report and previous_report.get("status") == "completed":
        return previous_report

    try:
        tools_pending()
        while not max_rounds or turn < max_rounds:
            response = complete(messages, schemas)
            turn += 1
            m = {
                k: v
                for k, v in response.items()
                if k in {"role", "content", "tool_calls", "reasoning_content", "_finish_reason"}
            }
            m["role"] = "assistant"
            messages.append(m)
            last_error = None
            save()
            if not m.get("tool_calls"):
                if m.get("_finish_reason") in {"length", "max_tokens"}:
                    status = "output_limit"
                elif not (m.get("content") or "").strip():
                    status = "empty_response"
                    last_error = dict(
                        category="empty_response",
                        retryable=False,
                        finish_reason=m.get("_finish_reason"),
                        message="Model terminated without tool_calls and with empty assistant content.",
                    )
                else:
                    status = "completed"
                break
            tools_pending()
            if max_identical_streak and _trailing_identical_streak() >= max_identical_streak:
                status = "tool_loop_rejected"
                last_error = dict(
                    category="repetitive_tool_calls",
                    retryable=False,
                    message=f"Local loop guard triggered after {max_identical_streak} consecutive identical tool calls.",
                )
                break
    except APIError as e:
        status = _API_CATEGORY_TO_STATUS.get(e.category, "api_failed")
        last_error = e.to_dict()
        save()
        raise
    except Exception as e:
        status = "runtime_error"
        last_error = dict(
            category="runtime_error",
            retryable=False,
            type=type(e).__name__,
            message=redact(str(e))[:800],
        )
        save()
        raise

    if status == "running":
        status = "round_limit"
    return save()
