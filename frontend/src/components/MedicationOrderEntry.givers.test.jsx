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
