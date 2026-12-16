import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import MedicationOrderEntry, { ORDER_DRAFT, ORDER_ENTRY, withOrder } from "./MedicationOrderEntry";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
// What the form passes to the private draft's status line (context/InputRecoveryContext), as each render passes it.
const mockStatus = [];
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: (props) => { mockStatus.push(props); return null; } }));

// The private draft (hooks/useProtectedDraft) as each test sets it: ready or not, and what it restores on opening.
let draft;
beforeEach(() => {
  jest.clearAllMocks();
  mockStatus.length = 0;
  window.history.replaceState({}, "", "/");
  draft = { ready: true, status: "ready", restore: null, preserve: jest.fn().mockResolvedValue(true),
    complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() };
  useProtectedDraft.mockImplementation((options) => {
    const restored = React.useRef(false);
    React.useEffect(() => {
      if (options.enabled && draft.restore && !restored.current) { restored.current = true; options.onRestore(draft.restore); }
    });
    return draft;
  });
});

// The server's rule as GET /care/order-entry returns it (core/medication_orders.quick_entry).
const PATTERN = "^\\s*\\d+(?:\\.\\d+)?\\s*(?:mg|g|mcg|ml|cc|l|tablet|tablets|tab|tabs|capsule|capsules|cap|caps|scoop|scoops|drop|drops|unit|units|oz)\\s*$";
const ON = { can_order: true, required: ["name", "dosage", "frequency"], dosage_pattern: PATTERN };
const CONFIG = { headers: { "X-Barn-Id": "barn-a" } };

const answer = (value) => api.get.mockImplementation((url) => (url === ORDER_ENTRY
  ? (value instanceof Error ? Promise.reject(value) : Promise.resolve({ data: value }))
  : Promise.reject(new Error(`unexpected ${url}`))));
const notFound = Object.assign(new Error("404"), { response: { status: 404 } });

const mount = (onCreated = jest.fn()) => {
  render(<MedicationOrderEntry horseId="h-1" requestConfig={CONFIG} onCreated={onCreated} />);
  return onCreated;
};
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const openForm = async () => fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));

test.each([["the switch is off", notFound], ["this person may not order", { can_order: false }],
  ["the server can't be asked", new Error("offline")]])("nothing is offered when %s", async (_, value) => {
  answer(value);
  mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(ORDER_ENTRY, { ...CONFIG, params: { horse_id: "h-1" } }));
  expect(screen.queryByRole("button", { name: "New medication order" })).toBeNull();
});

test("an order with only what is required sends nothing filled in for the person", async () => {
  answer(ON);
  api.post.mockResolvedValue({ data: { id: "m-9", name: "Bute" } });
  const onCreated = mount();
  await openForm();
  const save = screen.getByRole("button", { name: "Save order" });
  expect(save).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent(/^$/);   // nothing is said to be missing before the person starts
  type("Medicine", " Bute ");
  type("Dose", "a scoop");
  expect(screen.getByText(/as a number with a unit/)).toBeInTheDocument();
  type("Dose", "1 g");
  expect(save).toBeDisabled();   // how often is still missing
  type("How often", "daily");
  expect(save).toBeEnabled();
  await act(async () => { fireEvent.click(save); });
  expect(api.post).toHaveBeenCalledWith("/medications", {
    horse_id: "h-1", name: "Bute", dosage: "1 g", frequency: "daily", route: null, times: [],
  }, CONFIG);
  expect(onCreated).toHaveBeenCalledWith({ id: "m-9", name: "Bute" });
  expect(screen.getByText("Bute saved as an order.")).toBeInTheDocument();
});

test("a route and times are sent as typed, and a blank time must be entered or removed", async () => {
  answer(ON);
  api.post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } });
  mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "2 tabs"); type("How often", "twice daily"); type("Route (optional)", " IV ");
  fireEvent.click(screen.getByRole("button", { name: "Add a time" }));
  fireEvent.click(screen.getByRole("button", { name: "Add a time" }));
  expect(screen.getByText("Enter each time, or remove it.")).toBeInTheDocument();
  type("Time 1", "08:00");
  fireEvent.click(screen.getAllByRole("button", { name: "Remove" })[1]);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ route: "IV", times: ["08:00"] }));
});

