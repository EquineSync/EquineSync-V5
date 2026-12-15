import os
import unittest
from uuid import uuid4
from urllib.parse import urlparse
from unittest.mock import AsyncMock
from fastapi import HTTPException
from core import facility_placements as fp


class PlacementSaveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = {"id": "manager", "barn_id": "b", "role": "barn_manager"}
        self.body = {
            "request_id": "save-001",
            "revision": 0,
            "horse_id": "h",
            "location_id": "loc",
            "start": "2027-02-01T08:00:00Z",
            "end": "2027-02-01T09:00:00Z",
        }

    def test_normalized_interval_and_expected_revision(self):
        value = fp.command(self.body)
        self.assertEqual(value["start"], "2027-02-01T08:00:00+00:00")
        for field, bad in (
            ("start", "2027-02-01"),
            ("end", self.body["start"]),
            ("revision", False),
        ):
            with self.subTest(field=field), self.assertRaises(HTTPException):
                fp.command({**self.body, field: bad})

    async def test_decision_checks_horse_specific_time_grant(self):
        from unittest.mock import patch

        with patch.object(fp.ta, "lock_authority", new=AsyncMock(return_value=True)):
            self.assertEqual(
                await fp.save_state(None, self.user, "h", None), "approved"
            )
        with patch.object(fp.ta, "lock_authority", new=AsyncMock(return_value=False)):
            self.assertEqual(await fp.save_state(None, self.user, "h", None), "pending")

    async def test_unrelated_actor_refused(self):
        with self.assertRaises(HTTPException) as caught:
            await fp.save_state(None, {**self.user, "role": "groom"}, "h", None)
        self.assertEqual(caught.exception.status_code, 403)


