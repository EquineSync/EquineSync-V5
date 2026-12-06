"""Stripe's expanded-charge response and the Q38 operator answers, shared by both settle-route tests."""


OMITTED = object()


def charge(**fields):
    return {"id": "ch_test", "object": "charge", "amount_refunded": 0, "refunded": False, "disputed": False, **fields}


def intent_response(intent, params):
    response = dict(intent)
    latest = response.get("latest_charge")
    if isinstance(latest, dict) and "latest_charge" not in (params or {}).get("expand", []):
        response["latest_charge"] = latest.get("id")
    return response


def assert_charge_answer(response, differs):
    if differs is None:
        assert response.status_code == 502, (response.status_code, response.text)
        assert response.json()["detail"] == "Stripe could not be read; nothing was changed. Try again."
        return
    assert response.status_code == 409, (response.status_code, response.text)
    detail = response.json()["detail"]
    assert (detail["verdict"], detail["settled"], detail["differs"]) == ("held", False, differs)
    assert "Check this payment in Stripe" in detail["next_step"]
    if "charge_refunded" in differs:
        assert "was refunded" in detail["next_step"].lower()
    if "charge_disputed" in differs:
        assert "was disputed" in detail["next_step"].lower()