test("the server's refusal is shown in its own words and nothing is reported saved", async () => {
  answer(ON);
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: "Facility unavailable" } } });
  const onCreated = mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Facility unavailable");
  expect(onCreated).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Save order" })).toBeEnabled();   // the person can try again
  type("How often", "twice daily");
  expect(screen.queryByRole("alert")).toBeNull();   // an old refusal doesn't stand beside what is typed next
});

test("a second press while saving makes no second order", async () => {
  answer(ON);
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
  const save = screen.getByRole("button", { name: "Save order" });
  fireEvent.click(save);
  fireEvent.click(save);
  await act(async () => { finish({ data: { id: "m-2", name: "Bute" } }); });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("adding a time before typing anything still says what is missing", async () => {
  answer(ON);
  mount();
  await openForm();
  fireEvent.click(screen.getByRole("button", { name: "Add a time" }));
  expect(screen.getByRole("status")).toHaveTextContent("Enter the medicine.");
});

test("with the switch off the form keeps no draft and sends no request id", async () => {
  answer(ON);
  api.post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } });
  mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(useProtectedDraft).toHaveBeenCalledWith(expect.objectContaining({ adapter: ORDER_DRAFT, subjectId: "h-1", enabled: false }));
  expect(draft.preserve).not.toHaveBeenCalled();
  expect(draft.complete).not.toHaveBeenCalled();
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("request_id");
});

// FF-10-R010 PR 1: with CARE_ORDER_OPERATIONS_ENABLED the probe says operations, and every save carries a request id
// kept in the private draft first, so a retry (or a reload) sends the same order and the server makes it once.
const OPS = { ...ON, operations: true };
const RID = "8c1f6a2e-4b7d-4e0a-9c3b-2d5e6f7a8b9c";
const BODY = { name: "Bute", dosage: "1 g", frequency: "daily", route: null, times: [] };
const PENDING = { state: "unknown", request_id: RID, body: BODY };
const offline = Object.assign(new Error("Network Error"), { response: undefined });
const fill = () => { type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily"); };
const press = async () => act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
const ids = (...values) => {
  const queue = [...values];
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => queue.shift() } });
};

test("a save keeps the order privately first, then sends it with its request id, and clears the draft once saved", async () => {
  answer(OPS);
  ids(RID);
  const order = [];
  draft.preserve.mockImplementation(async () => { order.push("preserve"); return true; });
  api.post.mockImplementation(async () => { order.push("post"); return { data: { id: "m-1", name: "Bute" } }; });
  draft.complete.mockImplementation(async () => { order.push("complete"); return true; });
  const onCreated = mount();
  await openForm();
  expect(useProtectedDraft).toHaveBeenCalledWith(expect.objectContaining({ adapter: ORDER_DRAFT, subjectId: "h-1", enabled: true }));
  fill();
  await press();
  expect(draft.preserve).toHaveBeenCalledWith({ form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: PENDING }, { accountAcknowledgement: true });   // on the account, not only this device: kept across devices
  expect(api.post).toHaveBeenCalledWith("/medications", { horse_id: "h-1", ...BODY, request_id: RID }, CONFIG);
  expect(order).toEqual(["preserve", "post", "complete"]);
  expect(onCreated).toHaveBeenCalledWith({ id: "m-1", name: "Bute" });
  expect(screen.getByText("Bute saved as an order.")).toBeInTheDocument();
});

test("an unconfirmed save is sent again exactly as it was, with the same request id", async () => {
  answer(OPS);
  ids(RID, "never-used-0002");
  api.post.mockRejectedValueOnce(offline).mockResolvedValueOnce({ data: { id: "m-1", name: "Bute" } });
  const onCreated = mount();
  await openForm();
  fill();
  await press();
  expect(screen.getByRole("alert")).toHaveTextContent("This order's save wasn't confirmed. Save it again to send the same order; it won't be made twice.");
  expect(screen.getByLabelText("Medicine")).toBeDisabled();   // the order waiting to be confirmed is the one sent again
  expect(onCreated).not.toHaveBeenCalled();
  await press();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
  expect(draft.preserve).toHaveBeenCalledTimes(1);
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(onCreated).toHaveBeenCalledWith({ id: "m-1", name: "Bute" });
});

