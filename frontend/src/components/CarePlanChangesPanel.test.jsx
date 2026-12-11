// G1 WS-E: staff record a reasoned change and see the prior value; the owner sees fields, not values.
import React from "react";
const mockCareExecute = jest.fn();
const mockCareOptions = [];
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => (mockCareOptions.push(options), {
  read: require("../lib/api").api.get, disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  // As the real hook does, a refused or held save resolves to null rather than throwing (useRegisteredEditor.execute).
  guardLeave: action => action(), execute: async (action, data) => {
    let result;
    try { result = await mockCareExecute(action, data); } catch { return null; }
    if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import CarePlanChangesPanel from "./CarePlanChangesPanel";

test("staff see the prior value and record a change with a reason, the owner not told unless they choose", async () => {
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
  // FF-11-R005: "Tell the owner" starts off; saving without it sends no owner copy and asks for none.
  expect(screen.getByTestId("care-plan-notify")).not.toBeChecked();
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", { sections: { turnout: { turnout_group: "Quiet paddock" } }, reason: "Bullied in the big group", effective_date: null, notify_owner: false }));
  expect(api.post).not.toHaveBeenCalled();
});

// FF-11-R005 (#1615; lead CQ10, #1700): the text and who reads it are shown before the owner is told, and the save
// sends exactly what was shown.
const SHOWN = { body: "Care plan updated (turnout) from 2026-12-10: Bullied in the big group", reviewed_version: "v7",
  audience_user_ids: ["own", "les"], audience: [{ id: "own", name: "Olive Owner" }, { id: "les", name: "Lee Lessee" }] };

async function fillChange() {
  api.get.mockResolvedValue({ data: { owner_view: false, changes: [] } });
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await screen.findByTestId("care-plan-changes-empty");
  await userEvent.selectOptions(screen.getByTestId("care-plan-section"), "turnout");
  await userEvent.selectOptions(screen.getByTestId("care-plan-field"), "turnout_group");
  await userEvent.type(screen.getByTestId("care-plan-value"), "Quiet paddock");
  await userEvent.type(screen.getByTestId("care-plan-reason"), "Bullied in the big group");
  await userEvent.type(screen.getByTestId("care-plan-effective"), "2026-12-10");
}

test("telling the owner shows the exact text and who reads it first, and the save sends exactly that", async () => {
  api.post.mockResolvedValue({ data: SHOWN });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();   // not before the owner's copy is shown
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-ledger/h1/care-plan-changes/owner-preview",
    { sections: { turnout: { turnout_group: "Quiet paddock" } }, reason: "Bullied in the big group", effective_date: "2026-12-10" }, {}));
  expect(await screen.findByTestId("care-plan-owner-copy")).toHaveTextContent(SHOWN.body);
  expect(screen.getByTestId("care-plan-owner-audience")).toHaveTextContent("Olive Owner, Lee Lessee");
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", {
    sections: { turnout: { turnout_group: "Quiet paddock" } }, reason: "Bullied in the big group", effective_date: "2026-12-10",
    notify_owner: true, owner_copy: SHOWN.body, owner_reviewed_version: "v7", owner_audience_user_ids: ["own", "les"] }));
});

