"""FF-15-R005 and R006 screens, behind TRAINING_FEATURES=lesson_review_screens (lead, 16 Nov 2026).

The APIs these screens use are live under ``lessons``: recording the actual horse and attendance after a
lesson (POST /lessons/{id}/actuals, #610) and a horse's lesson impact for a day or period (GET
/horses/{id}/lesson-impact, #600). A screen that newly exposes a live API to people is new behaviour, so the
screens ask GET /lesson-review-screens first and show nothing unless it is offered. The switch never changes
the APIs themselves. Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from test_lesson_booking_requests import BARN, db, h  # noqa: F401 (shared fixtures)

URL = "/api/lesson-review-screens"


@pytest.mark.parametrize("value", [None, "lessons", "lesson_review_screens", "packages,lesson_review_screens"])
def test_the_screens_are_offered_only_with_both_tokens(client, db, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    else:
        monkeypatch.setenv("TRAINING_FEATURES", value)
    for user in ("trainer_br", "manager_br"):
        assert client.get(URL, headers=h(user)).status_code == 404, user


def test_with_both_tokens_barn_staff_are_offered_the_screens_and_no_one_else(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_review_screens")
    for user in ("trainer_br", "manager_br"):
        offered = client.get(URL, headers=h(user))
        assert offered.status_code == 200 and offered.json() == {"enabled": True}, (user, offered.text)
    assert client.get(URL, headers=h("rider_br")).status_code == 403  # a family never sees the staff screens
    assert client.get(URL).status_code in (401, 403)


def test_both_apis_the_screens_use_answer_under_lessons_alone_and_the_switch_changes_neither(client, db, monkeypatch):
    db.horses.insert_one({"id": "h_review", "barn_id": BARN, "name": "Comet"})
    answers = []
    for value in ("lessons", "lessons,lesson_review_screens"):
        monkeypatch.setenv("TRAINING_FEATURES", value)
        impact = client.get("/api/horses/h_review/lesson-impact", headers=h("manager_br"), params={"start": "2026-11-16"})
        assert impact.status_code == 200, (value, impact.text)
        # The actuals route is live: an unknown lesson is "Lesson not found", not the switch's "Not found".
        actuals = client.post("/api/lessons/no_such_lesson/actuals", headers=h("manager_br"),
                              json={"request_id": "req_review_1", "attendance": "attended"})
        answers.append((impact.json(), actuals.status_code, actuals.json().get("detail")))
    assert answers[0] == answers[1]  # the same answers with the screens' switch on as without it
    assert answers[0][0]["horse"] == {"id": "h_review", "name": "Comet"} and answers[0][1:] == (404, "Lesson not found")