test("a draft restored with an unconfirmed save sends exactly that save", async () => {
  answer(OPS);
  ids("never-used-0001");
  draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: { ...PENDING, body: { ...BODY, times: ["08:00"] } } };
  api.post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } });
  mount();
  await openForm();
  expect(screen.getByLabelText("Medicine")).toHaveValue("Bute");
  expect(screen.getByRole("alert")).toHaveTextContent("wasn't confirmed");
  await press();
  expect(api.post).toHaveBeenCalledWith("/medications", { horse_id: "h-1", ...BODY, times: ["08:00"], request_id: RID }, CONFIG);
  expect(draft.preserve).not.toHaveBeenCalled();
});

test("a draft restored without a save fills the form and sends nothing by itself", async () => {
  answer(OPS);
  draft.restore = { form: { name: "Bute", dosage: "2 g", frequency: "twice daily", route: "IV", times: ["08:00", ""] }, submission: null };
  mount();
  await openForm();
  expect(screen.getByLabelText("Dose")).toHaveValue("2 g");
  expect(screen.getByLabelText("Route (optional)")).toHaveValue("IV");
  expect(screen.getByLabelText("Time 1")).toHaveValue("08:00");
  expect(screen.getByLabelText("Medicine")).toBeEnabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused first save was never made: its pending state is cleared and the next save is a new request", async () => {
  answer(OPS);
  ids(RID, "second-request-0002");
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Facility unavailable" } } })
    .mockResolvedValueOnce({ data: { id: "m-1", name: "Bute" } });
  mount();
  await openForm();
  fill();
  await press();
  expect(screen.getByRole("alert")).toHaveTextContent("Facility unavailable");
  expect(screen.getByLabelText("Medicine")).toBeEnabled();
  type("Dose", "2 g");
  await press();
  expect(draft.preserve).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1]).toEqual({ horse_id: "h-1", ...BODY, dosage: "2 g", request_id: "second-request-0002" });
});

test.each([[404, "Horse not found"], [409, "Conflict"], [409, { code: "some_other_conflict", message: "Try again later" }]])(
  "a refused retry keeps the unconfirmed save: it may have been made before (%s)", async (status, detail) => {
    answer(OPS);
    draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] }, submission: PENDING };
    api.post.mockRejectedValue({ response: { status, data: { detail } } });
    const onCreated = mount();
    await openForm();
    await press();
    expect(screen.getByRole("alert")).toHaveTextContent(typeof detail === "string" ? detail : detail.message);
    expect(screen.getByLabelText("Medicine")).toBeDisabled();
    expect(draft.complete).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
  });

// The server's coded answers to a save under a request id that already made an order (core/medication_orders
// _existing_for_request): the save the draft kept is settled, so it is never sent again.
const REUSED = "This save had already made an order, so nothing new was saved. Check the medication list before entering it again.";
const coded = (code) => ({ response: { status: 409, data: { detail: { code, message: "The server's own words" } } } });

test.each([["medication_request_reused", REUSED]])(
  "a retry the server says already made an order (%s) is settled: the draft is cleared, the form closes and says why",
  async (code, notice) => {
    answer(OPS);
    draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] }, submission: PENDING };
    draft.complete.mockImplementation(async () => { draft.restore = null; return true; });
    api.post.mockRejectedValue(coded(code));
    const onCreated = mount();
    await openForm();
    await press();
    expect(draft.complete).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("med-order-form")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(notice);
    expect(onCreated).not.toHaveBeenCalled();
    ids("fresh-request-0002");
    await openForm();   // a new order starts afresh, with a new request
    expect(screen.queryByText(notice)).toBeNull();
    expect(screen.getByLabelText("Medicine")).toBeEnabled();
    fill();
    api.post.mockResolvedValueOnce({ data: { id: "m-2", name: "Bute" } });
    await press();
    expect(api.post.mock.calls[1][1]).toEqual({ horse_id: "h-1", ...BODY, request_id: "fresh-request-0002" });
  });

test("a save the leave dialog sends that the server says already made an order is done: the person may leave", async () => {
  answer(OPS);
  draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] }, submission: PENDING };
  api.post.mockRejectedValue(coded("medication_request_reused"));
  mount();
  await openForm();
  // The leave dialog saves through the form's own onSubmit (InputRecoveryContext) and leaves only on true.
  const { onSubmit } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  let settled;
  await act(async () => { settled = await onSubmit(); });
  expect(settled).toBe(true);
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("status")).toHaveTextContent(REUSED);
});

