"""FF-07-R009: the horse's page links to its transfers. The filter only narrows what the person may already see."""
from __future__ import annotations

from test_c103_minor_owner_writes import _headers, _seed, _transfer


def _pending(client, uid, **params):
    return [row["horse_id"] for row in client.get("/api/horse-transfers/pending", headers=_headers(uid), params=params).json()["items"]]


def test_one_horses_transfers(client, isolated_app_database):
    _seed(isolated_app_database, client)
    for horse in ("h_adult", "h_both"):
        assert _transfer(client, "adult", horse).status_code in (200, 201)
    assert sorted(_pending(client, "adult")) == ["h_adult", "h_both"]
    assert _pending(client, "adult", horse_id="h_adult") == ["h_adult"]


def test_the_filter_never_shows_someone_elses(client, isolated_app_database):
    _seed(isolated_app_database, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    assert _pending(client, "stranger", horse_id="h_adult") == []
