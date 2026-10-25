"""Synthetic pure-mapper checks; not auth, DB, HTTP or authored acceptance.

Run directly with the permitted Python interpreter (unittest), avoiding pytest's
application conftest. The product helper exposes the reviewed mapper exports.
"""

import copy
import unittest
from dataclasses import FrozenInstanceError
from bson import ObjectId

from core.horse_ownership_transfers import resolve_owner_witness


def principal(user_id="A", physical_id=None):
    return {"id": user_id, "_id": physical_id or "user-row-" + user_id}


def owner(owner_id="record", **links):
    return {"id": owner_id, "_id": "owner-row-" + owner_id, "barn_id": "source", **links}


class HorseOwnershipMappingTests(unittest.TestCase):
    def resolve(self, fields=None, owners=(), principals=None, barn="source"):
        return resolve_owner_witness(
            {"id": "horse", "barn_id": "source", **(fields or {})}, barn,
            list(owners), [principal()] if principals is None else principals,
        )

    def assertHeld(self, witness, reason=None):
        self.assertEqual(witness.state, "held")
        self.assertIsNone(witness.principal_id)
        if reason is not None:
            self.assertEqual(witness.reason, reason)

    def test_direct_singleton_is_only_candidate_not_permission(self):
        witness = self.resolve({"owner_id": "A"})
        self.assertEqual((witness.state, witness.reason, witness.principal_id),
                         ("candidate", "direct_singleton", "A"))
        self.assertFalse(hasattr(witness, "authorized"))

    def test_all_five_fields_agree_and_repeated_same_id_is_not_coownership(self):
        witness = self.resolve({"owner_id": "A", "primary_owner_id": "A", "owner_user_id": "A",
                                "secondary_owner_ids": ["A", "A"], "owner_user_ids": ["A"]})
        self.assertEqual(witness.principal_id, "A")
        self.assertEqual(len(witness.candidate_refs), 6)

    def test_each_direct_alias_can_supply_singleton(self):
        for field in ("owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids"):
            with self.subTest(field=field):
                value = ["A"] if field.endswith("ids") else "A"
                self.assertEqual(self.resolve({field: value}).principal_id, "A")

    def test_legitimate_coowner_and_stale_extra_alias_both_hold_without_mutation(self):
        for fields in ({"owner_id": "A", "secondary_owner_ids": ["B"]},
                       {"owner_id": "A", "owner_user_id": "B"},
                       {"owner_user_ids": ["A", "B"]}):
            before = copy.deepcopy(fields)
            witness = self.resolve(fields, principals=[principal(), principal("B")])
            self.assertHeld(witness, "multiple_source_principals")
            self.assertEqual(fields, before)
            self.assertIn("B", repr(witness.raw_fields))

    def test_missing_and_supplied_empty_values_remain_distinct(self):
        witnesses = [self.resolve({"owner_id": "A", **extra}) for extra in
                     ({}, {"primary_owner_id": None}, {"primary_owner_id": ""}, {"secondary_owner_ids": []})]
        self.assertEqual([w.state for w in witnesses], ["candidate", "held", "held", "candidate"])
        for witness in witnesses[1:3]:
            self.assertHeld(witness, "horse_invalid_scalar")
        self.assertEqual(len({w.raw_fields for w in witnesses}), 4)
        self.assertHeld(self.resolve(), "no_owner_reference")

    def test_invalid_scalar_list_and_list_members_are_not_coerced(self):
        for fields, reason in (({"owner_id": 1}, "horse_invalid_scalar"),
                               ({"owner_id": True}, "horse_invalid_scalar"),
                               ({"owner_id": " "}, "horse_invalid_scalar"),
                               ({"secondary_owner_ids": "A"}, "horse_invalid_list"),
                               ({"secondary_owner_ids": None}, "horse_invalid_list"),
                               ({"secondary_owner_ids": ("A",)}, "horse_invalid_list"),
                               ({"secondary_owner_ids": [None]}, "horse_invalid_list_member")):
            with self.subTest(fields=fields):
                self.assertHeld(self.resolve(fields), reason)

    def test_ids_are_exact_tokens_not_case_folded_substrings_or_trimmed(self):
        for token in ("a", " A", "AB"):
            self.assertHeld(self.resolve({"owner_id": token}), "unresolved_owner_reference")

    def test_id_lengths_are_bounded_and_boundary_is_exact(self):
        token = "A" * 256
        self.assertEqual(self.resolve({"owner_id": token}, principals=[principal(token, "physical")]).principal_id, token)
        self.assertHeld(self.resolve({"owner_id": token + "A"}), "horse_invalid_scalar")
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=[principal("A", "P" * 257)]), "invalid_identity_row")

    def test_unrelated_identity_metadata_is_not_authority_or_evidence(self):
        witness = self.resolve({"owner_id": "A"}, principals=[{**principal(), "authorized": False,
                               "account_status": "disabled", "email": "private@example.test"}])
        self.assertEqual(witness.state, "candidate")
        self.assertNotIn("account_status", repr(witness.identity_rows))
        self.assertNotIn("private@example.test", repr(witness.identity_rows))
        self.assertFalse(hasattr(witness, "authorized"))

    def test_all_link_aliases_remain_unbound_even_if_consistent(self):
        for field in ("user_id", "owner_user_id", "account_user_id", "linked_user_id", "user_ids"):
            with self.subTest(field=field):
                value = ["A"] if field == "user_ids" else "A"
                row = owner(**{field: value}, producer_proven=True, fence_proven=True, trusted=True)
                witness = self.resolve({"owner_id": "record"}, owners=[row])
                self.assertHeld(witness, "linked_owner_unbound")
                self.assertEqual(witness.candidate_refs[0][3], ("A",))

    def test_unlinked_contact_does_not_infer_name_email_or_horses(self):
        row = owner(full_name="Same Name", email="same@example.test", horses=["horse"])
        person = {**principal(), "full_name": "Same Name", "email": "same@example.test"}
        self.assertHeld(self.resolve({"owner_id": "record"}, [row], [person]), "unlinked_owner_record")

    def test_multiple_account_record_and_conflicting_links_hold(self):
        for row in (owner(user_id="A", linked_user_id="B"), owner(user_ids=["A", "B"]),
                    owner(user_id="A", user_ids=["B"])):
            self.assertHeld(self.resolve({"owner_id": "record"}, [row], [principal(), principal("B")]),
                            "owner_link_conflict")

    def test_invalid_or_missing_link_target_holds(self):
        for row, reason in ((owner(user_id=3), "owner_invalid_scalar"),
                            (owner(user_ids="A"), "owner_invalid_list"),
                            (owner(user_ids=[False]), "owner_invalid_list_member"),
                            (owner(user_id="absent"), "unresolved_link_principal")):
            self.assertHeld(self.resolve({"owner_id": "record"}, [row]), reason)

    def test_namespace_collision_cannot_use_users_first_order(self):
        for rows in ([owner("A", user_id="B")], [owner("A")]):
            self.assertHeld(self.resolve({"owner_id": "A"}, rows, [principal(), principal("B")]),
                            "owner_namespace_conflict")
        self.assertHeld(self.resolve({"owner_id": "A"}, [owner("A", user_id="A")]),
                        "linked_owner_unbound")

    def test_typed_user_reference_never_resolves_an_owner_record(self):
        self.assertHeld(self.resolve({"owner_user_id": "record"}, [owner(user_id="A")]),
                        "unresolved_owner_reference")
        self.assertEqual(self.resolve({"owner_user_id": "A"}, [owner("A", user_id="B")]).principal_id, "A")

    def test_wrong_source_barn_does_not_supply_owner_mapping(self):
        row = {**owner(user_id="A"), "barn_id": "foreign"}
        self.assertHeld(self.resolve({"owner_id": "record"}, [row]), "unresolved_owner_reference")
        self.assertHeld(self.resolve({"owner_id": "A"}, barn="foreign"), "invalid_source_barn")

    def test_duplicate_user_logical_and_physical_rows_hold(self):
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=[principal(), principal("A", "other")]),
                        "duplicate_identity_logical_id")
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=[principal(), principal("B", "user-row-A")]),
                        "duplicate_identity_physical_id")

    def test_duplicate_owner_logical_and_physical_rows_hold(self):
        fields = {"owner_id": "record", "primary_owner_id": "other"}
        rows = [owner(user_id="A"), {**owner(user_id="A"), "_id": "other-physical"}]
        self.assertHeld(self.resolve(fields, rows), "duplicate_owner_logical_id")
        rows = [owner(user_id="A"), {**owner("other", user_id="A"), "_id": "owner-row-record"}]
        self.assertHeld(self.resolve(fields, rows), "duplicate_owner_physical_id")

    def test_actual_objectid_and_same_text_string_are_distinct_physical_evidence(self):
        key = ObjectId("0123456789abcdef01234567")
        identities = [{"id": "A", "_id": key}, {"id": "B", "_id": str(key)}]
        witness = self.resolve({"owner_id": "A"}, principals=identities)
        self.assertEqual(witness.principal_id, "A")
        self.assertEqual(witness.identity_rows[0][0], ("_id", "present", ("ObjectId", key)))
        self.assertIsNot(witness.identity_rows[0][0][2][1], key)
        self.assertEqual(witness.identity_rows[1][0], ("_id", "present", ("str", str(key))))

    def test_duplicate_objectid_rows_hold_without_namespace_coercion(self):
        key = ObjectId("0123456789abcdef01234567")
        rows = [{"id": "A", "_id": key}, {"id": "B", "_id": ObjectId(str(key))}]
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=rows), "duplicate_identity_physical_id")

    def test_record_backed_objectid_evidence_remains_link_authority_unbound(self):
        key = ObjectId("0123456789abcdef01234567")
        row = {**owner(user_id="A"), "_id": key}
        witness = self.resolve({"owner_id": "record"}, owners=[row])
        self.assertHeld(witness, "linked_owner_unbound")
        self.assertEqual(witness.owner_rows[0][0], ("_id", "present", ("ObjectId", key)))

    def test_unsupported_physical_keys_and_missing_evidence_hold(self):
        for physical in (None, 3, object()):
            self.assertHeld(self.resolve({"owner_id": "A"}, principals=[{"id": "A", "_id": physical}]),
                            "invalid_identity_row")
            self.assertHeld(self.resolve({"owner_id": "record"}, [{**owner(user_id="A"), "_id": physical}]),
                            "invalid_owner_physical_id")
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=[]), "unresolved_owner_reference")

    def test_permutation_does_not_choose_a_convenient_record(self):
        rows = [owner(user_id="A"), {**owner(user_id="B"), "_id": "another"}]
        for ordered in (rows, list(reversed(rows))):
            self.assertHeld(self.resolve({"owner_id": "record"}, ordered, [principal(), principal("B")]),
                            "duplicate_owner_logical_id")

    def test_immutable_preimages_do_not_alias_mutable_inputs(self):
        horse = {"barn_id": "source", "owner_id": "record", "secondary_owner_ids": ["A"]}
        rows = [owner(user_ids=["A"])]
        people = [principal()]
        before = copy.deepcopy((horse, rows, people))
        witness = resolve_owner_witness(horse, "source", rows, people)
        self.assertEqual((horse, rows, people), before)
        original_evidence = repr(witness)
        horse["secondary_owner_ids"].append("B")
        rows[0]["user_ids"].append("B")
        people[0]["id"] = "B"
        self.assertEqual(repr(witness), original_evidence)
        with self.assertRaises(FrozenInstanceError):
            witness.state = "candidate"

    def test_nonfinite_iterables_and_evidence_overflow_are_held(self):
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=iter([principal()])), "invalid_identity_rows")
        self.assertHeld(self.resolve({"owner_id": "A"}, principals=[principal()] * 513), "invalid_identity_rows")
        self.assertHeld(self.resolve({"secondary_owner_ids": ["A"] * 513}), "horse_invalid_list")

    def test_guardian_rider_payer_and_other_visibility_fields_never_supply_owner(self):
        self.assertHeld(self.resolve({"guardian_user_id": "A", "rider_user_id": "A", "payer_user_id": "A",
                                      "lessee_user_ids": ["A"], "trainer_user_id": "A"}), "no_owner_reference")


if __name__ == "__main__":
    unittest.main()
