"""What each AI model is sent (FF-38, the move off gpt-4.1-mini, which OpenAI shuts down on 14 Jan 2027).

Old and new models refuse each other's requests: gpt-6-luna answers 400 to ``temperature``, and gpt-4.1-mini has no
reasoning setting. So the request follows the model named in OPENAI_EXTRACTION_MODEL, and that one setting moves a
service forward or back. A model not listed here reads as not configured, so nothing is sent.

``provider`` picks the extractor class (services/ai_draft_extractor.EXTRACTORS). Another provider starts as a shape here
and a class there. The lanes and name withholding stay as they are; the route's OpenAI-only file handling and PDF
fallbacks would need lifting out of OpenAIDraftExtractor first.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from pydantic import FiniteFloat


@dataclass(frozen=True)
class ImageRule:
    """How services/ai_usage_estimator counts one image on this model."""
    multiplier_percent: int
    patch_limit: int
    version: str


@dataclass(frozen=True)
class ModelShape:
    provider: str
    max_output_tokens: int  # reasoning counts against it
    image_detail: str
    image_rule: ImageRule
    temperature: Optional[FiniteFloat] = None
    reasoning_effort: Optional[str] = None
    strict_schema: bool = False


GPT_41_MINI = ModelShape("openai", 1800, "low", ImageRule(162, 6144, "gpt-4.1-mini-patches-2026-10-16-v1"), temperature=0.1)
# Founder 6 Nov: 2,600 output tokens. The longest draft measured needed 2,469 (7 Nov, 102 calls). `low` detail shrinks an image to about a
# quarter of the tokens on this model, and a long draft without a schema came back as broken JSON. OpenAI's page states
# 1.2 and 2,500 patches for the Luna 5.6 family and gpt-6-astra, and nothing for gpt-6-luna; real input counts fit them.
GPT_6_LUNA = ModelShape("openai", 2600, "high", ImageRule(120, 2500, "gpt-6-luna-patches-2026-11-07-v1"),
                        reasoning_effort="low", strict_schema=True)

SHAPES = {"gpt-4.1-mini": GPT_41_MINI, "gpt-4.1-mini-2025-04-14": GPT_41_MINI, "gpt-6-luna": GPT_6_LUNA}


def shape_for(model: Optional[str]) -> Optional[ModelShape]:
    return SHAPES.get(model)
