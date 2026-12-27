import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import MedicationOrderEntry, { ORDER_ENTRY } from "./MedicationOrderEntry";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

// C54 and C56 (3 Nov 2026): the order form offers who may give it, from the people the server lists
// (core/medication_givers.offered, while CARE_ORDER_GIVERS_ENABLED is on), and nobody is ticked for the person.
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));

let draft;
beforeEach(() => {
  jest.clearAllMocks();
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

const PATTERN = "^\\s*\\d+(?:\\.\\d+)?\\s*(?:mg|g|ml)\\s*$";
const POOL = [{ id: "u-sam", name: "Sam", role: "Groom" }, { id: "u-kim", name: "Kim", role: null },
  { id: "u-anon", name: null, role: "Barn Manager" }];
const ON = { can_order: true, required: ["name", "dosage", "frequency"], dosage_pattern: PATTERN };
const answer = (value) => api.get.mockImplementation((url) => (url === ORDER_ENTRY ? Promise.resolve({ data: value })
  : Promise.reject(new Error(`unexpected ${url}`))));
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const openAndFill = async () => {
  render(<MedicationOrderEntry horseId="h-1" requestConfig={{}} onCreated={jest.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
};
const save = async () => { await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); }); };

test("the people listed are offered with nobody ticked, and an order naming no one sends no givers", async () => {
  answer({ ...ON, givers: POOL });
  api.post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } });
  await openAndFill();
  const group = screen.getByRole("group", { name: "Who may give it (optional)" });
  expect(group).toBeInTheDocument();
  for (const name of ["Sam, Groom", "Kim", "No name on file, Barn Manager"]) {
    expect(screen.getByRole("checkbox", { name })).not.toBeChecked();
  }
  await save();
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("givers");
});

test("the people ticked are sent as who may give it", async () => {
  answer({ ...ON, givers: POOL });
  api.post.mockResolvedValue({ data: { id: "m-2", name: "Bute" } });
  await openAndFill();
  fireEvent.click(screen.getByRole("checkbox", { name: "Kim" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Sam, Groom" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Sam, Groom" }));   // ticked, then unticked
  fireEvent.click(screen.getByRole("checkbox", { name: "No name on file, Barn Manager" }));
  await save();
  expect(api.post.mock.calls[0][1].givers).toEqual(["u-kim", "u-anon"]);
});

test("with no one listed (the switch off) nothing is offered and nothing is sent", async () => {
  answer(ON);
  api.post.mockResolvedValue({ data: { id: "m-3", name: "Bute" } });
  await openAndFill();
  expect(screen.queryByRole("group", { name: "Who may give it (optional)" })).toBeNull();
  await save();
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("givers");
});

test("a kept draft keeps its choices, and someone no longer listed is not sent", async () => {
  answer({ ...ON, operations: true, givers: POOL });
  draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [],
    givers: ["u-sam", "u-gone"] }, submission: null };
  api.post.mockResolvedValue({ data: { id: "m-4", name: "Bute" } });
  render(<MedicationOrderEntry horseId="h-1" requestConfig={{}} onCreated={jest.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));
  expect(await screen.findByRole("checkbox", { name: "Sam, Groom" })).toBeChecked();
  await save();
  const sent = api.post.mock.calls[0][1];
  expect(sent.givers).toEqual(["u-sam"]);
  expect(draft.preserve.mock.calls[0][0].form.givers).toEqual(["u-sam", "u-gone"]);   // the draft keeps what was chosen
});

// A save waiting to be confirmed (FF-10-R010), kept with the people it names.
const RID = "8c1f6a2e-4b7d-4e0a-9c3b-2d5e6f7a8b9c";
const BODY = { name: "Bute", dosage: "1 g", frequency: "daily", route: null, times: [] };
const waitingWith = (names) => {
  draft.restore = { form: { name: "Bute", dosage: "1 g", frequency: "daily", route: "", times: [], givers: names },
    submission: { state: "unknown", request_id: RID, body: { ...BODY, givers: names } } };
};
const press = (name) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
const openWaiting = async () => {
  render(<MedicationOrderEntry horseId="h-1" requestConfig={{}} onCreated={jest.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));
  await screen.findByRole("checkbox", { name: "Sam, Groom" });
};

test("a waiting save refused for who it names was never made, so it is let go and can be changed", async () => {
  answer({ ...ON, operations: true, givers: POOL });
  waitingWith(["u-sam"]);
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: {
    code: "medication_givers_not_listed", message: "Choose who may give it from the people listed for this horse." } } } });
  await openWaiting();
  expect(screen.getByLabelText("Medicine")).toBeDisabled();   // waiting: the same save is sent again
  await press("Save order");
  expect(api.post.mock.calls[0][1]).toEqual({ horse_id: "h-1", ...BODY, givers: ["u-sam"], request_id: RID });
  expect(screen.getByRole("alert")).toHaveTextContent("Choose who may give it from the people listed for this horse.");
  expect(screen.getByLabelText("Medicine")).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Stop waiting for this save" })).toBeNull();
});

test("another refusal of a waiting save keeps it waiting, as it may have been made", async () => {
  answer({ ...ON, operations: true, givers: POOL });
  waitingWith(["u-sam"]);
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "Medication dosage is not valid" } } });
  await openWaiting();
  await press("Save order");
  expect(screen.getByLabelText("Medicine")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Stop waiting for this save" })).toBeInTheDocument();
});

test("saving a moved horse's order again names only the people listed here", async () => {
  answer({ ...ON, operations: true, givers: POOL });
  waitingWith(["u-sam", "u-old-barn"]);
  draft.complete.mockImplementation(async () => { draft.restore = null; return true; });
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => "second-request-0002" } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "medication_request_other_barn", message: "The server's own words", moved_copy: false } } } })
    .mockResolvedValueOnce({ data: { id: "m-5", name: "Bute" } });
  await openWaiting();
  await press("Save order");
  await press("Save it in its current barn");
  expect(api.post.mock.calls[1][1]).toEqual({ horse_id: "h-1", ...BODY, givers: ["u-sam"], request_id: "second-request-0002" });
});

test("with nobody listed the draft keeps no givers", async () => {
  answer({ ...ON, operations: true });
  api.post.mockResolvedValue({ data: { id: "m-6", name: "Bute" } });
  await openAndFill();
  await save();
  expect(draft.preserve.mock.calls[0][0].form).not.toHaveProperty("givers");   // the draft's shape as before
  expect(draft.preserve.mock.calls[0][0].submission.body).not.toHaveProperty("givers");
});

test("a discarded draft leaves nobody ticked", async () => {
  answer({ ...ON, givers: POOL });
  await openAndFill();
  fireEvent.click(screen.getByRole("checkbox", { name: "Kim" }));
  expect(screen.getByRole("checkbox", { name: "Kim" })).toBeChecked();
  const { onDiscard } = useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
  act(() => { onDiscard(); });
  expect(screen.getByRole("checkbox", { name: "Kim" })).not.toBeChecked();
});
