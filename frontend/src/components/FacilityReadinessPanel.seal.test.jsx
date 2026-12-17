// FF-01-R003 (R003-2b). Mac 2 mutant F6 survived at d77a290e: emptying the panel's lock callback left every test
// passing, because a change of person or barn re-runs the read effect anyway. The lead (23 Nov 2026, 04:25Z): "a recovery
// seal without an identity change. The panel must clear its rows and show the loading or locked state, not the old
// readiness." With the same person and barn the read effect does not re-run, so only the lock callback clears the panel
// between the seal (BarnSwitcher calls sealRecovery) and the reload. In its own file, so the panel's other tests (and the
// catches recorded against them) are unchanged.
import React from "react";
import { act, render, screen } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";
import FacilityReadinessPanel from "./FacilityReadinessPanel";

const AS_OF = "2026-11-22T21:00:00+00:00";
const answer = {
  as_of: AS_OF,
  areas: {
    billing: { state: "configured", words: "Payouts are set up", source: "stripe_connect", as_of: "2026-11-20T09:15:00+00:00" },
    documents: { state: "unavailable", words: "Not set up", source: "docusign", as_of: AS_OF },
    permissions: { state: "unavailable", words: "Not tracked yet", source: "platform", as_of: AS_OF },
  },
  counts: { horses: { count: 3, as_of: AS_OF } },
};
const settle = async () => { await act(async () => {}); };
const tile = (id) => screen.getByTestId(`readiness-${id}`);

beforeEach(() => { jest.clearAllMocks(); });

test("a recovery seal with the same person and barn clears the readiness shown, never leaving the old states", async () => {
  api.get.mockResolvedValue({ data: answer });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(tile("billing")).toHaveTextContent("Payouts are set up");
  expect(tile("horses")).toHaveTextContent("3 horses on record");
  await act(async () => { await sealRecovery(); });
  expect(screen.queryByText("Payouts are set up")).toBeNull();
  expect(screen.queryByText("3 horses on record")).toBeNull();
  expect(document.querySelector("[data-tone='success']")).toBeNull();
  expect(tile("billing")).toHaveTextContent("Checking…");
  // Sealed: no new read is made for the sealed session.
  expect(api.get).toHaveBeenCalledTimes(1);
});
