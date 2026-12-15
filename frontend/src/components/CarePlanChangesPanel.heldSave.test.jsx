// #1888, the lead's ruling on 4015cd75 (item 2): a way out for someone holding a care-plan save that tells the owner
// once they may no longer tell the owner. Their form does not open (the protected draft answers 403 plan_fields_only)
// and Check saved action is refused, so the panel offers the held-save exit: it asks, by the form's own context, whether
// their change was saved, clears the held save when they choose, and opens the form again for a plain change. It shows
// none of the held input. The panel runs on the real care editor hooks; the private-draft store, the session and the
// network are stand-ins.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { api } from "../lib/api";
import CarePlanChangesPanel from "./CarePlanChangesPanel";

let mockUser = { id: "planner", role: "trainer", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("./OwnerReadsHint", () => () => null);

const HELD = "/recovery-drafts/held-save";
const CONTEXT = { adapter: "care_editor_plan_change", subject_id: "h1", record_id: null, source_version: "everyday-editor:v1" };
const LOCKED = "Recovery is locked until your current access is confirmed.";

// The draft refuses to open while the held save is there (the first open, resetToken 0), and opens empty once the
// panel has asked for it again (any later resetToken).
function drafts(code = "plan_fields_only") {
  useProtectedDraft.mockImplementation(({ resetToken }) => (resetToken ? {
    status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
    guardLeave: (action) => action() } : {
    status: "unavailable", ready: false, openFailed: true, error: LOCKED, code, guardLeave: (action) => action() }));
}

const held = () => api.post.mock.calls.filter(([path]) => path === HELD);

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "planner", role: "trainer", barn_id: "barn" };
  api.get.mockImplementation((path) => {
    if (path.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-1" } });
    if (path === "/horse-ledger/h1/care-plan-changes") return Promise.resolve({ data: { owner_view: false, changes: [] } });
    return Promise.resolve({ data: [] });
  });
});

// The lead's ruling on 6c169ce1 (#1888, comment 7635444671): three answers. Saved where the save is proven, Not saved only
// where the server holds no claim of it, and Not confirmed where it was claimed with no history row or completed result:
// the change may be partly recorded, so they check the care plan and its history before recording it again. The fresh
// review of e5c7b5e6 (finding 4): it names the save still running too, so an empty plan is not taken as not saved.
const OUTCOMES = {
  saved: "Saved: your change is on the care plan. Clearing the held save keeps it.",
  not_saved: "Not saved: your change is not on the care plan. Clearing the held save discards it.",
  not_confirmed: "Not confirmed: your save may still be running, or your change may be partly recorded. Check the care plan and its history before recording it again. Clearing the held save leaves the care plan as it is.",
};

test.each([
  ["saved", "Held save cleared. Your change stays on the care plan; you can record a plain change."],
  ["not_saved", "Held save cleared. That change was not saved; you can record a plain change."],
  ["not_confirmed", "Held save cleared. Your save may still be running, or your change may be partly recorded: check the care plan and its history before you record a plain change."],
])(
  "item 2: the holder learns whether their change was saved (%s), clears the held save, and the form opens for a plain change",
  async (change, cleared) => {
    drafts();
    api.post.mockImplementation((path, body) => (path === HELD
      ? Promise.resolve({ data: { change, cleared: body.clear } }) : Promise.reject(new Error("unexpected"))));
    render(<CarePlanChangesPanel horseId="h1" canEdit />);
    const exit = await screen.findByTestId("care-plan-held-save");
    expect(exit).toHaveTextContent("This form holds a save that tells the owner");
    expect(screen.getByRole("region", { name: "Held save: tells the owner" })).toBe(exit);   // finding 9 of 21ec116f
    expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
    expect(screen.queryByText("Clear held save")).not.toBeInTheDocument();   // only once they know what it holds
    await userEvent.click(screen.getByText("Check held save"));
    expect(await screen.findByTestId("care-plan-held-save-outcome")).toHaveTextContent(OUTCOMES[change]);
    expect(held()).toEqual([[HELD, { ...CONTEXT, clear: false }, expect.anything()]]);
    await userEvent.click(screen.getByText("Clear held save"));
    await waitFor(() => expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument());
    expect(held()[1]).toEqual([HELD, { ...CONTEXT, clear: true }, expect.anything()]);
    const { toast } = require("sonner");
    expect(toast.success).toHaveBeenCalledWith(cleared);
    expect(useProtectedDraft).toHaveBeenLastCalledWith(expect.objectContaining({ resetToken: 1 }));
    expect(screen.getByTestId("care-plan-changes-heading")).toHaveFocus();   // not lost to the page (finding 9)
    await userEvent.type(screen.getByTestId("care-plan-reason"), "Quieter paddock");
    await waitFor(() => expect(screen.getByTestId("care-plan-submit")).toBeEnabled());
    expect(screen.getByTestId("care-plan-notify")).not.toBeChecked();
  });

