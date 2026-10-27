"""iOS on-device dictation offer (FF-48-R002; founder decision A21, 27 Oct 2026).

Answers 404 unless ``AI_FEATURES`` names ``voice_capture``. The iOS app's
dictation plugin (frontend/ios/App/App/Voice/DictationPlugin.swift) turns
speech into text on the phone with Apple's SpeechAnalyzer; no audio reaches
this server or any provider. The words go into the typed voice-transcript
draft like any pasted note, and the person reviews them before creating a
draft. Web and Android keep their keyboards' own dictation.
"""
from fastapi import APIRouter, Depends, HTTPException

from routes.ai_assistant import AI_DRAFT_ALLOWED_ROLES

MAX_SECONDS = 300  # matches DictationCapture.maxSeconds


def build_router(*, get_current_user):
    router = APIRouter(prefix="/ai/voice-capture", tags=["ai-voice-capture"])

    @router.get("")
    async def offer(user=Depends(get_current_user)):
        from core import ai_features
        if not ai_features.enabled(ai_features.VOICE_CAPTURE):
            raise HTTPException(404, "Not found")
        if (user or {}).get("role") not in AI_DRAFT_ALLOWED_ROLES:
            raise HTTPException(403, "Not available for this account")
        return {"enabled": True, "on_device_only": True, "platforms": ["ios"], "destination": "voice_transcript",
                "capture_origin": "ios_on_device_dictation", "max_seconds": MAX_SECONDS}

    return router