test("a first save the server says already made an order is settled too, and never sent again", async () => {
  answer(OPS);
  ids(RID);
  api.post.mockRejectedValue(coded("medication_request_reused"));
  mount();
  await openForm();
  fill();
  await press();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("status")).toHaveTextContent(REUSED);
});

test("a coded 409 without a pending save (the switch off) is shown as a refusal and nothing is settled", async () => {
  answer(ON);
  api.post.mockRejectedValue(coded("medication_request_reused"));
  mount();
  await openForm();
  fill();
  await press();
  expect(screen.getByRole("alert")).toHaveTextContent("The server's own words");
  expect(screen.getByTestId("med-order-form")).toBeInTheDocument();
  expect(draft.complete).not.toHaveBeenCalled();
});

test("a first save the server failed (5xx) keeps the unconfirmed save, and the next save sends it again", async () => {
  answer(OPS);
  ids(RID, "never-used-0002");
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: "Medication orders can't be saved right now. Nothing was saved; try again shortly." } } })
    .mockResolvedValueOnce({ data: { id: "m-1", name: "Bute" } });
  const onCreated = mount();
  await openForm();
  fill();
  await press();
  expect(screen.getByRole("alert")).toHaveTextContent("try again shortly");
  expect(screen.getByLabelText("Medicine")).toBeDisabled();
  expect(draft.complete).not.toHaveBeenCalled();
  await press();
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
  expect(draft.preserve).toHaveBeenCalledTimes(1);
  expect(onCreated).toHaveBeenCalledWith({ id: "m-1", name: "Bute" });
});

test("a refusal with a coded detail is shown in the server's words", async () => {
  answer(OPS);
  ids(RID);
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: { code: "barn_read_only", message: "This barn is read-only" } } } });
  mount();
  await openForm();
  fill();
  await press();
  expect(screen.getByRole("alert")).toHaveTextContent("This barn is read-only");
  expect(screen.getByLabelText("Medicine")).toBeEnabled();   // refused outright, so never made
});

test("an order sent again replaces the one the list already holds instead of listing it twice", () => {
  const listed = [{ id: "m-1", name: "Bute", dosage: "1 g" }, { id: "m-2", name: "Banamine" }];
  expect(withOrder(listed, { id: "m-1", name: "Bute", dosage: "1 g" })).toEqual([{ id: "m-1", name: "Bute", dosage: "1 g" }, { id: "m-2", name: "Banamine" }]);
  expect(withOrder(listed, { id: "m-3", name: "Omeprazole" }).map((o) => o.id)).toEqual(["m-3", "m-1", "m-2"]);
  expect(withOrder(null, { id: "m-3" })).toEqual([{ id: "m-3" }]);
});

test("nothing is sent while the private draft isn't ready", async () => {
  answer(OPS);
  draft.ready = false;
  draft.status = "unavailable";
  mount();
  await openForm();
  fill();
  expect(screen.getByRole("button", { name: "Save order" })).toBeDisabled();
  await press();
  expect(api.post).not.toHaveBeenCalled();
  expect(draft.preserve).not.toHaveBeenCalled();
});

test("if the order can't be kept privately first, nothing is sent", async () => {
  answer(OPS);
  ids(RID);
  draft.preserve.mockRejectedValue(new Error("Private recovery is unavailable. Keep this page open; the action has not been submitted."));
  mount();
  await openForm();
  fill();
  await press();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Nothing was sent");
  expect(screen.getByLabelText("Medicine")).toBeEnabled();
});

test("a save asked for again while the first is being kept makes no second request", async () => {
  answer(OPS);
  ids(RID, "never-used-0002");
  let kept;
  draft.preserve.mockImplementation(() => new Promise((resolve) => { kept = resolve; }));
  api.post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } });
  mount();
  await openForm();
  fill();
  fireEvent.click(screen.getByRole("button", { name: "Save order" }));
  // The leave dialog saves through the form's own onSubmit (InputRecoveryContext), not the button, which is disabled.
  const { onSubmit } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  let again;
  await act(async () => { again = onSubmit(); });
  await act(async () => { kept(true); });
  expect(await again).toBe(false);
  expect(draft.preserve).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a link from Private drafts opens the form where the draft is kept", async () => {
  answer(OPS);
  window.history.replaceState({}, "", "/horses/h-1?tab=medications&careDraft=medication_order");
  mount();
  expect(await screen.findByTestId("med-order-form")).toBeInTheDocument();
});