// The fresh review of ed8b7a82 (finding 6): a refusal that ends the exit (they may tell the owner again, the draft
// holds no told save, or there is none) says why and opens the form again, so the form is not left stuck.
test.each([
  ["held_save_still_yours", 409, "You may still tell the owner. Open the form and use Check saved action."],
  ["held_save_not_told", 409, "This form holds no save that tells the owner. Open the form to continue."],
  ["recovery_not_found", 404, "This private recovery draft is unavailable."],
])("item 2: a refusal that ends the exit (%s) says why and opens the form again", async (code, status, message) => {
  drafts();
  api.post.mockImplementation((path) => (path === HELD ? Promise.reject({ response: { status, data: { detail: { code, message } } } })
    : Promise.reject(new Error("unexpected"))));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  await waitFor(() => expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument());
  const { toast } = require("sonner");
  expect(toast.error).toHaveBeenCalledWith(message);
  expect(useProtectedDraft).toHaveBeenLastCalledWith(expect.objectContaining({ resetToken: 1 }));
  expect(screen.getByTestId("care-plan-changes-heading")).toHaveFocus();
  expect(held()).toEqual([[HELD, { ...CONTEXT, clear: false }, expect.anything()]]);   // nothing cleared
});

// Control: a failure that is no answer keeps the exit, says so and opens nothing.
test("item 2: an exit that could not be reached stays, says so and clears nothing", async () => {
  drafts();
  api.post.mockImplementation(() => Promise.reject(new Error("Network Error")));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toHaveTextContent("The held save could not be checked. Try again.");
  expect(screen.queryByText("Clear held save")).not.toBeInTheDocument();
  expect(useProtectedDraft).not.toHaveBeenCalledWith(expect.objectContaining({ resetToken: 1 }));
});

