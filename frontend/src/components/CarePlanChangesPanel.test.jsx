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
  api.get.mockResolvedValue({ data: { owner_view: false, changes: [{ id: "c1", sections: { feeding: { grain_feed_type: "Senior low-starch" } }, previous: { feeding: { grain_feed_type: "Senior" } }, reason: "Vet advised", effective_date: "2026-09-24", created_by_name: "Ada", owner_update_id: "ou1", owner_told: true }] } });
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
// #1888, the lead's review of 93696836 (items 3 and 5): the message names the people who can read the update now, as
// the save's answer gives them, and a change published to no one says no one was told.
test("saving with no readers says no one was told, and with readers names who can read it", async () => {
  const { toast } = require("sonner");
  api.post.mockResolvedValue({ data: { ...SHOWN, audience_user_ids: [], audience: [] } });
  mockCareExecute.mockResolvedValue({ data: { id: "c1", owner_told: false, owner_update_id: "ou1", owner_readers: [] } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Care plan changed; no one reads this horse's updates yet, so no one was told"));
  expect(toast.success).toHaveBeenCalledTimes(1);
  cleanup();
  api.post.mockResolvedValue({ data: SHOWN });
  mockCareExecute.mockResolvedValue({ data: { id: "c2", owner_told: true, owner_update_id: "ou2", owner_readers: SHOWN.audience } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Care plan changed; the owner update is published. Read by: Olive Owner, Lee Lessee"));
  expect(toast.success).toHaveBeenCalledTimes(1);
});

// Item 3: the readers are those of the save's answer, not of the preview shown before it (a reader suspended or
// reactivated between the two), and an update no one can read now does not claim anyone was told.
test.each([
  ["one reader suspended since the preview", [{ id: "own", name: "Olive Owner" }], "Care plan changed; the owner update is published. Read by: Olive Owner"],
  ["every reader suspended since the preview", [], "Care plan changed; the owner update is published, but no one can read it now"],
])("the saved message follows the save's answer: %s", async (_label, readers, message) => {
  const { toast } = require("sonner");
  api.post.mockResolvedValue({ data: SHOWN });
  mockCareExecute.mockResolvedValue({ data: { id: "c3", owner_told: true, owner_update_id: "ou3", owner_readers: readers } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  toast.success.mockClear();
  await userEvent.click(screen.getByTestId("care-plan-submit"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(message));
  expect(toast.success).toHaveBeenCalledTimes(1);
});

// Item 3 and correction 3: a preview whose recorded readers cannot read now (suspended) says so, not "no one reads
// this horse's updates yet", and names no one.
test("a preview whose readers cannot read now says no one can read it now", async () => {
  api.post.mockResolvedValue({ data: { ...SHOWN, audience_user_ids: ["own", "les"], audience: [] } });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  const line = await screen.findByTestId("care-plan-owner-audience");
  expect(line).toHaveTextContent("No one can read this update now.");
  expect(line).not.toHaveTextContent("Olive Owner");
  expect(line).not.toHaveTextContent("No one reads this horse's updates yet");
  // The fresh review, finding 5: the heading says the same as the line under it.
  expect(screen.getByTestId("care-plan-owner-step")).toHaveTextContent("No one can read this now");
  expect(screen.getByTestId("care-plan-owner-step")).not.toHaveTextContent("The owner will read");
});

// Item 5: the history gives the server's one answer, so a change published to no one is not marked "owner told".
test("the history marks owner told only where the server says the owner was told", async () => {
  api.get.mockResolvedValue({ data: { owner_view: false, changes: [
    { id: "c1", sections: { turnout: { buddies: "Ned" } }, previous: {}, reason: "Settled", effective_date: "2026-12-01", owner_update_id: "ou1", owner_told: false },
    { id: "c2", sections: { turnout: { buddies: "Ola" } }, previous: {}, reason: "Settled", effective_date: "2026-12-02", owner_update_id: "ou2", owner_told: true }] } });
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  expect(await screen.findByTestId("care-plan-change-c2")).toHaveTextContent("owner told");
  expect(screen.getByTestId("care-plan-change-c1")).not.toHaveTextContent("owner told");
});

// Item 8: the two text buttons are readable: their text colour has at least 4.5:1 contrast with the card behind them.
test("the owner-preview and history buttons use a text colour with enough contrast", async () => {
  const colors = jest.requireActual("../../tailwind.config.js").theme.extend.colors.equine;
  // A look setting holds its day colour as the fallback: "rgb(var(--look-ink, 42 42 50) / ...)".
  const channels = (value) => (value.startsWith("#")
    ? [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16))
    : value.match(/, (\d+) (\d+) (\d+)\)/).slice(1).map(Number));
  const luminance = (hex) => {
    const [r, g, b] = channels(hex).map((c) => c / 255)
      .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };
  api.post.mockResolvedValue({ data: SHOWN });
  await fillChange();
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  for (const id of ["care-plan-owner-preview", "care-plan-history-retry"]) {
    const names = [...screen.getByTestId(id).classList].filter((c) => /^text-equine-[A-Za-z]+$/.test(c));
    expect(names).toHaveLength(1);
    const hex = colors[names[0].replace("text-equine-", "")];
    expect(contrast(hex, colors.card)).toBeGreaterThanOrEqual(4.5);
  }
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

// The merge form's "Open the Other Profile's Care Plan" links to ?tab=care#care-plan-changes (#1469 B items, 15 Nov 2026).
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
