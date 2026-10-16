"""Prospective image admission estimates; never a provider billing assertion.

Rule reviewed 2026-10-16: https://developers.openai.com/api/docs/guides/images-vision
Only the extractor's supported model/detail pair opts in. Other models and PDFs
retain their existing route estimate. This module does not transform image bytes
or load tokenizer assets (which can cause an unexpected network fetch).
"""
from __future__ import annotations

from io import BytesIO
import warnings

from PIL import Image, UnidentifiedImageError

IMAGE_DETAIL = "low"
IMAGE_MODELS = frozenset({"gpt-4.1-mini", "gpt-4.1-mini-2025-04-14"})
IMAGE_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
ESTIMATOR_VERSION = "gpt-4.1-mini-patches-2026-10-16-v1"


def supports_image_estimate(*, model: str | None, mime_type: str, detail: str = IMAGE_DETAIL) -> bool:
    return model in IMAGE_MODELS and mime_type in IMAGE_FORMATS and detail == IMAGE_DETAIL


def image_input_tokens(width: int, height: int) -> int:
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise ValueError("Invalid image dimensions")
    # This model/detail fits within 2048 px. Round each scaled side upward for
    # conservative patch coverage. Its 6144-patch ceiling cannot be reached by
    # a 2048-square image (at most 4096 patches). No pixels are actually resized.
    longest = max(width, height)
    if longest > 2048:
        width = max(1, (width * 2048 + longest - 1) // longest)
        height = max(1, (height * 2048 + longest - 1) // longest)
    patches = ((width + 31) // 32) * ((height + 31) // 32)
    return (patches * 162 + 99) // 100


def estimate_image_usage(*, file_bytes: bytes, mime_type: str, model: str,
                         request_text: str, output_token_budget: int) -> dict:
    if not supports_image_estimate(model=model, mime_type=mime_type):
        raise ValueError("Image estimate model is unsupported")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(file_bytes)) as image:
                width, height = image.size
                if image.format != IMAGE_FORMATS[mime_type]:
                    raise ValueError("Image format does not match its upload type")
                image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError("Image source could not be verified") from exc
    image_tokens = image_input_tokens(width, height)
    # A local, conservative upper bound for the exact UTF-8 request text. Do not
    # count the base64 transport representation as model input text. API envelope
    # overhead and provider rounding are not calibrated billing measurements.
    text_tokens = max(1, len(request_text.encode("utf-8")))
    return {
        "source_bytes": len(file_bytes),
        "estimated_input_tokens": image_tokens + text_tokens,
        "estimated_output_tokens": output_token_budget,
        "estimated_total_tokens": image_tokens + text_tokens + output_token_budget,
        "estimator_version": ESTIMATOR_VERSION,
        "model": model,
        "detail": IMAGE_DETAIL,
        "image_width": width,
        "image_height": height,
        "estimated_image_input_tokens": image_tokens,
        "estimated_text_input_tokens": text_tokens,
        "text_estimator": "utf8-byte-upper-bound-v1",
    }
