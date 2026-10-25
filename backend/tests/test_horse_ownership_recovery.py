"""Pure private-input checks; no registration, key release or runtime authority."""
import copy
import unittest

from fastapi import HTTPException
from core import recovery_horse_ownership as recovery


def payload(action="accept"):
    return {"form": {"reason": "synthetic"}, "baseVersion": "b" * 64,
            "pendingCreate": {"request_id": "original-request-001", "action": action, "state": "unknown",
                              "original_scope": {"actor_id": "original-actor", "barn_id": "original-barn"}}}


def context(action="accept"):
    return {"adapter": recovery.ADAPTER, "subject_id": "horse",
            "record_id": "transfer" if action == "accept" else "new", "source_version": "opaque-original-version"}


class OwnershipRecoveryTests(unittest.TestCase):
    def invalid(self, value, ctx=None):
        with self.assertRaises(HTTPException) as caught:
            recovery.validate_payload(recovery.ADAPTER, value, ctx)
        self.assertEqual(caught.exception.status_code, 422)

    def test_central_original_scope_opt_in_names_only_the_hlc_adapter(self):
        self.assertEqual(recovery.ORIGINAL_SCOPE_ADAPTERS, frozenset({"horse_ownership_completion"}))
        self.assertIs(type(recovery.ORIGINAL_SCOPE_ADAPTERS), frozenset)
        value = payload(); before = copy.deepcopy(value)
        recovery.validate_payload(recovery.ADAPTER, value, context())
        self.assertEqual(value, before)

    def test_unknown_operation_and_original_version_are_preserved(self):
        value = payload(); before = copy.deepcopy(value)
        recovery.validate_payload(recovery.ADAPTER, value, context())
        self.assertEqual(value, before)

    def test_original_scope_survives_copy_without_rebinding(self):
        original = payload(); before = copy.deepcopy(original)
        restored = copy.deepcopy(original)
        recovery.validate_payload(recovery.ADAPTER, restored, context())
        self.assertEqual(restored, before)
        self.assertEqual(restored["pendingCreate"]["original_scope"],
                         {"actor_id": "original-actor", "barn_id": "original-barn"})

    def test_missing_legacy_scope_is_held_without_mutating_saved_record(self):
        value = payload(); del value["pendingCreate"]["original_scope"]
        before = copy.deepcopy(value)
        self.invalid(value)
        self.assertEqual(value, before)

    def test_scope_fields_are_closed_bounded_selectors_not_authority(self):
        for scope in [None, {}, {"actor_id": "A"}, {"actor_id": "A", "barn_id": "B", "authorized": True},
                      {"actor_id": " ", "barn_id": "B"}, {"actor_id": "A", "barn_id": "x" * 257},
                      {"actor_id": ["A"], "barn_id": "B"}]:
            value = payload(); value["pendingCreate"]["original_scope"] = scope
            with self.subTest(scope=scope): self.invalid(value)

    def test_management_draft_does_not_infer_effective_time_or_completion(self):
        value = payload("complete")
        value["form"].update(toOwnerId="owner", effectiveDate="2030-01-01")
        before = copy.deepcopy(value)
        recovery.validate_payload(recovery.ADAPTER, value, context("complete"))
        self.assertEqual(before, value)

    def test_restored_authority_confirmation_or_care_snapshot_fields_rejected(self):
        for name in ["authorized", "ready", "confirmed", "care_summary", "proof", "operation_barn_id"]:
            value = payload(); value[name] = True
            with self.subTest(name=name): self.invalid(value)

    def test_pending_state_must_not_claim_completed_or_resettable(self):
        for state in ["completed", "rejected", "pending", None, True]:
            value = payload(); value["pendingCreate"]["state"] = state
            with self.subTest(state=state): self.invalid(value)

    def test_original_identity_fields_cannot_be_missing_or_extended(self):
        for field in ["request_id", "action", "state", "original_scope"]:
            value = payload(); del value["pendingCreate"][field]
            self.invalid(value)
        value = payload(); value["pendingCreate"]["new_request_id"] = "replacement"
        self.invalid(value)

    def test_pending_request_id_is_finite_and_exact(self):
        for identifier in ["tiny", "bad/slash", "x" * 129, None, [], 123456]:
            value = payload(); value["pendingCreate"]["request_id"] = identifier
            self.invalid(value)

    def test_wrong_or_malformed_action_is_rejected(self):
        for action in ["cancel", "create", [], None, True]:
            value = payload(); value["pendingCreate"]["action"] = action
            self.invalid(value)

    def test_base_version_is_retained_digest_not_new_or_caller_ready_flag(self):
        for version in ["new", "", None, True, "b" * 63, "B" * 64]:
            value = payload(); value["baseVersion"] = version
            self.invalid(value)

    def test_accept_cannot_restore_management_target_input(self):
        value = payload(); value["form"]["toOwnerId"] = "different-owner"
        self.invalid(value)

    def test_raw_reason_is_bounded_and_not_interpreted(self):
        value = payload(); value["form"]["reason"] = "<script>" + "x" * 100
        before = copy.deepcopy(value)
        recovery.validate_payload(recovery.ADAPTER, value)
        self.assertEqual(value, before)
        value["form"]["reason"] = "x" * 2001
        self.invalid(value)

    def test_malformed_context_does_not_select_another_adapter_or_subject(self):
        for key, val in [("adapter", "transfer"), ("subject_id", ""), ("record_id", None),
                         ("source_version", "x" * 129)]:
            ctx = context(); ctx[key] = val
            self.invalid(payload(), ctx)
        self.invalid(payload("complete"), context())

    def test_nested_or_non_json_values_are_rejected(self):
        value = payload(); value["form"]["reason"] = {"$where": "ignored"}
        self.invalid(value)
        value = payload(); value["form"]["reason"] = float("nan")
        self.invalid(value)

    def test_valid_draft_without_pending_does_not_create_attempt(self):
        value = {"form": {}, "baseVersion": "b" * 64}
        before = copy.deepcopy(value)
        recovery.validate_payload(recovery.ADAPTER, value)
        self.assertEqual(value, before)


class OwnershipRecoveryAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_authority_is_unbound_even_for_owner_or_completed_cache(self):
        class NoDatabaseAccess:
            def __getattr__(self, name):
                raise AssertionError("Unbound recovery must not touch storage")
        for actor in [{"id": "owner", "role": "horse_owner"},
                      {"id": "admin", "role": "admin", "authorized": True}]:
            with self.assertRaises(HTTPException) as caught:
                await recovery.authorize(NoDatabaseAccess(), actor,
                                         {**context(), "cached": {"state": "completed"}})
            self.assertEqual(caught.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