test("an edit after the owner's copy is shown clears it, and the save waits for it to be shown again", async () => {
  api.post.mockResolvedValue({ data: SHOWN });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  await userEvent.type(screen.getByTestId("care-plan-reason"), "; owner to pay");
  expect(screen.queryByTestId("care-plan-owner-copy")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
  expect(mockCareExecute).not.toHaveBeenCalled();
});

test("a horse no one reads updates for says so before the owner is told", async () => {
  api.post.mockResolvedValue({ data: { ...SHOWN, audience_user_ids: [], audience: [] } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  expect(await screen.findByTestId("care-plan-owner-audience")).toHaveTextContent("No one reads this horse's updates yet");
});

// FF-11-R005 review: the success message does not claim an owner was told when the preview showed no one reads it.
test("saving with no readers says no one was told, and with readers says the owner was", async () => {
  const { toast } = require("sonner");
  api.post.mockResolvedValue({ data: { ...SHOWN, audience_user_ids: [], audience: [] } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Care plan changed; no one reads this horse's updates yet, so no one was told"));
  expect(toast.success).not.toHaveBeenCalledWith("Care plan changed; the owner has been told");
  cleanup();
  api.post.mockResolvedValue({ data: SHOWN });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Care plan changed; the owner has been told"));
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


test("a save refused as changed since the owner's copy was shown asks for it to be shown again", async () => {
  api.post.mockResolvedValue({ data: SHOWN });
  mockCareExecute.mockRejectedValueOnce({ response: { status: 409, data: { detail: "Who reads this update changed since you reviewed it." } } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(screen.queryByTestId("care-plan-owner-copy")).not.toBeInTheDocument());
  expect(screen.getByTestId("care-plan-owner-preview")).toBeInTheDocument();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
});

// B12 review A: the copy shown stands for the form as it was when it was shown. An edit, even one later put back as it
// was, asks for the copy to be shown again before the owner is told (the server still checks what is sent).
test.each([
  ["care-plan-reason", "Kicked in the big group", "Bullied in the big group"],
  ["care-plan-value", "Big field", "Quiet paddock"],
  ["care-plan-effective", "2026-12-11", "2026-12-10"],
  ["care-plan-field", "buddies", "turnout_group"],
])("B12 A: %s changed and put back still asks for the owner's copy to be shown again", async (testid, other, original) => {
  api.post.mockResolvedValue({ data: SHOWN });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  fireEvent.change(screen.getByTestId(testid), { target: { value: other } });
  fireEvent.change(screen.getByTestId(testid), { target: { value: original } });
  expect(screen.getByTestId(testid)).toHaveValue(original);
  expect(screen.queryByTestId("care-plan-owner-copy")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  expect(mockCareExecute).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));   // shown again: then it may be sent
  await screen.findByTestId("care-plan-owner-copy");
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("care-plan-submit")).toBeEnabled();
});

// B12 review B: two requests to show the owner's copy, the reason edited between them. Only the latest one asked for is
// kept, whichever order the answers come back in, as the history's own reads do.
test("B12 B: an earlier preview answering after the latest one does not replace it", async () => {
  const deferred = () => { let resolve; const promise = new Promise((done) => { resolve = done; }); return { promise, resolve }; };
  const earlier = deferred(); const latest = deferred();
  const LATEST = { ...SHOWN, body: "Care plan updated (turnout) from 2026-12-10: moved for the winter", reviewed_version: "v8" };
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  api.post.mockReturnValueOnce(earlier.promise).mockReturnValueOnce(latest.promise);
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  fireEvent.change(screen.getByTestId("care-plan-reason"), { target: { value: "moved for the winter" } });
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  expect(api.post).toHaveBeenCalledTimes(2);
  await act(async () => { latest.resolve({ data: LATEST }); });
  await act(async () => { earlier.resolve({ data: SHOWN }); });
  expect(screen.getByTestId("care-plan-owner-copy")).toHaveTextContent(LATEST.body);
  expect(screen.getByTestId("care-plan-submit")).toBeEnabled();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", expect.objectContaining({
    reason: "moved for the winter", notify_owner: true, owner_copy: LATEST.body, owner_reviewed_version: "v8" })));
});

// #1888, the independent review of the successor: a save sent while an earlier one is still held is answered by the
// earlier one's receipt (useRegisteredEditor.execute checks it instead of saving again). When that receipt says the
// owner was not told (telling them was refused when it was committed), the message says so, whatever the form asks.
test("a receipt saying the owner was not told is reported as such, and a told receipt still says the owner was", async () => {
  const { toast } = require("sonner");
  api.post.mockResolvedValue({ data: SHOWN });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  mockCareExecute.mockResolvedValue({ data: { id: "c1", owner_told: false } });
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Care plan changed; the owner was not told"));
  expect(toast.success).not.toHaveBeenCalledWith("Care plan changed; the owner has been told");
  cleanup();
  // The control: the receipt says the owner was told.
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  mockCareExecute.mockResolvedValue({ data: { id: "c2", owner_told: true, owner_update_id: "ou2" } });
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Care plan changed; the owner has been told"));
});

// #1888, Question 1 (approved 9 Dec 2026): a held save is sent again, identically and once, after its receipt read finds
// the claim, so a lost link or an email that failed to queue is repaired from the app (useRegisteredEditor).
test("the care-plan editor opts in to sending a held save again after its receipt read", async () => {
  api.get.mockResolvedValue({ data: { owner_view: false, changes: [] } });
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await screen.findByTestId("care-plan-changes-empty");
  expect(mockCareOptions.at(-1)).toMatchObject({ name: "plan_change", subjectId: "h1", resendOnRecovery: true });
});