test("the link opens nothing while the switch is off", async () => {
  answer(ON);
  window.history.replaceState({}, "", "/horses/h-1?tab=medications&careDraft=medication_order");
  mount();
  expect(await screen.findByRole("button", { name: "New medication order" })).toBeInTheDocument();
  expect(screen.queryByTestId("med-order-form")).toBeNull();
});

// The user's answers of 15 Dec (#1700): a pending save can be given up on, after the person is told it may have been
// made; and a save whose horse has since moved barns offers the copy the move carried, or a new order there.
const STOP_WARNING = "This save may already have been made. If you stop waiting, nothing more is sent for it.";
const STOPPED = "Stopped waiting for that save. It may already have been made: check the medication list before entering it again.";
const MOVED = "This save had already made an order before the horse moved.";
const SECOND_THERE = "The barn it is in now already has the copy the move carried, so saving it again makes a second order there.";
const USED_COPY = "The copy the move carried is in the medication list. Nothing new was saved.";
const moved = (copy) => ({ response: { status: 409, data: { detail: {
  code: "medication_request_other_barn", message: "The server's own words", moved_copy: copy } } } });
const pendingDraft = () => {
  draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] }, submission: PENDING };
  draft.complete.mockImplementation(async () => { draft.restore = null; return true; });
};
const click = async (name) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });

test("a retry the server refuses outright can be given up on, once the person is told it may have been made", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "Horse not found" } } });
  const onCreated = mount();
  await openForm();
  await press();
  expect(screen.getByLabelText("Medicine")).toBeDisabled();
  await click("Stop waiting for this save");
  expect(screen.getByText(STOP_WARNING)).toBeInTheDocument();
  await click("Keep waiting");
  expect(screen.queryByText(STOP_WARNING)).toBeNull();
  expect(screen.getByLabelText("Medicine")).toBeDisabled();
  expect(draft.complete).not.toHaveBeenCalled();
  await click("Stop waiting for this save");
  await click("Stop waiting");
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(STOPPED);
  expect(api.post).toHaveBeenCalledTimes(1);   // nothing more is sent for it
  expect(onCreated).not.toHaveBeenCalled();
  ids("fresh-request-0002");
  await openForm();
  expect(screen.getByLabelText("Medicine")).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Stop waiting for this save" })).toBeNull();
});

test("an unconfirmed save can be given up on too, and a form with nothing pending offers no such button", async () => {
  answer(OPS);
  ids(RID);
  api.post.mockRejectedValue(offline);
  mount();
  await openForm();
  expect(screen.queryByRole("button", { name: "Stop waiting for this save" })).toBeNull();
  fill();
  await press();
  expect(screen.getByRole("button", { name: "Stop waiting for this save" })).toBeInTheDocument();
});

