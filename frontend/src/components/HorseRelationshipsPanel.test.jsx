// FF-07-R001: the relationships panel groups everyone the horse is related to,
// marks current, pending and past, says what each allows, and hides itself
// when the read is refused.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import HorseRelationshipsPanel from "./HorseRelationshipsPanel";

test("relationships are grouped with their status and what they allow", async () => {
  api.get.mockResolvedValue({ data: {
    horse_id: "h1", generated_at: "2026-11-02T09:00:00Z", notice: "Seeing a relationship gives no authority.",
    items: [
      { type: "owner", person: { id: "u1", name: "Olive", role: "horse_owner" }, status: "current", since: null,
        until: null, scope: ["owner"], source_record: "horse:h1:owner", authority: ["grant_access", "revoke_access"] },
      { type: "owner", person: { id: "kid", name: "Kit", role: "horse_owner" }, status: "current", since: null,
        until: null, scope: ["owner"], source_record: "owner_record:r1", authority: ["read"],
        note: "Reads the horse's access; a guardian acts for a minor owner." },
      { type: "custodian", person: { id: "b1", name: null, role: "facility" }, status: "current", scope: ["care"],
        source_record: "barn:b1", authority: ["grant_access"] },
      { type: "provider", person: { id: null, name: null, role: null, invited_as: "n…@x.test" }, status: "pending",
        scope: ["provider"], source_record: "grant:g2", authority: [] },
      { type: "ledger_grantee", person: { id: "v1", name: "Vic" }, status: "historical", until: "2026-10-01",
        scope: ["prospective_buyer"], source_record: "grant:g1", authority: [] },
    ],
  } });
  render(<HorseRelationshipsPanel horseId="h1" />);
  expect(await screen.findByTestId("horse-relationships-panel")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/relationships");
  expect(screen.getByTestId("horse-relationship-horse:h1:owner")).toHaveTextContent("Olive");
  expect(screen.getByTestId("horse-relationship-horse:h1:owner")).toHaveTextContent("gives access, ends access");
  expect(screen.getByTestId("horse-relationship-owner_record:r1")).toHaveTextContent("reads only");
  expect(screen.getByTestId("horse-relationship-owner_record:r1")).toHaveTextContent("a guardian acts");
  expect(screen.getByTestId("horse-relationship-barn:b1")).toHaveTextContent("The barn");
  expect(screen.getByTestId("horse-relationship-grant:g2")).toHaveTextContent("n…@x.test");
  expect(screen.getByTestId("horse-relationship-grant:g2")).toHaveTextContent("Pending");
  expect(screen.getByTestId("horse-relationship-grant:g1")).toHaveTextContent("Ended 2026-10-01");
  expect(screen.getByTestId("horse-relationship-grant:g1")).toHaveTextContent("It allows nothing now.");
  expect(screen.getByTestId("horse-relationships-notice")).toHaveTextContent("no authority");
});

test("a refused read shows nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { container } = render(<HorseRelationshipsPanel horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});
