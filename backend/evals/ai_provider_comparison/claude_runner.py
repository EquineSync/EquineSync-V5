"""Claude Messages API calls through the official Anthropic Python SDK.

Same instruction text and JSON shape as the extractor, as one user message (the app sends
no system prompt either). The image or PDF block comes before the text, as Claude's docs
recommend. Two ways to get JSON back, chosen per arm:
- ``structured`` false: JSON by instruction only, exactly the mechanism the app uses today;
- ``structured`` true: structured outputs (``output_config.format``) with the flattened schema
  (schema.py: Claude allows at most 16 union-typed fields, and the app's shapes have up to 48).
Thinking is adaptive (the default on these models) at the effort the
arm names; thinking tokens are billed as output and counted in ``output_tokens``.

No server-side refusal fallback is set: the point is to measure each model, so a refusal is
recorded as a refusal instead of being answered by a different model.
"""
from __future__ import annotations

import time
from typing import Any, Dict

import anthropic

from common import Source, parse_json_text


def build_request(arm: Dict[str, Any], src: Source) -> Dict[str, Any]:
    text_block = {"type": "text", "text": src.instruction()}
    if src.text is not None:
        content = [text_block]
    elif src.mime.startswith("image/"):
        content = [{"type": "image", "source": {"type": "base64", "media_type": src.mime, "data": src.b64}}, text_block]
    else:
        content = [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": src.b64}},
                   text_block]
    output_config: Dict[str, Any] = {"effort": arm.get("effort", "low")}
    if arm.get("structured"):
        output_config["format"] = {"type": "json_schema", "schema": src.schema(flat=True)}
    return {
        "model": arm["model"],
        "max_tokens": arm.get("max_tokens", 8000),
        "messages": [{"role": "user", "content": content}],
        "output_config": output_config,
    }


def call(arm: Dict[str, Any], src: Source, api_key: str) -> Dict[str, Any]:
    # An organisation-level key needs the workspace named on every request; a workspace key does not.
    headers = {"anthropic-workspace-id": arm["workspace_id"]} if arm.get("workspace_id") else None
    client = anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=180.0, default_headers=headers)
    request = build_request(arm, src)
    retries = 0
    while True:
        started = time.perf_counter()
        try:
            message = client.messages.create(**request)
            latency = time.perf_counter() - started
            break
        except anthropic.APIConnectionError as exc:
            # Timed out or dropped: not retried, the request may already have been billed.
            return {"ok": False, "error": f"{type(exc).__name__}", "retries": retries}
        except (anthropic.RateLimitError, anthropic.InternalServerError) as exc:
            if retries < 2:
                retries += 1
                time.sleep(2 * retries)
                continue
            return {"ok": False, "error": f"{type(exc).__name__}", "retries": retries}
        except anthropic.APIStatusError as exc:
            return {"ok": False, "error": f"http {exc.status_code}: {str(exc.message)[:300]}", "retries": retries,
                    "request_id": getattr(exc, "request_id", None), "latency_s": time.perf_counter() - started}
    refused = message.stop_reason == "refusal"
    text = "".join(block.text for block in message.content if block.type == "text")
    usage = message.usage
    return {
        "ok": message.stop_reason == "end_turn",
        "error": None if message.stop_reason == "end_turn" else f"stop_reason {message.stop_reason}",
        "stop": message.stop_reason,
        "refused": refused,
        "refusal_category": getattr(message.stop_details, "category", None) if refused and message.stop_details else None,
        "latency_s": latency,
        "retries": retries,
        "request_id": message._request_id,
        "model_reported": message.model,
        "usage": {
            "input_tokens": usage.input_tokens,
            "cached_input_tokens": usage.cache_read_input_tokens or 0,
            "cache_write_tokens": usage.cache_creation_input_tokens or 0,
            "output_tokens": usage.output_tokens,
        },
        "raw_text": text,
        "parsed": parse_json_text(text) if text else None,
    }