// The lead on #2056 (7752235138): someone who has lost the horse is never stuck. The form closes whatever this device's
// cleanup answers; the stop notice already says the save may have been made.
test.each([
  ["answers false", () => draft.complete.mockResolvedValue(false)],   // useProtectedDraft's answer when its cleanup failed
  ["throws", () => draft.complete.mockRejectedValue(new Error("cleanup"))],
])("Stop waiting closes the form even when this device's cleanup %s", async (_, cleanup) => {
  answer(OPS);
  pendingDraft();
  cleanup();
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "Horse not found" } } });
  mount();
  await openForm();
  await press();
  await click("Stop waiting for this save");
  await click("Stop waiting");
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(STOPPED);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a retry whose horse moved, with a copy in its new barn, offers the copy or a second order there", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue(moved(true));
  const onCreated = mount();
  await openForm();
  await press();
  expect(screen.getByText(MOVED)).toBeInTheDocument();
  expect(screen.getByText(SECOND_THERE)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save it again in its current barn" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop waiting for this save" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save order" })).toBeDisabled();   // sending the same save again changes nothing
  expect(screen.queryByText(/wasn't confirmed/)).toBeNull();   // its outcome is known: it was made, before the move
  expect(draft.complete).not.toHaveBeenCalled();
  await click("Use the copy in its current barn");
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(USED_COPY);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(onCreated).not.toHaveBeenCalled();
});

test("saving it again in the new barn keeps a new request first, then sends the same order under it", async () => {
  answer(OPS);
  pendingDraft();
  ids("second-request-0002");
  api.post.mockRejectedValueOnce(moved(true)).mockResolvedValueOnce({ data: { id: "m-2", name: "Bute" } });
  const onCreated = mount();
  await openForm();
  await press();
  await click("Save it again in its current barn");
  const renewed = { state: "unknown", request_id: "second-request-0002", body: BODY };
  expect(draft.preserve).toHaveBeenCalledWith({ form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: renewed }, { accountAcknowledgement: true });
  expect(api.post.mock.calls[1][1]).toEqual({ horse_id: "h-1", ...BODY, request_id: "second-request-0002" });
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(onCreated).toHaveBeenCalledWith({ id: "m-2", name: "Bute" });
  expect(screen.getByText("Bute saved as an order.")).toBeInTheDocument();
});

test("a retry whose horse moved with no copy in its new barn offers only to save it there", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue(moved(false));
  mount();
  await openForm();
  await press();
  expect(screen.getByText(MOVED)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Use the copy in its current barn" })).toBeNull();
  expect(screen.queryByText(SECOND_THERE)).toBeNull();
  expect(screen.getByRole("button", { name: "Save it in its current barn" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop waiting for this save" })).toBeInTheDocument();
});

test("the leave dialog's save of a moved horse's order waits for the person's choice", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue(moved(true));
  mount();
  await openForm();
  const { onSubmit } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  let settled;
  await act(async () => { settled = await onSubmit(); });
  expect(settled).toBe(false);
  expect(draft.complete).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Use the copy in its current barn" })).toBeInTheDocument();
});

test("a new save in the new barn that the server refuses outright was never made: nothing is left waiting", async () => {
  answer(OPS);
  pendingDraft();
  ids("second-request-0002");
  api.post.mockRejectedValueOnce(moved(true))
    .mockRejectedValueOnce({ response: { status: 403, data: { detail: "Facility unavailable" } } });
  mount();
  await openForm();
  await press();
  await click("Save it again in its current barn");
  expect(screen.getByRole("alert")).toHaveTextContent("Facility unavailable");
  expect(screen.getByLabelText("Medicine")).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Stop waiting for this save" })).toBeNull();
});

// The independent review of 02b80a0b.
test("giving up and using the copy wait until the private draft is ready", async () => {
  answer(OPS);
  pendingDraft();
  // The draft stops being ready (locked by another tab, say) while the save is on its way.
  api.post.mockImplementation(async () => { draft.ready = false; throw moved(true); });
  mount();
  await openForm();
  await press();
  expect(screen.getByRole("button", { name: "Use the copy in its current barn" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Stop waiting for this save" })).toBeDisabled();
});

test("another copy of the draft chosen while the move's choices show puts its own save back, with no choices", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue(moved(true));
  mount();
  await openForm();
  await press();
  expect(screen.getByRole("button", { name: "Use the copy in its current barn" })).toBeInTheDocument();
  const { onRestore } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  await act(async () => { onRestore({ form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: { ...PENDING, request_id: "other-device-0002" } }); });
  expect(screen.queryByRole("button", { name: "Use the copy in its current barn" })).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("wasn't confirmed");
  expect(screen.getByRole("button", { name: "Save order" })).toBeEnabled();
});

test("a draft discarded while the move's choices show leaves an empty form, with no choices", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue(moved(true));
  mount();
  await openForm();
  await press();
  await click("Stop waiting for this save");
  const { onDiscard } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  await act(async () => { onDiscard(); });
  expect(screen.queryByRole("button", { name: "Use the copy in its current barn" })).toBeNull();
  expect(screen.queryByText(STOP_WARNING)).toBeNull();
  expect(screen.getByLabelText("Medicine")).toHaveValue("");
  fill();   // a new order can be saved: nothing of the discarded save's choices holds the form
  expect(screen.getByRole("button", { name: "Save order" })).toBeEnabled();
});

test("a moved answer that doesn't say whether a copy is there offers the copy, with the second-order warning", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "medication_request_other_barn", message: "The server's own words" } } } });   // a backend before moved_copy
  mount();
  await openForm();
  await press();
  expect(screen.getByRole("button", { name: "Use the copy in its current barn" })).toBeInTheDocument();
  expect(screen.getByText(SECOND_THERE)).toBeInTheDocument();
});

