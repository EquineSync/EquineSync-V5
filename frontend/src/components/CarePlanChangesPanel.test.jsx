// G1 WS-E: staff record a reasoned change and see the prior value; the owner sees fields, not values.
import React from "react";
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  read: require("../lib/api").api.get, disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import CarePlanChangesPanel from "./CarePlanChangesPanel";

test("staff see the prior value and record a change with a reason, telling the owner", async () => {
  api.get.mockResolvedValue({ data: { owner_view: false, changes: [{ id: "c1", sections: { feeding: { grain_feed_type: "Senior low-starch" } }, previous: { feeding: { grain_feed_type: "Senior" } }, reason: "Vet advised", effective_date: "2026-09-24", created_by_name: "Ada", owner_update_id: "ou1" }] } });
  api.post.mockResolvedValue({ data: {} });
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  expect(await screen.findByTestId("care-plan-change-c1")).toHaveTextContent("Senior");
  expect(screen.getByTestId("care-plan-change-c1")).toHaveTextContent("Senior low-starch");
  expect(screen.getByTestId("care-plan-change-c1")).toHaveTextContent("owner told");
  await userEvent.selectOptions(screen.getByTestId("care-plan-section"), "turnout");
  await userEvent.selectOptions(screen.getByTestId("care-plan-field"), "turnout_group");
  await userEvent.type(screen.getByTestId("care-plan-value"), "Quiet paddock");
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
  await userEvent.type(screen.getByTestId("care-plan-reason"), "Bullied in the big group");
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", { sections: { turnout: { turnout_group: "Quiet paddock" } }, reason: "Bullied in the big group", effective_date: null, notify_owner: true }));
});

test("the owner sees which fields changed, when and why, and no form", async () => {
  api.get.mockResolvedValue({ data: { owner_view: true, changes: [{ id: "c1", fields: { feeding: ["grain_feed_type"] }, reason: "Vet advised", effective_date: "2026-09-24", created_by_name: "Ada" }] } });
  render(<CarePlanChangesPanel horseId="h1" ownerView />);
  expect(await screen.findByTestId("care-plan-change-c1")).toHaveTextContent("Feeding: grain feed type");
  expect(screen.getByTestId("care-plan-change-c1")).toHaveTextContent("Vet advised");
  expect(screen.queryByTestId("care-plan-change-form")).not.toBeInTheDocument();
});

test("the field once called staff-only warnings is named handling warnings, and value and reason say the owner reads them", async () => {
  api.get.mockResolvedValue({ data: { owner_view: false, changes: [{ id: "c2", sections: { handling_behavior: { staff_only_warnings: "Two handlers" } }, previous: {}, reason: "Kicked", effective_date: "2026-10-30", created_by_name: "Ada" }] } });
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  expect(await screen.findByText(/handling warnings:/)).toBeInTheDocument();
  expect(screen.queryByText(/staff only warnings/)).toBeNull();
  await userEvent.selectOptions(screen.getByTestId("care-plan-section"), "handling_behavior");
  expect(screen.getByRole("option", { name: "handling warnings" })).toBeInTheDocument();
  for (const id of ["care-plan-value", "care-plan-reason"]) {
    const label = screen.getByTestId(id).closest("label");
    expect(label).not.toHaveTextContent("owner can read");  // not part of the field's name
    expect(label.nextElementSibling).toHaveTextContent("The horse's owner can read this.");
  }
});

test("the owner's view speaks of this horse, since a guardian reads it too", async () => {
  api.get.mockResolvedValue({ data: { owner_view: true, changes: [] } });
  render(<CarePlanChangesPanel horseId="h1" ownerView />);
  expect(await screen.findByText(/Changes the barn made to this horse's routine/)).toBeInTheDocument();
});

// The merge form's "Open the other profile's care plan" links to ?tab=care#care-plan-changes (#1469 B items, 15 Nov 2026).
test("a link to the plan's changes lands on them once they have loaded", async () => {
  const scroll = jest.fn();
  window.location.hash = "#care-plan-changes";
  Element.prototype.scrollIntoView = scroll;
  try {
    let arrive;
    api.get.mockReturnValue(new Promise((resolve) => { arrive = resolve; }));   // the changes load after the ledger
    render(<CarePlanChangesPanel horseId="h1" />);
    expect(screen.getByTestId("care-plan-changes")).toHaveAttribute("id", "care-plan-changes");
    await new Promise((r) => setTimeout(r, 0));
    expect(scroll).not.toHaveBeenCalled();   // not while they are still loading: the card has no height yet
    await act(async () => { arrive({ data: { owner_view: false, changes: [] } }); });
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    expect(scroll.mock.instances[0]).toBe(screen.getByTestId("care-plan-changes"));
  } finally {
    window.location.hash = "";
    delete Element.prototype.scrollIntoView;
  }
});

test("a ledger reload that mounts the panel again does not land it again, a new visit does", async () => {
  const scroll = jest.fn();
  window.history.pushState({ key: "visit-1" }, "", "/horses/h2?tab=care#care-plan-changes");
  Element.prototype.scrollIntoView = scroll;
  try {
    api.get.mockResolvedValue({ data: { owner_view: false, changes: [] } });
    const first = render(<CarePlanChangesPanel horseId="h2" />);
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1));
    first.unmount();                                   // CareLedgerTab's refetch shows "Loading" and drops the panel
    render(<CarePlanChangesPanel horseId="h2" />);
    await screen.findByTestId("care-plan-changes-empty");   // loaded again, so the effect has had its chance
    await new Promise((r) => setTimeout(r, 0));
    expect(scroll).toHaveBeenCalledTimes(1);
    window.history.pushState({ key: "visit-2" }, "", "/horses/h2?tab=care#care-plan-changes");   // the link again
    cleanup();
    render(<CarePlanChangesPanel horseId="h2" />);
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(2));
  } finally {
    window.history.replaceState(null, "", "/");
    delete Element.prototype.scrollIntoView;
  }
});

test("without the hash the panel does not scroll", async () => {
  const scroll = jest.fn();
  // A visit of its own, never landed before, so only the missing hash keeps it from scrolling (not the visits set).
  window.history.pushState({ key: "visit-without-hash" }, "", "/horses/h1?tab=care");
  Element.prototype.scrollIntoView = scroll;
  try {
    api.get.mockResolvedValue({ data: { owner_view: false, changes: [] } });
    render(<CarePlanChangesPanel horseId="h1" />);
    await screen.findByTestId("care-plan-changes-empty");
    await new Promise((r) => setTimeout(r, 0));
    expect(scroll).not.toHaveBeenCalled();
  } finally {
    window.history.replaceState(null, "", "/");
    delete Element.prototype.scrollIntoView;
  }
});
