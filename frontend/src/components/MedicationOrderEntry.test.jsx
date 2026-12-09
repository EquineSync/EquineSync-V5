import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import MedicationOrderEntry, { ORDER_DRAFT, ORDER_ENTRY } from "./MedicationOrderEntry";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));

// The private draft (hooks/useProtectedDraft) as each test sets it: ready or not, and what it restores on opening.
let draft;
beforeEach(() => {
  jest.clearAllMocks();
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
    submission: PENDING });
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

test.each([[404, "Horse not found"], [409, "This request already made a medication order in another barn"]])(
  "a refused retry keeps the unconfirmed save: it may have been made before (%s)", async (status, detail) => {
    answer(OPS);
    draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [] }, submission: PENDING };
    api.post.mockRejectedValue({ response: { status, data: { detail } } });
    const onCreated = mount();
    await openForm();
    await press();
    expect(screen.getByRole("alert")).toHaveTextContent(detail);
    expect(screen.getByLabelText("Medicine")).toBeDisabled();
    expect(draft.complete).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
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