// The independent review of ba0ab9b4.
test("a move's answer that lands after another copy of the draft was chosen offers nothing for that copy", async () => {
  answer(OPS);
  pendingDraft();
  let land;
  api.post.mockImplementation(() => new Promise((_resolve, reject) => { land = reject; }));
  mount();
  await openForm();
  await press();
  const { onRestore } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  await act(async () => { onRestore({ form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: { ...PENDING, request_id: "other-device-0002" } }); });
  await act(async () => { land(moved(true)); });
  expect(screen.queryByRole("button", { name: "Use the copy in its current barn" })).toBeNull();
  expect(screen.queryByText(MOVED)).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("wasn't confirmed");
});

test("another copy of the draft chosen clears a refusal and a question about stopping that were the old save's", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "Horse not found" } } });
  mount();
  await openForm();
  await press();
  await click("Stop waiting for this save");
  expect(screen.getByText(STOP_WARNING)).toBeInTheDocument();
  const { onRestore } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  await act(async () => { onRestore({ form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: { ...PENDING, request_id: "other-device-0002" } }); });
  expect(screen.queryByText(STOP_WARNING)).toBeNull();
  expect(screen.queryByText("Horse not found")).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("wasn't confirmed");
});

// The independent review of ae8bf6f8: every answer to a save is that save's, not another copy's chosen meanwhile.
test.each([
  ["it was made", (land) => land.resolve({ data: { id: "m-1", name: "Bute" } })],
  ["it was refused outright", (land) => land.reject({ response: { status: 403, data: { detail: "Facility unavailable" } } })],
  ["it had already made an order", (land) => land.reject(coded("medication_request_reused"))],
])("a save's answer that lands after another copy of the draft was chosen (%s) leaves that copy waiting", async (_, settle) => {
  answer(OPS);
  ids(RID);
  let land = {};
  api.post.mockImplementation(() => new Promise((resolve, reject) => { land = { resolve, reject }; }));
  const onCreated = mount();
  await openForm();
  fill();
  await press();
  const { onRestore } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  await act(async () => { onRestore({ form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] },
    submission: { ...PENDING, request_id: "other-device-0002" } }); });
  await act(async () => { settle(land); });
  expect(screen.getByTestId("med-order-form")).toBeInTheDocument();
  expect(screen.getByLabelText("Medicine")).toBeDisabled();   // the copy chosen is still waiting
  expect(screen.getByRole("alert")).toHaveTextContent("wasn't confirmed");
  expect(draft.complete).not.toHaveBeenCalled();
  expect(onCreated).not.toHaveBeenCalled();
  api.post.mockReset();
  api.post.mockResolvedValueOnce({ data: { id: "m-2", name: "Bute" } });
  await press();
  expect(api.post.mock.calls[0][1].request_id).toBe("other-device-0002");   // its own save, under its own request
});

// The lead on #2056 (7752235138), before CARE_ORDER_OPERATIONS_ENABLED goes on: "Stopped waiting" was true on this
// device only. The account is first asked to keep the draft without its save, so another device no longer offers it;
// then the draft is cleared either way. "Use the copy" settles the same way.
const ACCOUNT = "Your account couldn't be updated, so another device may still offer this save.";
// The independent review of the follow-up: the account keeps an empty form, so no device restores this order as new input
// whose Save would make a second order if the first was made.
const KEPT_FORM = { name: "", dosage: "", frequency: "", route: "", times: [] };

test.each([
  ["Stop waiting", { response: { status: 404, data: { detail: "Horse not found" } } }, ["Stop waiting for this save", "Stop waiting"], STOPPED],
  ["Use the copy", moved(true), ["Use the copy in its current barn"], USED_COPY],
])("%s first keeps the draft on the account without its save, then clears it", async (_, refusal, presses, notice) => {
  answer(OPS);
  pendingDraft();
  const order = [];
  draft.preserve.mockImplementation(async (value, options) => { order.push(["preserve", value, options]); return true; });
  draft.complete.mockImplementation(async () => { order.push(["complete"]); draft.restore = null; return true; });
  api.post.mockRejectedValue(refusal);
  mount();
  await openForm();
  await press();
  for (const name of presses) await click(name);
  expect(order).toEqual([["preserve", { form: KEPT_FORM, submission: null }, { accountAcknowledgement: true }], ["complete"]]);
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(notice);
  expect(screen.queryByText(/another device/)).toBeNull();
});

