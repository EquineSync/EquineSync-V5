// FF-07-R001: the relationships panel groups everyone the horse is related to,
// marks current, pending and past, says what each allows, and hides itself
// when the read is refused.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
      { type: "owner", person: { id: null, name: null, role: null, withheld: "a minor co-owner" }, status: "current",
        scope: ["owner"], source_record: "owner_record:r2", authority: ["read"] },
      { type: "lessee", person: { id: "l1", name: "Lee" }, status: "suspended", scope: ["read"],
        source_record: "grant:g3", authority: [] },
    ],
  } });
  render(<HorseRelationshipsPanel horseId="h1" />);
  expect(await screen.findByTestId("horse-relationships-panel")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/relationships");
  expect(screen.getByTestId("horse-relationship-horse:h1:owner:u1")).toHaveTextContent("Olive");
  expect(screen.getByTestId("horse-relationship-horse:h1:owner:u1")).toHaveTextContent("gives access, ends access");
  expect(screen.getByTestId("horse-relationship-owner_record:r1:kid")).toHaveTextContent("reads only");
  expect(screen.getByTestId("horse-relationship-owner_record:r1:kid")).toHaveTextContent("a guardian acts");
  expect(screen.getByTestId("horse-relationship-barn:b1:b1")).toHaveTextContent("The barn");
  expect(screen.getByTestId("horse-relationship-grant:g2:n…@x.test")).toHaveTextContent("n…@x.test");
  expect(screen.getByTestId("horse-relationship-grant:g2:n…@x.test")).toHaveTextContent("Pending");
  expect(screen.getByTestId("horse-relationship-grant:g1:v1")).toHaveTextContent("Ended 2026-10-01");
  expect(screen.getByTestId("horse-relationship-grant:g1:v1")).toHaveTextContent("It allows nothing now.");
  expect(screen.getByTestId("horse-relationships-notice")).toHaveTextContent("no authority");
  expect(screen.getByTestId("horse-relationship-owner_record:r2:none")).toHaveTextContent("Not shown (a minor co-owner)");
  expect(screen.getByTestId("horse-relationship-grant:g3:l1")).toHaveTextContent("Suspended");
});

test("a refused read shows nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { container } = render(<HorseRelationshipsPanel horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});


test("FF-06-R009: where the page asks for it, a refused read says so instead of an empty card", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { unmount } = render(<HorseRelationshipsPanel horseId="h1" showUnavailable />);
  expect(await screen.findByTestId("horse-relationships-unavailable")).toHaveTextContent("aren't available to you");
  unmount();
  const quiet = render(<HorseRelationshipsPanel horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(quiet.container).toBeEmptyDOMElement();
});


test("FF-06-R009: a read that fails for another reason says so and can be tried again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: { horse_id: "h1", generated_at: "2026-11-02", items: [] } });
  render(<HorseRelationshipsPanel horseId="h1" showUnavailable />);
  expect(await screen.findByTestId("horse-relationships-failed")).toHaveTextContent("couldn't be loaded");
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByText("No relationships recorded.")).toBeInTheDocument();
});


test("providers come without an account id: each reads by name, and its own record tells them apart", async () => {
  // The lead, 11 Nov 2026: the server names a provider and never gives their account id (core/horse_relationships).
  api.get.mockResolvedValue({ data: {
    horse_id: "h1", generated_at: "2026-11-11T09:00:00Z", notice: "Seeing a relationship gives no authority.",
    items: [
      { type: "provider", person: { id: null, name: "Vic", role: "veterinarian" }, status: "current",
        scope: ["provider"], source_record: "grant:g1", authority: ["read_ledger"] },
      { type: "provider", person: { id: null, name: "Fay", role: "farrier" }, status: "current",
        scope: ["farrier"], source_record: "provider_assignment:pa-1", authority: ["read_ledger"] },
      { type: "provider", person: { id: null, name: "Fay", role: "farrier" }, status: "historical",
        scope: ["farrier"], source_record: "provider_assignment:pa-2", authority: [] },
    ],
  } });
  render(<HorseRelationshipsPanel horseId="h1" />);
  expect(await screen.findByTestId("horse-relationship-grant:g1:none")).toHaveTextContent("Vic");
  expect(screen.getByTestId("horse-relationship-provider_assignment:pa-1:none")).toHaveTextContent("Fay");
  expect(screen.getByTestId("horse-relationship-provider_assignment:pa-2:none")).toHaveTextContent("Fay");
  expect(screen.getByTestId("horse-relationships-provider").querySelectorAll("li")).toHaveLength(3);
});

// FF-07-R009: the owner's horse page asks to be told of a failure everywhere, and of a refusal only where a link asked
// for this panel. A failure is never news about what the person may see; a refusal on a page that didn't ask is.
test("asked only about failures, a failed read says it couldn't be loaded and a refusal still shows nothing", async () => {
  api.get.mockClear();
  api.get.mockRejectedValueOnce({ response: { status: 503 } });
  const { unmount } = render(<HorseRelationshipsPanel horseId="h1" showFailure />);
  expect(await screen.findByTestId("horse-relationships-failed")).toHaveTextContent("couldn't be loaded");
  unmount();
  api.get.mockRejectedValueOnce({ response: { status: 403 } });
  const { container } = render(<HorseRelationshipsPanel horseId="h1" showFailure />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });   // the refusal is handled
  expect(container).toBeEmptyDOMElement();
  expect(screen.queryByTestId("horse-relationships-unavailable")).toBeNull();
});
