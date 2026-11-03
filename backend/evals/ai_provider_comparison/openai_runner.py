"""OpenAI Responses API calls, shaped like services/ai_draft_extractor.py.

Raw HTTP with httpx, as the app does. Two differences from the app, both noted in the report:
- PDFs go inline as ``input_file`` with ``file_data`` instead of a Files API upload followed by a
  delete: the model sees the same file, and the eval leaves nothing stored at OpenAI.
- The structured arms add ``text.format`` with the derived strict schema; the "today" arm
  does not, exactly like the app.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict

import httpx

from common import Source, parse_json_text

RESPONSES_URL = "https://api.openai.com/v1/responses"
# Rate limits and server errors only; a 408/504 timeout may already have been billed, so it is not retried.
RETRYABLE = {409, 429, 500, 502, 503}


def build_payload(arm: Dict[str, Any], src: Source) -> Dict[str, Any]:
    text_block = {"type": "input_text", "text": src.instruction()}
    if src.text is not None:
        content = [text_block]
    elif src.mime.startswith("image/"):
        content = [text_block, {"type": "input_image", "image_url": f"data:{src.mime};base64,{src.b64}",
                                "detail": arm.get("image_detail", "low")}]
    else:
        content = [{"type": "input_file", "filename": f"{src.item['id']}.pdf",
                    "file_data": f"data:application/pdf;base64,{src.b64}"}, text_block]
    payload: Dict[str, Any] = {"model": arm["model"], "store": False,
                               "input": [{"role": "user", "content": content}],
                               "max_output_tokens": arm.get("max_output_tokens", 1800)}
    if arm.get("reasoning_effort"):
        payload["reasoning"] = {"effort": arm["reasoning_effort"]}
    else:
        payload["temperature"] = 0.1
    if arm.get("structured"):
        payload["text"] = {"format": {"type": "json_schema", "name": f"{src.source_type}_draft",
                                      "schema": src.schema(), "strict": True}}
    return payload


def output_text(body: Dict[str, Any]) -> tuple[str, bool]:
    """(text, refused) from a Responses body, as the extractor reads it."""
    refused = False
    parts = []
    for item in body.get("output") or []:
        for c in item.get("content") or []:
            if c.get("type") == "refusal":
                refused = True
            if c.get("type") == "output_text" and isinstance(c.get("text"), str):
                parts.append(c["text"])
    return body.get("output_text") or "".join(parts), refused


def call(arm: Dict[str, Any], src: Source, api_key: str) -> Dict[str, Any]:
    payload = build_payload(arm, src)
    retries = 0
    # The app's 90 s timeout. A timed-out or dropped request is not retried: the provider may already
    # have billed it, and the app treats that outcome as unknown rather than retrying.
    with httpx.Client(timeout=90) as client:
        while True:
            started = time.perf_counter()
            try:
                resp = client.post(RESPONSES_URL, headers={"Authorization": f"Bearer {api_key}"}, json=payload)
            except httpx.TransportError as exc:
                return {"ok": False, "error": f"transport: {type(exc).__name__}", "retries": retries}
            latency = time.perf_counter() - started
            if resp.status_code in RETRYABLE and retries < 2:
                retries += 1
                time.sleep(float(resp.headers.get("retry-after", 2 * retries)))
                continue
            break
    request_id = resp.headers.get("x-request-id")
    if resp.status_code != 200:
        message = ""
        try:
            message = (resp.json().get("error") or {}).get("message", "")[:300]
        except ValueError:
            pass
        message = re.sub(r"sk-[A-Za-z0-9_*\-]+", "sk-…", message)  # a 401 echoes the key's masked tail
        return {"ok": False, "error": f"http {resp.status_code}: {message}", "retries": retries, "request_id": request_id,
                "latency_s": latency}
    try:
        body = resp.json()
    except ValueError:
        return {"ok": False, "error": "unreadable 200 body", "retries": retries, "request_id": request_id, "latency_s": latency}
    text, refused = output_text(body)
    usage = body.get("usage") or {}
    status = body.get("status")
    incomplete = (body.get("incomplete_details") or {}).get("reason")
    return {
        "ok": status == "completed" and not refused,
        "error": None if status == "completed" and not refused else (f"refused" if refused else f"status {status} {incomplete or ''}".strip()),
        "stop": incomplete or status,
        "refused": refused,
        "latency_s": latency,
        "retries": retries,
        "request_id": request_id,
        "model_reported": body.get("model"),
        "usage": {
            "input_tokens": usage.get("input_tokens", 0),
            "cached_input_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
        },
        "raw_text": text,
        "parsed": parse_json_text(text) if text else None,
    }
