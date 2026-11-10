"""The training fixture helpers give each raw row its own create_request_id (lead, 2 Nov 2026)."""
from training_fixtures import insert_enrollment, insert_program, with_request_id


def test_raw_rows_in_one_barn_never_collide_on_the_create_once_index(mongo_db):
    for name in ("training_enrollments", "training_programs"):
        mongo_db[name].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True)
    first = insert_enrollment(mongo_db, {"id": "e1", "barn_id": "b"})
    second = insert_enrollment(mongo_db, {"id": "e2", "barn_id": "b"})
    insert_program(mongo_db, {"id": "p1", "barn_id": "b"})
    insert_program(mongo_db, {"id": "p2", "barn_id": "b"})
    assert first["create_request_id"] != second["create_request_id"]
    assert mongo_db.training_enrollments.count_documents({}) == 2 and mongo_db.training_programs.count_documents({}) == 2


def test_a_row_that_already_names_its_request_id_keeps_it():
    assert with_request_id({"id": "e3", "create_request_id": "mine"})["create_request_id"] == "mine"
    assert with_request_id({"id": "e4"})["create_request_id"] == "fixture-e4"
