import React, { useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import QuickAddSheet from "./QuickAddSheet";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { InputRecoveryProvider } from "../context/InputRecoveryContext";
import { api } from "../lib/api";

const mockSessions = [];
const mockParentSubmit = jest.fn(), mockParentDiscard = jest.fn(), mockLeave = jest.fn();
let mockQuickRestore;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
// Storage/API acknowledgments are simulated; the mounted provider, hook,
// operational context, Quick Add validation and submission are the real modules.
jest.mock("../lib/protectedDraftJournal", () => ({
  recoveryError: (error) => error.message,
  ProtectedDraftSession: class {
    constructor(options) {
      this.options = options;
      this.write = jest.fn(async () => true); this.flush = jest.fn(async () => true);
      this.discard = jest.fn(async () => true); this.complete = jest.fn(async () => true);
      this.mirror = jest.fn(); mockSessions.push(this);
    }
    async open({ adapter }) {
      this.adapter = adapter; this.id = adapter; this.key = {};
      this.options.onState({ status: "ready" });
      if (adapter === "finance_invoice") return { restored: true, value: { text: "Retained invoice amount 125" } };
      return mockQuickRestore ? { restored: true, value: mockQuickRestore } : { restored: false };
    }
    async seal() { this.locked = true; this.key = null; return true; }
  },
}));
const fields = [{ key: "name", label: "Name", required: true }];
function Workspace({ initiallyOpen = true }) {
  const [value, setValue] = useState({ text: "" });
  const [open, setOpen] = useState(initiallyOpen);
  const invoice = useProtectedDraft({ adapter: "finance_invoice", label: "Invoice", value, onRestore: setValue, onSubmit: mockParentSubmit, onDiscard: mockParentDiscard });
  return <>
    <input aria-label="Invoice draft" value={value.text} readOnly />
    <button onClick={() => invoice.guardLeave(mockLeave)}>Navigate away</button>
    <button onClick={() => setValue((v) => ({ ...v, text: `${v.text} (edited)` }))}>Change invoice</button>
    <button onClick={() => setOpen(true)}>Open Quick Add</button>
    <QuickAddSheet open={open} onClose={() => setOpen(false)} title="Quick owner" endpoint="/owners" fields={fields} />
  </>;
}
const session = (adapter) => mockSessions.find(s => s.adapter === adapter);
const mount = async () => {
  render(<InputRecoveryProvider><Workspace /></InputRecoveryProvider>);
  await waitFor(() => expect(screen.getByLabelText("Name")).toBeEnabled());
  expect(screen.getByLabelText("Invoice draft")).toHaveValue("Retained invoice amount 125");
};
const parentUnchanged = () => {
  expect(screen.getByLabelText("Invoice draft")).toHaveValue("Retained invoice amount 125");
  const parent = session("finance_invoice");
  for (const method of ["write", "flush", "discard", "complete"]) expect(parent[method]).not.toHaveBeenCalled();
  expect(mockParentSubmit).not.toHaveBeenCalled(); expect(mockParentDiscard).not.toHaveBeenCalled();
};
beforeEach(() => { jest.clearAllMocks(); mockSessions.length = 0; mockQuickRestore = null; mockParentSubmit.mockResolvedValue(true); api.post.mockResolvedValue({ data: { id: "new-owner" } }); });
test.each(["close", "cancel", "Escape"])("empty Quick Add %s leaves the retained Invoice untouched", async (method) => {
  await mount();
  if (method === "Escape") fireEvent.keyDown(screen.getByTestId("owners-add-sheet"), { key: "Escape" });
  else fireEvent.click(screen.getByTestId(`owners-add-${method}`));
  expect(screen.queryByTestId("owners-add-sheet")).not.toBeInTheDocument();
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  parentUnchanged(); expect(api.post).not.toHaveBeenCalled();
  // The retained invoice, restored and left unchanged, has nothing to lose (the lead on #1700, 7862055514): ordinary
  // navigation goes without asking. Changed this visit, it is protected again.
  fireEvent.click(screen.getByText("Navigate away"));
  await waitFor(() => expect(mockLeave).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Change invoice"));
  fireEvent.click(screen.getByText("Navigate away"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Invoice has input to preserve");
  expect(mockLeave).toHaveBeenCalledTimes(1);
});
test.each([["Save draft", "flush"], ["Delete draft", "discard"], ["Submit changes", "complete"]])("local %s acts only on Quick Add", async (choice, method) => {
  await mount(); fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Quick owner name" } });
  fireEvent.click(screen.getByTestId("owners-add-close"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Quick owner has input to preserve");
  expect(screen.getByRole("alertdialog")).not.toHaveTextContent("Invoice");
  fireEvent.click(screen.getByText(choice));
  await waitFor(() => expect(screen.queryByTestId("owners-add-sheet")).not.toBeInTheDocument());
  expect(session("quick_add_owner")[method]).toHaveBeenCalled(); parentUnchanged();
  expect(api.post).toHaveBeenCalledTimes(choice === "Submit changes" ? 1 : 0);
});
test("local save failure keeps both drafts and never flushes the Invoice", async () => {
  await mount(); fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Keep quick input" } });
  session("quick_add_owner").flush.mockRejectedValue(new Error("Private storage unavailable"));
  fireEvent.click(screen.getByTestId("owners-add-close")); fireEvent.click(screen.getByText("Save draft"));
  expect(await within(screen.getByRole("alertdialog")).findByRole("alert")).toHaveTextContent("Private storage unavailable");
  expect(screen.getByLabelText("Name")).toHaveValue("Keep quick input"); parentUnchanged();
});
test("local submit validation refusal keeps Quick Add and never submits the Invoice", async () => {
  await mount(); fireEvent.change(screen.getByLabelText("Name"), { target: { value: "temporary" } });
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "" } });
  fireEvent.click(screen.getByTestId("owners-add-close")); fireEvent.click(screen.getByText("Submit changes"));
  expect(await within(screen.getByRole("alertdialog")).findByRole("alert")).toHaveTextContent("required validation");
  expect(screen.getByTestId("owners-add-sheet")).toBeInTheDocument(); parentUnchanged(); expect(api.post).not.toHaveBeenCalled();
});
test("an unresolved local submission cannot be deleted or retried through the leave dialog", async () => {
  mockQuickRestore = { form: { name: "Uncertain owner" }, submission: { state: "unknown", request_id: "original-request" } };
  render(<InputRecoveryProvider><Workspace /></InputRecoveryProvider>);
  await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue("Uncertain owner"));
  fireEvent.click(screen.getByTestId("owners-add-close")); fireEvent.click(screen.getByText("Delete draft"));
  expect(await within(screen.getByRole("alertdialog")).findByRole("alert")).toHaveTextContent("unresolved outcome");
  expect(session("quick_add_owner").discard).not.toHaveBeenCalled(); parentUnchanged();
  fireEvent.click(screen.getByText("Submit changes"));
  await waitFor(() => expect(within(screen.getByRole("alertdialog")).getByRole("alert")).toHaveTextContent("required validation"));
  expect(api.post).not.toHaveBeenCalled();
});
test("unscoped navigation still handles both dirty entries", async () => {
  await mount(); fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Quick owner name" } });
  fireEvent.click(screen.getByText("Change invoice"));   // a retained invoice left unchanged would not ask
  fireEvent.click(screen.getByText("Navigate away"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Invoice");
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Quick owner");
  fireEvent.click(screen.getByText("Save draft"));
  await waitFor(() => expect(mockLeave).toHaveBeenCalledTimes(1));
  expect(session("finance_invoice").flush).toHaveBeenCalledTimes(1);
  expect(session("quick_add_owner").flush).toHaveBeenCalledTimes(1);
});

test("deferred close focuses the recovery prompt, then Stay returns to the sheet and Save returns to the opener", async () => {
  render(<InputRecoveryProvider><Workspace initiallyOpen={false} /></InputRecoveryProvider>);
  const opener = screen.getByRole("button", { name: "Open Quick Add" });
  opener.focus();
  fireEvent.click(opener);
  const input = await screen.findByLabelText("Name");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: "Keep this private draft" } });
  const close = screen.getByTestId("owners-add-close");
  close.focus();
  fireEvent.keyDown(close, { key: "Escape" });
  let prompt = await screen.findByRole("alertdialog", { name: "Keep your input" });
  expect(within(prompt).getByRole("button", { name: "Save draft" })).toHaveFocus();
  expect(screen.getByTestId("owners-add-sheet")).not.toHaveAttribute("aria-modal");

  fireEvent.keyDown(within(prompt).getByRole("button", { name: "Save draft" }), { key: "Escape" });
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(close).toHaveFocus();
  expect(screen.getByTestId("owners-add-sheet")).toHaveAttribute("aria-modal", "true");
  expect(input).toHaveValue("Keep this private draft");

  fireEvent.click(close);
  prompt = await screen.findByRole("alertdialog", { name: "Keep your input" });
  fireEvent.click(within(prompt).getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(opener).toHaveFocus());
  expect(screen.queryByRole("dialog", { name: "Quick owner" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("the editing modal rejects background focus and backdrop Stay returns to the sheet", async () => {
  render(<InputRecoveryProvider><Workspace initiallyOpen={false} /></InputRecoveryProvider>);
  const opener = screen.getByRole("button", { name: "Open Quick Add" });
  opener.focus();
  fireEvent.click(opener);
  const input = await screen.findByLabelText("Name");
  await waitFor(() => expect(input).toBeEnabled());
  input.focus();
  screen.getByLabelText("Invoice draft").focus();
  expect(input).toHaveFocus();
  fireEvent.change(input, { target: { value: "Keep this private draft" } });

  input.blur();
  fireEvent.click(screen.getByTestId("owners-add-backdrop"));
  const prompt = await screen.findByRole("alertdialog", { name: "Keep your input" });
  const save = within(prompt).getByRole("button", { name: "Save draft" });
  expect(save).toHaveFocus();
  expect(screen.getByTestId("owners-add-sheet")).toContainElement(prompt);
  fireEvent.click(within(prompt).getByRole("button", { name: "Stay" }));
  expect(screen.getByTestId("owners-add-sheet")).toContainElement(document.activeElement);
  expect(input).toHaveValue("Keep this private draft");
  expect(api.post).not.toHaveBeenCalled();
});
