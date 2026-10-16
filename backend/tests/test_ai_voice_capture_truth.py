"""Transcript text cannot attest to hardware capture or product capability."""
from copy import deepcopy
import json
import unittest

from services.ai_draft_extractor import normalize_draft_payload, output_schema_hint


class VoiceCaptureTruthTests(unittest.TestCase):
    def test_schema_does_not_invent_capture(self):
        schema = json.loads(output_schema_hint("voice_transcript"))
        self.assertIsNone(schema["voice_capture_context"]["hands_free"])
        self.assertIsNone(schema["voice_capture_context"]["screen_locked_or_multitasking"])
        self.assertIs(schema["voice_review_boundary"]["hands_free_capture_supported"], False)

    def test_model_capture_assertions_do_not_become_provenance(self):
        for claimed in (True, False):
            result = normalize_draft_payload({
                "voice_capture_context": {"hands_free": claimed, "screen_locked_or_multitasking": claimed, "source_quality": "uncertain transcript", "capture_device": "invented"},
                "voice_review_boundary": {"hands_free_capture_supported": True},
            }, source_type="voice_transcript")
            self.assertEqual(result["voice_capture_context"], {"hands_free": None, "screen_locked_or_multitasking": None, "source_quality": "uncertain transcript"})
            self.assertIs(result["voice_review_boundary"]["hands_free_capture_supported"], False)

    def test_absent_and_malformed_capture_context_stay_unknown(self):
        for context in (None, [], "hands free", 1):
            result = normalize_draft_payload({"voice_capture_context": context}, source_type="voice_transcript")
            self.assertEqual(result["voice_capture_context"], {"hands_free": None, "screen_locked_or_multitasking": None, "source_quality": None})

    def test_capture_correction_preserves_reviewed_lane_and_content_boundaries(self):
        candidate = {"title": "Synthetic handle", "details": "Loose handle", "priority": "standard", "review_status": "needs_review"}
        result = normalize_draft_payload({"draft_work_ticket_candidates": [deepcopy(candidate)], "voice_capture_context": {"hands_free": True}}, source_type="voice_transcript")
        self.assertEqual(result["source_category"], "voice_transcript")
        self.assertEqual(result["draft_work_ticket_candidates"], [candidate])
        self.assertIs(result["draft_only"], True)
        self.assertIs(result["review_required"], True)
        boundary = result["voice_review_boundary"]
        self.assertIs(boundary["official_work_ticket_save_allowed_after_review"], True)
        for key in ("official_training_note_save_allowed", "participant_notification_allowed", "official_calendar_change_allowed", "official_payment_status_change_allowed", "medical_or_safety_decision_allowed", "automated_send_allowed"):
            self.assertIs(boundary[key], False)
        self.assertIn("participant_notification", result["blocked_actions"])


if __name__ == "__main__":
    unittest.main()