// A refusal that does not end the exit (the draft changed while it was being cleared) is shown in the exit, which stays.
test("item 2: a refusal that does not end the exit is shown there and the exit stays", async () => {
  drafts();
  api.post.mockImplementation((path, body) => (path !== HELD ? Promise.reject(new Error("unexpected"))
    : body.clear ? Promise.reject({ response: { status: 409, data: { detail: { code: "recovery_conflict", message: "This draft changed before it could be cleared." } } } })
      : Promise.resolve({ data: { change: "not_saved", cleared: false } })));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  await userEvent.click(await screen.findByText("Clear held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toHaveTextContent("This draft changed before it could be cleared.");
  expect(screen.getByTestId("care-plan-held-save")).toBeInTheDocument();
  expect(useProtectedDraft).not.toHaveBeenCalledWith(expect.objectContaining({ resetToken: 1 }));
});

// The fresh review of ee51e740 (F1): a Check refused with plain text (a read-only barn's) shows it in its own words,
// and no Clear is offered without an answer.
test("item 2: a Check refused in plain text is shown in its own words, and no Clear is offered", async () => {
  drafts();
  api.post.mockImplementation((path) => (path !== HELD ? Promise.reject(new Error("unexpected"))
    : Promise.reject({ response: { status: 403, data: { detail: "This barn is read-only." } } })));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toHaveTextContent("This barn is read-only.");
  expect(screen.queryByText("Clear held save")).not.toBeInTheDocument();
  expect(useProtectedDraft).not.toHaveBeenCalledWith(expect.objectContaining({ resetToken: 1 }));
});

// The fresh review of d12c6616 (finding 4): a Clear that fails says the held save could not be cleared, not checked,
// and a refusal whose detail is plain text (a read-only barn's) is shown in its own words. The exit and its Clear stay.
test.each([
  ["no answer", () => Promise.reject(new Error("Network Error")), "The held save could not be cleared. Try again."],
  ["an answer without an outcome", () => Promise.resolve({ data: {} }), "The held save could not be cleared. Try again."],
  ["a refusal in plain text", () => Promise.reject({ response: { status: 403, data: { detail: "This barn is read-only." } } }),
    "This barn is read-only."],
])("item 2: a Clear that fails with %s says so, and the exit and its Clear stay", async (_, failed, message) => {
  drafts();
  api.post.mockImplementation((path, body) => (path !== HELD ? Promise.reject(new Error("unexpected"))
    : body.clear ? failed() : Promise.resolve({ data: { change: "saved", cleared: false } })));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  await userEvent.click(await screen.findByText("Clear held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toHaveTextContent(message);
  expect(screen.getByText("Clear held save")).toBeInTheDocument();
  expect(useProtectedDraft).not.toHaveBeenCalledWith(expect.objectContaining({ resetToken: 1 }));
});

// Findings 7 and 8: the outcome is announced, and a later Check that fails leaves no earlier outcome or Clear beside it.
// The fresh review of 1b928830 (finding 3): the status region is there, empty, before the first answer, so a screen
// reader announces the answer when it is written into it; a failed Check empties it rather than removing it.
test("item 2: the outcome is announced, and a failed second Check removes it and the Clear", async () => {
  drafts();
  let calls = 0;
  api.post.mockImplementation((path) => (path === HELD && ++calls === 1
    ? Promise.resolve({ data: { change: "saved", cleared: false } }) : Promise.reject(new Error("Network Error"))));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  const outcome = await screen.findByTestId("care-plan-held-save-outcome");   // the page has other status regions
  expect(outcome).toHaveAttribute("role", "status");
  expect(outcome).toBeEmptyDOMElement();
  await userEvent.click(screen.getByText("Check held save"));
  await waitFor(() => expect(outcome).toHaveTextContent("Saved: your change is on the care plan."));
  expect(screen.getByTestId("care-plan-held-save-outcome")).toBe(outcome);   // the same region, written into
  await userEvent.click(screen.getByText("Check held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toBeInTheDocument();
  expect(screen.getByTestId("care-plan-held-save-outcome")).toBeEmptyDOMElement();
  expect(screen.queryByText("Clear held save")).not.toBeInTheDocument();
});

// The fresh review of 21ec116f (finding 1): someone plan-only (a manager demoted to trainer with turnout-plan authority)
// has no care-plan form, so no open refuses them. The panel asks the exit once whether a told save is held for them,
// offers it when one is, and once it is cleared there is no form to open: the exit goes and nothing else appears.
test.each([
  ["saved", "Held save cleared. Your change stays on the care plan."],
  ["not_saved", "Held save cleared. That change was not saved."],
  ["not_confirmed", "Held save cleared. Your save may still be running, or your change may be partly recorded: check the care plan and its history."],
])("item 2: a plan-only holder is asked for, offered the exit, learns (%s), clears, and no form opens", async (change, cleared) => {
  drafts();
  api.post.mockImplementation((path, body) => (path === HELD
    ? Promise.resolve({ data: { change, cleared: body.clear } }) : Promise.reject(new Error("unexpected"))));
  render(<CarePlanChangesPanel horseId="h1" planOnly />);
  const exit = await screen.findByTestId("care-plan-held-save");
  expect(held()).toEqual([[HELD, { ...CONTEXT, clear: false }, expect.anything()]]);
  // The fresh review of 4cb684ee (finding 4): they have no care-plan form here, so the exit sends them to none.
  expect(exit).toHaveTextContent("The care plan holds a save of yours that tells the owner, and you can no longer tell the owner. Check whether your change was saved, then clear the held save. The plan changes you may make are under Edit on the Care Ledger.");
  expect(exit).not.toHaveTextContent("form");
  await userEvent.click(screen.getByText("Check held save"));
  await waitFor(() => expect(screen.getByTestId("care-plan-held-save-outcome")).toHaveTextContent(OUTCOMES[change]));
  await userEvent.click(screen.getByText("Clear held save"));
  await waitFor(() => expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument());
  expect(held()[2]).toEqual([HELD, { ...CONTEXT, clear: true }, expect.anything()]);
  const { toast } = require("sonner");
  expect(toast.success).toHaveBeenCalledWith(cleared);
  expect(screen.queryByTestId("care-plan-change-form")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-changes-heading")).toHaveFocus();
});

// The fresh review of 4cb684ee (finding 4): a refusal that ends a plan-only holder's exit says why in their terms, not
// the server's "Open the form", since they have no form here.
test.each([
  ["held_save_still_yours", 409, "You may tell the owner again. Reload the page to use the care-plan form."],
  ["held_save_not_told", 409, "No held save that tells the owner is left to check."],
  ["recovery_not_found", 404, "No held save that tells the owner is left to check."],
])("item 2: a refusal that ends a plan-only holder's exit (%s) says why without a form", async (code, status, message) => {
  drafts();
  api.post.mockImplementation((path, body) => (path !== HELD ? Promise.reject(new Error("unexpected"))
    : body.clear ? Promise.reject({ response: { status, data: { detail: { code, message: "Open the form to continue." } } } })
      : Promise.resolve({ data: { change: "not_saved", cleared: false } })));
  render(<CarePlanChangesPanel horseId="h1" planOnly />);
  await userEvent.click(await screen.findByText("Check held save"));
  await userEvent.click(await screen.findByText("Clear held save"));
  await waitFor(() => expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument());
  const { toast } = require("sonner");
  expect(toast.error).toHaveBeenCalledWith(message);
});

// The fresh review of 4cb684ee (finding 5): when the panel's context changes under it (here the signed-in role), its
// editor locks, and an exit offered before is withdrawn rather than left with buttons whose answers are dropped.
test("item 2: a plan-only holder's exit is withdrawn when the editor locks", async () => {
  drafts();
  api.post.mockImplementation((path) => (path === HELD ? Promise.resolve({ data: { change: "saved", cleared: false } })
    : Promise.reject(new Error("unexpected"))));
  const { rerender } = render(<CarePlanChangesPanel horseId="h1" planOnly />);
  await screen.findByTestId("care-plan-held-save");
  mockUser = { ...mockUser, role: "groom" };
  rerender(<CarePlanChangesPanel horseId="h1" planOnly />);
  await waitFor(() => expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument());
});

// Finding 7: an answer that arrives after the horse changed belongs to the other horse's form. It is dropped: no toast,
// no reopen, no outcome.
test("item 2: an answer that arrives after the horse changed is dropped", async () => {
  drafts();
  let answerClear;
  api.post.mockImplementation((path, body) => (path !== HELD ? Promise.reject(new Error("unexpected"))
    : body.clear ? new Promise((resolve) => { answerClear = resolve; }) : Promise.resolve({ data: { change: "saved", cleared: false } })));
  const { rerender } = render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  await userEvent.click(await screen.findByText("Clear held save"));
  rerender(<CarePlanChangesPanel horseId="h2" canEdit />);
  await act(async () => {
    answerClear({ data: { change: "saved", cleared: true } });
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
  const { toast } = require("sonner");
  expect(toast.success).not.toHaveBeenCalled();
  expect(useProtectedDraft).not.toHaveBeenCalledWith(expect.objectContaining({ resetToken: 1 }));
});

// Finding 8: an answer that does not say whether the change was saved is no answer.
// The lead's ruling on 6c169ce1: an answer is one of the three words; the earlier yes-or-no answer, or another word, is none.
test.each([["nothing", {}], ["a yes-or-no answer", { change_saved: true, cleared: false }],
  ["another word", { change: "partly", cleared: false }], ["no cleared", { change: "not_confirmed" }]])(
  "item 2: an answer without a saved, not-saved or not-confirmed outcome (%s) is shown as a failure", async (_name, data) => {
  drafts();
  api.post.mockImplementation((path) => (path === HELD ? Promise.resolve({ data }) : Promise.reject(new Error("unexpected"))));
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toHaveTextContent("The held save could not be checked. Try again.");
  expect(screen.getByTestId("care-plan-held-save-outcome")).toBeEmptyDOMElement();
  expect(screen.queryByText("Clear held save")).not.toBeInTheDocument();
});

// Finding 10: the answer to a clear was lost; asked again, the exit answers that it was cleared. That is taken as the
// clear: it is told, and the form opens.
test("item 2: a clear whose answer was lost, answered on the next Check, is taken as cleared", async () => {
  drafts();
  let calls = 0;
  api.post.mockImplementation((path) => {
    if (path !== HELD) return Promise.reject(new Error("unexpected"));
    calls += 1;
    if (calls === 1) return Promise.resolve({ data: { change: "not_saved", cleared: false } });
    if (calls === 2) return Promise.reject(new Error("Network Error"));   // the clear, its answer lost
    return Promise.resolve({ data: { change: "not_saved", cleared: true } });
  });
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await userEvent.click(await screen.findByText("Check held save"));
  await userEvent.click(await screen.findByText("Clear held save"));
  expect(await screen.findByTestId("care-plan-held-save-failure")).toBeInTheDocument();
  await userEvent.click(screen.getByText("Check held save"));
  await waitFor(() => expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument());
  const { toast } = require("sonner");
  expect(toast.success).toHaveBeenCalledWith("Held save cleared. That change was not saved; you can record a plain change.");
  expect(useProtectedDraft).toHaveBeenLastCalledWith(expect.objectContaining({ resetToken: 1 }));
});

// Controls: the exit is offered only for that refusal, and not on the owner's view.
test.each([["another refusal", "recovery_denied", true], ["owner view", "plan_fields_only", false]])(
  "no held-save exit for %s", async (_name, code, canEdit) => {
    drafts(code);
    render(<CarePlanChangesPanel horseId="h1" canEdit={canEdit} ownerView={!canEdit} />);
    await screen.findByTestId("care-plan-changes-empty");
    expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });
