"""What every arm sends: the extractor's own instruction, task and JSON shape, unchanged.

The text is built by the same functions the app uses (services/ai_draft_extractor.py), so a
change to the app's instructions changes this comparison too. Only the transport differs
per provider (openai_runner.py, claude_runner.py).
"""
from __future__ import annotations

import base64
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.ai_draft_extractor import (  # noqa: E402  (needs the path above)
    draft_system_instruction,
    image_request_text,
    output_schema_hint,
)

from services.ai_output_schema import schema_for  # noqa: E402

DOCS = HERE / "documents"
EXTENSIONS = {"image/jpeg": ".jpg", "application/pdf": ".pdf"}


@dataclass
class Source:
    item: Dict[str, Any]
    prompt: str
    text: Optional[str]          # text sources
    data: Optional[bytes]        # image or PDF bytes
    mime: str

    @property
    def source_type(self) -> str:
        return self.item["source_type"]

    @property
    def b64(self) -> str:
        return base64.standard_b64encode(self.data or b"").decode("ascii")

    def instruction(self) -> str:
        """Exactly the text block the extractor sends for this kind of source."""
        st, prompt = self.source_type, self.prompt
        if self.text is not None:
            return (f"{draft_system_instruction()}\nTask: {prompt}\n"
                    f"Required JSON shape: {output_schema_hint(st)}\nSource text:\n{self.text}")
        if self.mime.startswith("image/"):
            return image_request_text(st, prompt)
        return f"{draft_system_instruction()}\nTask: {prompt}\nRequired JSON shape: {output_schema_hint(st)}"

    def schema(self, flat: bool = False) -> Dict[str, Any]:
        return schema_for(output_schema_hint(self.source_type), flat=flat)


FRONTEND_PROMPTS = BACKEND.parent / "frontend" / "src" / "pages" / "AiAutomation.jsx"
APP_DEFAULT_PROMPTS = ("health_observation", "invoice", "service_invoice", "photo_inventory", "voice_transcript", "barn_walk")


def load_items() -> Dict[str, Any]:
    spec = json.loads((HERE / "items.json").read_text())
    jsx = FRONTEND_PROMPTS.read_text()
    drifted = [key for key in APP_DEFAULT_PROMPTS if json.dumps(spec["prompts"][key]) not in jsx]
    if drifted:  # checked before any call is made; score.py checks the backend's cited-summary prompts
        raise SystemExit(f"items.json prompts {drifted} no longer match AiAutomation.jsx defaultPromptFor; update them")
    return spec


def load_source(item: Dict[str, Any], prompts: Dict[str, str]) -> Source:
    prompt = prompts[item.get("prompt_key", item["source_type"])]
    if "text" in item:
        return Source(item=item, prompt=prompt, text=item["text"], data=None, mime=item["mime"])
    path = DOCS / f"{item['id']}{EXTENSIONS[item['mime']]}"
    return Source(item=item, prompt=prompt, text=None, data=path.read_bytes(), mime=item["mime"])


def parse_json_text(text: str) -> Optional[Dict[str, Any]]:
    """The extractor's own tolerance: a whole JSON object, else the outermost {...} in the text."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None