test.each([
  ["Stop waiting", { response: { status: 404, data: { detail: "Horse not found" } } }, ["Stop waiting for this save", "Stop waiting"], STOPPED],
  ["Use the copy", moved(true), ["Use the copy in its current barn"], USED_COPY],
])("%s still closes the form when the account can't be updated, and says another device may offer the save", async (_, refusal, presses, notice) => {
  answer(OPS);
  pendingDraft();
  draft.preserve.mockRejectedValue(new Error("Private account preservation was not confirmed."));
  api.post.mockRejectedValue(refusal);
  mount();
  await openForm();
  await press();
  for (const name of presses) await click(name);
  expect(draft.complete).toHaveBeenCalledTimes(1);   // this device is cleared either way
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(`${notice} ${ACCOUNT}`);
  expect(api.post).toHaveBeenCalledTimes(1);
});

// The lead on #2056: pressing "Stop waiting for this save" removed the button that had the focus, and the question
// wasn't announced. The question takes the focus, and Keep waiting gives it back to the button.
test("the stop question takes the focus, and Keep waiting gives it back to the button", async () => {
  answer(OPS);
  pendingDraft();
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "Horse not found" } } });
  mount();
  await openForm();
  await press();
  screen.getByRole("button", { name: "Stop waiting for this save" }).focus();
  await click("Stop waiting for this save");
  expect(screen.getByText(STOP_WARNING)).toHaveFocus();
  await click("Keep waiting");
  expect(screen.getByRole("button", { name: "Stop waiting for this save" })).toHaveFocus();
});

// CodeRabbit on #2056 (finding 5): after a save or a settled 409, a cleanup this device couldn't finish was hidden when
// the form closed. The outcome stands; the notice says the draft may open again, and that saving it again is safe.
const NOT_CLEARED = "Its private draft couldn't be cleared on this device, so it may open again; saving it again won't make a second order.";
test.each([
  ["it is saved", (post) => post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } }), "Bute saved as an order.", 1],
  ["it had already made an order", (post) => post.mockRejectedValue(coded("medication_request_reused")), REUSED, 0],
])("when this device's cleanup fails after %s, the notice says the draft may open again", async (_, settle, said, created) => {
  answer(OPS);
  ids(RID);
  draft.complete.mockResolvedValue(false);
  settle(api.post);
  const onCreated = mount();
  await openForm();
  fill();
  await press();
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(`${said} ${NOT_CLEARED}`);
  expect(onCreated).toHaveBeenCalledTimes(created);
});

test.each([
  ["it is saved", (post) => post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } }), "Bute saved as an order."],
  ["it had already made an order", (post) => post.mockRejectedValue(coded("medication_request_reused")), REUSED],
])("when this device's cleanup works after %s, the notice says nothing more", async (_, settle, said) => {
  answer(OPS);
  ids(RID);
  settle(api.post);
  mount();
  await openForm();
  fill();
  await press();
  expect(screen.getByRole("status").textContent).toBe(said);
});

// CodeRabbit on #2056 (finding 7): a retained copy chosen while a save was in flight was finished by that save's
// cleanup and lost. No copy can be chosen while a save is in flight.
test("no retained copy can be chosen while a save is in flight", async () => {
  answer(OPS);
  ids(RID);
  let land;
  api.post.mockImplementation(() => new Promise((resolve) => { land = resolve; }));
  mount();
  await openForm();
  expect(mockStatus[mockStatus.length - 1]).toEqual(expect.objectContaining({ recovery: draft, busy: false }));
  fill();
  await press();
  expect(mockStatus[mockStatus.length - 1]).toEqual(expect.objectContaining({ recovery: draft, busy: true }));
  await act(async () => { land({ data: { id: "m-1", name: "Bute" } }); });
});

// CodeRabbit on #2056 (finding 4): a draft's values are the person's own, but a value that isn't text must not break
// the form. It opens with that field empty.
test("a restored draft whose values aren't text opens with those fields empty", async () => {
  answer(OPS);
  draft.restore = { form: { name: { text: "Bute" }, dosage: 5, frequency: "daily", route: null, times: ["08:00", 7] }, submission: null };
  mount();
  await openForm();
  expect(screen.getByLabelText("Medicine")).toHaveValue("");
  expect(screen.getByLabelText("Dose")).toHaveValue("");
  expect(screen.getByLabelText("How often")).toHaveValue("daily");
  expect(screen.getByLabelText("Route (optional)")).toHaveValue("");
  expect(screen.getAllByLabelText(/^Time /).map((input) => input.value)).toEqual(["08:00"]);
});
