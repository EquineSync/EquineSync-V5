import React, { useEffect } from "react";
import { UNSAFE_NavigationContext } from "react-router-dom";
import { fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import { InputRecoveryProvider, RecoveryStatus, useInputRecovery } from "./InputRecoveryContext";

let entry, leave;
function Form() {
  const recovery = useInputRecovery();
  useEffect(() => recovery.register("test", entry), [recovery]);
  return <button onClick={() => recovery.requestLeave(leave).catch(() => {})}>Leave</button>;
}
const mount = () => render(<InputRecoveryProvider><Form /></InputRecoveryProvider>);

test.each(["account", "ready"])("saved-copy review stays neutral for %s private state", (status) => {
  const chooseConflict = jest.fn();
  render(<RecoveryStatus recovery={{ status, ready: true, restored: true, retainedCopies: true,
    conflicts: [{ id: "retained", label: "Saved private copy on this device", value: { form: { body: "Recorded or unfinished input", attachment_ids: [] } } }], chooseConflict }} />);
  expect(screen.getByText(/Saved input restored/)).toBeVisible();
  expect(screen.getByText(/Review a saved copy\./)).toHaveTextContent("no official record changes");
  expect(screen.queryByText(/Unfinished work restored|continue editing/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" }));
  expect(chooseConflict).toHaveBeenCalledWith("retained");
});

// FF-10-R010 (CodeRabbit on #2056): a form whose save is in flight offers no retained copy to choose, since that
// save's cleanup would finish the copy chosen.
test("while its form is busy, no retained copy can be reviewed or chosen", () => {
  const chooseConflict = jest.fn(), loadConflicts = jest.fn();
  const recovery = { status: "account", ready: true, restored: true, retainedCopies: true, loadConflicts, chooseConflict,
    conflicts: [{ id: "retained", label: "Saved private copy on this device", value: { form: { body: "Unfinished input" } } }] };
  const { rerender } = render(<RecoveryStatus recovery={recovery} busy />);
  expect(screen.getByRole("button", { name: "Review retained copies" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Continue with this copy" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" }));
  expect(chooseConflict).not.toHaveBeenCalled();
  rerender(<RecoveryStatus recovery={recovery} />);
  expect(screen.getByRole("button", { name: "Review retained copies" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" }));
  expect(chooseConflict).toHaveBeenCalledWith("retained");
});

test("read-only saved input keeps private-save protection without an available submit", async () => {
  entry.canSubmit = () => false;
  mount(); fireEvent.click(screen.getByText("Leave"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Keep your input");
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Submit changes" }));
  expect(entry.submit).not.toHaveBeenCalled(); expect(leave).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(leave).toHaveBeenCalledTimes(1));
  expect(entry.flush).toHaveBeenCalledTimes(1); expect(entry.discard).not.toHaveBeenCalled();
});

test("submit rechecks current availability at the click and retains the open guard", async () => {
  let available = true; entry.canSubmit = () => available;
  mount(); fireEvent.click(screen.getByText("Leave"));
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeEnabled();
  available = false; // A context cut can precede its next visible render.
  fireEvent.click(screen.getByRole("button", { name: "Submit changes" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("not available in the current context");
  expect(entry.submit).not.toHaveBeenCalled(); expect(leave).not.toHaveBeenCalled();
  expect(screen.getByRole("alertdialog")).toBeInTheDocument();
});

test("a changed submission context after its await cannot finish leaving", async () => {
  let available = true, resolve;
  entry.canSubmit = () => available;
  entry.submit.mockImplementation(() => new Promise(done => { resolve = done; }));
  mount(); fireEvent.click(screen.getByText("Leave"));
  fireEvent.click(screen.getByRole("button", { name: "Submit changes" }));
  expect(entry.submit).toHaveBeenCalledTimes(1);
  available = false;
  await act(async () => resolve(true));
  expect(await screen.findByRole("alert")).toHaveTextContent("not available in the current context");
  expect(leave).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
});
beforeEach(() => { entry = { label: "Draft", dirty: () => true, flush: jest.fn(async () => true), discard: jest.fn(async () => true), submit: jest.fn(async () => true) }; leave = jest.fn(async () => true); });
test.each([["Save draft", "flush"], ["Submit changes", "submit"], ["Delete draft", "discard"]])("%s awaits its owning action before leaving", async (label, method) => {
  let resolve; entry[method].mockImplementation(() => new Promise((done) => { resolve = done; }));
  mount(); fireEvent.click(screen.getByText("Leave")); fireEvent.click(screen.getByText(label));
  expect(leave).not.toHaveBeenCalled();
  await act(async () => resolve(true));
  await waitFor(() => expect(leave).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});
test("storage failure keeps the dialog and all input on screen", async () => {
  entry.flush.mockRejectedValue(new Error("Device storage is full"));
  mount(); fireEvent.click(screen.getByText("Leave")); fireEvent.click(screen.getByText("Save draft"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Device storage is full");
  expect(leave).not.toHaveBeenCalled();
});
test("owner validation refusal does not navigate or discard", async () => {
  entry.submit.mockResolvedValue(false); mount(); fireEvent.click(screen.getByText("Leave")); fireEvent.click(screen.getByText("Submit changes"));
  expect(await screen.findByRole("alert")).toHaveTextContent("required validation");
  expect(leave).not.toHaveBeenCalled(); expect(entry.discard).not.toHaveBeenCalled();
});
test("Escape stays and restores the original focus", async () => {
  mount(); const button = screen.getByText("Leave"); button.focus(); fireEvent.click(button);
  expect(screen.getByText("Save draft")).toHaveFocus();
  fireEvent.keyDown(screen.getByRole("alertdialog"), { key: "Escape" });
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument(); expect(button).toHaveFocus();
  expect(leave).not.toHaveBeenCalled();
});

test("an asynchronous context-change failure remains visible and does not finish leaving", async () => {
  let reject; leave.mockImplementation(() => new Promise((_resolve, fail) => { reject = fail; }));
  mount(); fireEvent.click(screen.getByText("Leave")); fireEvent.click(screen.getByText("Save draft"));
  await waitFor(() => expect(leave).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  await act(async () => reject(new Error("Context change could not be completed")));
  expect(await screen.findByRole("alert")).toHaveTextContent("Context change could not be completed");
  fireEvent.click(screen.getByText("Stay")); expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

test.each(["browser Back", "programmatic go"])("%s uses one indexed popstate guard and preserves Stay", async (kind) => {
  const navigation = { navigator: { push: jest.fn(), replace: jest.fn(), go: jest.fn() } };
  const originalGo = navigation.navigator.go;
  const historyGo = jest.spyOn(window.history, "go").mockImplementation(() => {});
  const observer = jest.fn(); window.addEventListener("popstate", observer);
  window.history.replaceState({ idx: 2 }, "", "/current");
  const view = render(<UNSAFE_NavigationContext.Provider value={navigation}><InputRecoveryProvider><Form /></InputRecoveryProvider></UNSAFE_NavigationContext.Provider>);
  const pop = (idx) => { window.history.replaceState({ idx }, "", idx === 2 ? "/current" : "/previous"); window.dispatchEvent(new PopStateEvent("popstate", { state: { idx } })); };
  if (kind === "programmatic go") {
    navigation.navigator.go(-1);
    expect(originalGo).toHaveBeenCalledWith(-1);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  }
  act(() => pop(1)); expect(historyGo).toHaveBeenCalledWith(1); expect(observer).not.toHaveBeenCalled();
  act(() => pop(2)); expect(screen.getByRole("alertdialog")).toBeInTheDocument(); expect(observer).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Stay")); expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(window.history.state.idx).toBe(2);
  act(() => pop(1)); act(() => pop(2)); fireEvent.click(screen.getByText("Save draft"));
  await waitFor(() => expect(historyGo).toHaveBeenLastCalledWith(-1));
  act(() => pop(1));
  expect(observer).toHaveBeenCalledTimes(1); expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(entry.flush).toHaveBeenCalledTimes(1); expect(entry.submit).not.toHaveBeenCalled();
  view.unmount(); window.removeEventListener("popstate", observer); historyGo.mockRestore(); window.history.replaceState({}, "", "/");
});


test("clean synchronous navigation supports the same promise contract as guarded navigation", () => {
  entry.dirty = () => false;
  leave = jest.fn(() => undefined);
  mount();
  fireEvent.click(screen.getByText("Leave"));
  expect(leave).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

test("clean synchronous navigation failures reach the caller rejection handler", async () => {
  entry.dirty = () => false;
  leave = jest.fn(() => { throw new Error("Context unavailable"); });
  mount();
  fireEvent.click(screen.getByText("Leave"));
  await act(async () => {});
  expect(leave).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

let localEntry, nestedLeave;
function LocalForm() {
  const recovery = useInputRecovery();
  useEffect(() => recovery.register("local", localEntry), [recovery]);
  return <button onClick={() => recovery.requestLeave(
    nestedLeave ? () => recovery.requestLeave(nestedLeave) : leave, "local",
  ).catch(() => {})}>Close local</button>;
}
const mountLocal = () => render(<InputRecoveryProvider><Form /><LocalForm /></InputRecoveryProvider>);
test("a local decision does not adopt another editor that becomes dirty while saving", async () => {
  let resolve; let parentDirty = false;
  entry.dirty = () => parentDirty;
  nestedLeave = null;
  localEntry = { ...entry, label: "Local editor", dirty: () => true, flush: jest.fn(() => new Promise(done => { resolve = done; })) };
  mountLocal(); fireEvent.click(screen.getByText("Close local")); fireEvent.click(screen.getByText("Save draft"));
  parentDirty = true;
  await act(async () => resolve(true));
  expect(entry.flush).not.toHaveBeenCalled(); expect(leave).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("Leave"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Draft");
});
test("a local continuation cannot bypass the remaining editor's global navigation guard", async () => {
  nestedLeave = jest.fn(async () => true);
  localEntry = { ...entry, label: "Local editor", flush: jest.fn(async () => true) };
  mountLocal(); fireEvent.click(screen.getByText("Close local")); fireEvent.click(screen.getByText("Save draft"));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  expect(nestedLeave).not.toHaveBeenCalled(); expect(entry.flush).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Leave"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Draft");
});