# Run only against an explicitly supplied disposable local replica.
@unittest.skipUnless(
    os.environ.get("PLACEMENT_TEST_PORT") or os.environ.get("GITHUB_ACTIONS") == "true",
    "requires an isolated loopback replica",
)
class PlacementRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_normal_routes_replay_revision_scope_and_completeness(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from motor.motor_asyncio import AsyncIOMotorClient
        from routes import backlog, facility_locations
        from unittest.mock import patch

        if os.environ.get("PLACEMENT_TEST_PORT"):
            port = int(os.environ["PLACEMENT_TEST_PORT"])
        else:
            uri = urlparse(os.environ["MONGO_URL"])
            self.assertIn(uri.hostname, {"localhost", "127.0.0.1"})
            port = uri.port or 27017
        client = AsyncIOMotorClient(
            f"mongodb://127.0.0.1:{port}/?replicaSet=equinesyncCI"
        )
        db = client["b19_test_" + uuid4().hex]
        self.addCleanup(client.close)
        self.addAsyncCleanup(client.drop_database, db.name)
        user = {"id": "manager", "barn_id": "b", "role": "barn_manager"}

        async def reader():
            return dict(user)

        app = FastAPI()
        app.include_router(
            facility_locations.build_router(db=db, get_current_user=reader)
        )
        app.include_router(
            backlog.build_router(
                db=db, get_current_user=reader, new_id=lambda: uuid4().hex
            )
        )
        await db.horses.insert_many(
            [
                {"id": h, "barn_id": "b", "name": "Star", "owner_user_id": "owner"}
                for h in ("h", "other")
            ]
        )
        await db.facility_locations.insert_one(
            {"id": "loc", "barn_id": "b", "status": "active", "name": "Hill"}
        )
        body = {
            "request_id": "original",
            "revision": 0,
            "horse_id": "h",
            "location_id": "loc",
            "start": "2001-01-01T00:00:00Z",
            "end": "2099-01-01T00:00:00Z",
        }
        root = "/facility-locations/placements"
        with patch.dict(os.environ, {"FACILITY_FEATURES": "locations"}):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as http:
                first = await http.post(root, json=body)
                self.assertEqual(first.status_code, 200, first.text)
                row = first.json()
                self.assertEqual(row["approval"]["actor_id"], "manager")
                self.assertEqual(row["approval"]["placement"]["revision"], 1)
                self.assertEqual((await http.post(root, json=body)).json(), row)
                self.assertEqual(
                    (
                        await http.post(root, json={**body, "horse_id": "other"})
                    ).status_code,
                    409,
                )
                url = root + "/" + row["placement_id"]
                changed = {
                    **body,
                    "request_id": "revision-2",
                    "revision": 1,
                    "horse_id": "other",
                }
                second = (await http.put(url, json=changed)).json()
                self.assertEqual(second["approval"]["placement"]["horse_id"], "other")
                self.assertEqual(second["revision"], 2)
                self.assertEqual(
                    (
                        await http.put(url, json={**changed, "request_id": "late"})
                    ).status_code,
                    409,
                )
                self.assertEqual((await http.post(root, json=body)).json(), row)
                await db.horse_facility_care_authority.update_one(
                    {"barn_id": "b", "horse_id": "h"},
                    {"$set": {"granted": False}},
                    upsert=True,
                )
                pending = (
                    await http.post(root, json={**body, "request_id": "needs-owner"})
                ).json()
                self.assertEqual(
                    (pending["state"], pending["approval"]), ("pending", None)
                )
                self.assertEqual(await db.facility_placements.count_documents({}), 2)
                user.update(role="horse_owner", id="owner")
                self.assertEqual((await http.post(root, json=body)).status_code, 403)
                self.assertEqual(
                    (await http.get("/barn-location-share")).status_code, 403
                )
                await db.barn_location_share_settings.insert_one(
                    {"barn_id": "b", "enabled": True}
                )
                for i in range(2):
                    foreign = {
                        **second,
                        "placement_id": str(i),
                        "barn_id": "outside" if i else "b",
                        "horse_id": "hidden",
                    }
                    await db.facility_placements.insert_one(foreign)
                await db.horses.insert_one(
                    {"id": "hidden", "barn_id": "b", "name": "Star"}
                )
                result = await http.get("/barn-location-share")
                self.assertEqual(result.status_code, 200, result.text)
                scoped = result.json()["planned_occupancy"]
                self.assertNotIn("horses", scoped)
                self.assertEqual(
                    [(r["approved"], r["pending"]) for r in scoped["locations"]],
                    [(1, 1)],
                )
                await db.facility_placements.update_one(
                    {"placement_id": second["placement_id"]}, {"$set": {"revision": 3}}
                )
                scoped = (await http.get("/barn-location-share")).json()[
                    "planned_occupancy"
                ]
                self.assertFalse(scoped["locations"][0]["complete"])
                self.assertEqual(scoped["locations"][0]["approved"], 0)
                # Insert enough current, caller-owned horses to exceed the old 500-row chooser limit.
                horses = [
                    {
                        "id": f"bulk-{i}",
                        "barn_id": "b",
                        "owner_user_id": "owner",
                        "name": "Star",
                    }
                    for i in range(502)
                ]
                await db.horses.insert_many(horses)
                rows = []
                for horse in horses:
                    snap = {
                        **second["approval"]["placement"],
                        "horse_id": horse["id"],
                        "placement_id": horse["id"],
                    }
                    rows.append(
                        {
                            **snap,
                            "state": "approved",
                            "approval": {"actor_id": "manager", "placement": snap},
                        }
                    )
                await db.facility_placements.insert_many(rows)
                scoped = (await http.get("/barn-location-share")).json()[
                    "planned_occupancy"
                ]
                self.assertEqual(scoped["locations"][0]["approved"], 502)

                # An unauthorized revision can propose a change without taking the
                # earlier approved placement off the board. Approval supersedes it atomically.
                user.update(role="barn_manager", id="manager")
                source = (
                    await http.post(
                        root, json={**body, "horse_id": "other", "request_id": "source"}
                    )
                ).json()
                request = {**body, "request_id": "propose-move", "revision": 1}
                source_url = root + "/" + source["placement_id"]
                proposal = (await http.put(source_url, json=request)).json()
                self.assertEqual(proposal["state"], "pending")
                self.assertNotEqual(proposal["placement_id"], source["placement_id"])
                self.assertEqual(
                    (await http.put(source_url, json=request)).json(), proposal
                )
                original = await db.facility_placements.find_one(
                    {"_id": source["placement_id"]}
                )
                self.assertEqual(original["state"], "approved")
                await db.horse_facility_care_authority.update_one(
                    {"horse_id": "h"}, {"$set": {"granted": True}}
                )
                approve = {
                    **request,
                    "request_id": "approve-revision",
                    "revision": proposal["revision"],
                }
                confirmed = await http.put(
                    root + "/" + proposal["placement_id"], json=approve
                )
                self.assertEqual(
                    confirmed.json()["approval"]["placement"]["horse_id"], "h"
                )
                original = await db.facility_placements.find_one(
                    {"_id": source["placement_id"]}
                )
                self.assertEqual(original["state"], "superseded")

                import asyncio

                concurrent = {
                    **body,
                    "request_id": "duplicate-click",
                    "start": body["end"],
                    "end": "2099-01-02T00:00:00Z",
                }
                left, right = await asyncio.gather(
                    http.post(root, json=concurrent), http.post(root, json=concurrent)
                )
                self.assertEqual((left.status_code, right.status_code), (200, 200))
                self.assertEqual(left.json(), right.json())
