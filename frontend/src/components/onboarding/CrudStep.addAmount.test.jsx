// FF-05-R002-A2, words approved 27 Dec (card Q29 A8 to A11): Add Amount on a saved meal whose named feed has no
// amount opens a form with only the missing amounts; a saved amount is announced, and a refusal shows its words.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import { api } from "../../lib/api";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import CrudStep from "./CrudStep";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, preserve: jest.fn().mockResolvedValue(true), restore: jest.fn(), error: "", busy: false }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() }, track: jest.fn() }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null, refresh: jest.fn() }) }));
jest.mock("./FormPrimitives", () => ({ Field: ({ label, value, onChange, testid, type }) => <label>{label}<input data-testid={testid} type={type} value={value ?? ""} onChange={e => onChange(e.target.value)} /></label>, Select: ({ label, value, onChange, options, testid }) => <label>{label}<select data-testid={testid} value={value} onChange={e => onChange(e.target.value)}><option value="" />{options.map(o => <option key={o.v} value={o.v}>{o.l}</option>)}</select></label> }));

const SAVED = "Amount saved. It shows on this meal's feed tasks from the next feeding.";
const A11 = "A care instruction manages this meal for at least one horse, so its amount is changed there.";
const STALE = "The setup source changed while saving.";
const MISSING_BOTH = { id: "f1", meal: "morning", hay_type: "Timothy", hay_lbs: null, grain_type: "sweet feed", grain_lbs: 0 };
const form = () => within(screen.getByTestId("feed_templates-amount-form-f1"));
const change = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
let rows;
beforeEach(() => {
  const recovery = { status: "account", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation(() => recovery);
  api.get.mockReset(); api.post.mockReset(); api.put.mockReset(); api.delete.mockReset(); toast.success.mockReset(); toast.error.mockReset();
  rows = [];
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/feed-templates" ? rows : [] }));
});

test("only a meal with a named feed whose amount is not set offers Add Amount", async () => {
  rows = [MISSING_BOTH,
    { id: "f2", meal: "midday", hay_type: "Orchard", hay_lbs: 4, grain_type: null, grain_lbs: null },
    { id: "f3", meal: "evening", hay_type: null, hay_lbs: null, grain_type: null, grain_lbs: null }];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  expect(await screen.findByTestId("feed_templates-add-amount-f1")).toHaveTextContent("Add Amount");
  expect(screen.queryByTestId("feed_templates-add-amount-f2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-add-amount-f3")).not.toBeInTheDocument();
});

test("the form shows only the missing amounts, sends only the ones filled in, and says when they show", async () => {
  rows = [{ ...MISSING_BOTH, grain_lbs: 3 }];
  api.put.mockImplementation(() => { rows = [{ ...MISSING_BOTH, hay_lbs: 5, grain_lbs: 3 }]; return Promise.resolve({ data: { id: "f1" } }); });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  expect(form().getByText("Hay (lbs)")).toBeInTheDocument();
  expect(form().queryByText("Grain (lbs)")).not.toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-amount-grain_lbs")).not.toBeInTheDocument();
  expect(screen.getByTestId("feed_templates-save-amount")).toHaveTextContent("Save Amount");
  expect(screen.getByTestId("feed_templates-cancel-amount")).toHaveTextContent("Cancel");
  expect(screen.getByTestId("feed_templates-save-amount")).toBeDisabled();   // nothing typed yet
  change("feed_templates-amount-hay_lbs", " 5 ");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(SAVED));
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(api.put.mock.calls[0][0]).toBe("/feed-templates/f1/amounts");
  expect(api.put.mock.calls[0][1]).toEqual({ hay_lbs: 5 });
  expect(await screen.findByText("morning · 5 lb Timothy · 3 lb sweet feed")).toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-add-amount-f1")).not.toBeInTheDocument();
});

test("a field left blank is not sent, so that amount stays not set", async () => {
  rows = [MISSING_BOTH];
  api.put.mockResolvedValue({ data: { id: "f1" } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  expect(form().getByText("Hay (lbs)")).toBeInTheDocument();
  expect(form().getByText("Grain (lbs)")).toBeInTheDocument();
  change("feed_templates-amount-grain_lbs", "2.5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0][1]).toEqual({ grain_lbs: 2.5 });
});

test.each([["0", "Hay (lbs) must be more than 0. Leave it blank if you don't know the amount yet."],
           ["-2", "Hay (lbs) must be more than 0. Leave it blank if you don't know the amount yet."],
           ["lots", "Hay (lbs) must be a number"]])(
  "an amount of %s is refused before anything is sent", async (value, words) => {
    rows = [MISSING_BOTH];
    render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
    fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
    change("feed_templates-amount-hay_lbs", value);
    fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(api.put).not.toHaveBeenCalled();
  });

test("a refusal shows the server's words and keeps the form, so the same amount can be saved again", async () => {
  rows = [MISSING_BOTH];
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "care_assignment_held", message: A11 } } } });
  api.put.mockRejectedValueOnce(new Error("Network Error"));   // a transport message is never shown
  api.put.mockResolvedValueOnce({ data: { id: "f1" } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  expect(await screen.findByRole("alert")).toHaveTextContent(A11);
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("That could not be saved. Try again."));
  expect(screen.getByRole("alert")).not.toHaveTextContent("Network Error");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(SAVED));
  expect(api.put.mock.calls.map(call => call[1])).toEqual([{ hay_lbs: 5 }, { hay_lbs: 5 }, { hay_lbs: 5 }]);
});

test("Cancel closes the form without sending anything", async () => {
  rows = [MISSING_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-cancel-amount"));
  expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument();
  expect(screen.getByTestId("feed_templates-add-amount-f1")).toBeInTheDocument();
  expect(api.put).not.toHaveBeenCalled();
});

test("other setup lists offer no Add Amount", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: [{ id: "l1", type: "stall", name: "Stall 1" }] }));
  render(<CrudStep kind="locations" onAnyChange={jest.fn()} />);
  await screen.findByText("stall · Stall 1");
  expect(screen.queryByText("Add Amount")).not.toBeInTheDocument();
});

test.each([["a server failure with no words", { message: "Request failed with status code 500", response: { status: 500, data: {} } }, "That could not be saved. Try again."],
           ["a request the client never sent", Object.assign(new Error("Confirm the current signed-in session before continuing."), { notSent: true }), "Confirm the current signed-in session before continuing."]])(
  "%s shows the app's words", async (_, failure, words) => {
    rows = [MISSING_BOTH];
    api.put.mockRejectedValueOnce(failure);
    render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
    fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
    change("feed_templates-amount-hay_lbs", "5");
    fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
  });

test("a save that stopped part way opens with the amount it was carrying, so saving again finishes it", async () => {
  rows = [{ ...MISSING_BOTH, grain_lbs: 3, amount_fill_pending: { hay_lbs: 5 } }];
  api.put.mockResolvedValue({ data: { id: "f1" } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  // G-174, card Q56 E6: the form says a save stopped part way, and any amount saved finishes it.
  expect(screen.getByTestId("feed_templates-amount-note")).toHaveTextContent(/^A save of this amount stopped part way\. Save the amount you want to finish it\.$/);
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(SAVED));
  expect(api.put.mock.calls[0][1]).toEqual({ hay_lbs: 5 });
});

test("a second press while the amount is saving sends nothing more", async () => {
  rows = [MISSING_BOTH];
  let finish;
  api.put.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.submit(screen.getByTestId("feed_templates-amount-form-f1"));
  fireEvent.submit(screen.getByTestId("feed_templates-amount-form-f1"));
  expect(api.put).toHaveBeenCalledTimes(1);
  finish({ data: { id: "f1" } });
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(SAVED));
  expect(api.put).toHaveBeenCalledTimes(1);
});

test("the form takes focus on its first field, names its meal, and Cancel gives focus back to Add Amount", async () => {
  rows = [MISSING_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  const open = await screen.findByTestId("feed_templates-add-amount-f1");
  expect(open).toHaveAccessibleDescription(/Timothy, amount not set/);
  fireEvent.click(open);
  await waitFor(() => expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveFocus());
  fireEvent.click(screen.getByTestId("feed_templates-cancel-amount"));
  await waitFor(() => expect(screen.getByTestId("feed_templates-add-amount-f1")).toHaveFocus());
});

test("a meal given an amount by someone else meanwhile closes the form, says why, and shows the meal as it is", async () => {
  rows = [{ ...MISSING_BOTH, grain_lbs: 3 }];
  api.put.mockImplementation(() => {
    rows = [{ ...MISSING_BOTH, hay_lbs: 4, grain_lbs: 3 }];   // set by someone else while this was saving
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(STALE));
  expect(await screen.findByText("morning · 4 lb Timothy · 3 lb sweet feed")).toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-add-amount-f1")).not.toBeInTheDocument();
  // Every amount is set now, so the row's next control is Change Amount (G-174).
  await waitFor(() => expect(screen.getByTestId("feed_templates-change-amount-f1")).toHaveFocus());
  expect(toast.success).not.toHaveBeenCalled();
});

test("a meal that still needs its amount after a refusal keeps the form, its words and the list as it is now", async () => {
  rows = [MISSING_BOTH];
  api.put.mockImplementation(() => {
    rows = [{ ...MISSING_BOTH, grain_lbs: 3 }];   // someone else set the grain meanwhile; the hay is still not set
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  change("feed_templates-amount-grain_lbs", "2");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  expect(await screen.findByRole("alert")).toHaveTextContent(STALE);
  expect(await screen.findByText("morning · Timothy, amount not set · 3 lb sweet feed")).toBeInTheDocument();
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  expect(screen.queryByTestId("feed_templates-amount-grain_lbs")).not.toBeInTheDocument();   // set now, so not asked
  expect(toast.error).not.toHaveBeenCalled();
});

test("after a save, focus moves to the row's next control, since Add Amount has gone", async () => {
  rows = [{ ...MISSING_BOTH, grain_lbs: 3 }];
  api.put.mockImplementation(() => { rows = [{ ...MISSING_BOTH, hay_lbs: 5, grain_lbs: 3 }]; return Promise.resolve({ data: { id: "f1" } }); });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  // Every amount is set now, so the row's next control is Change Amount (G-174).
  await waitFor(() => expect(screen.getByTestId("feed_templates-change-amount-f1")).toHaveFocus());
  expect(screen.queryByTestId("feed_templates-add-amount-f1")).not.toBeInTheDocument();
});

test("a refusal whose list cannot be read again keeps the form and what was typed", async () => {
  rows = [MISSING_BOTH];
  api.put.mockRejectedValue({ response: { status: 409, data: { detail: STALE } } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  api.get.mockImplementation(() => Promise.reject(new Error("Network Error")));   // the list cannot be read now
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  expect(await screen.findByText("The current list could not be loaded.")).toBeInTheDocument();
  expect(form().getByRole("alert")).toHaveTextContent(STALE);
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  expect(toast.error).not.toHaveBeenCalled();
});

test("after a refusal, focus goes back to the form's first field", async () => {
  rows = [MISSING_BOTH];
  api.put.mockRejectedValue({ response: { status: 500, data: {} } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-grain_lbs", "2");
  screen.getByTestId("feed_templates-save-amount").focus();
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  expect(await form().findByRole("alert")).toHaveTextContent("That could not be saved. Try again.");
  await waitFor(() => expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveFocus());
});

test("the amount fields are named by their meal's row, so a screen reader says which meal they are for", async () => {
  rows = [MISSING_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  const group = screen.getByRole("group", { name: /Timothy, amount not set/ });
  expect(within(group).getByTestId("feed_templates-amount-hay_lbs")).toBeInTheDocument();
  expect(within(group).getByTestId("feed_templates-amount-grain_lbs")).toBeInTheDocument();
});

test("a check on this screen leaves focus in the field being typed in", async () => {
  rows = [MISSING_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  const grain = screen.getByTestId("feed_templates-amount-grain_lbs");
  change("feed_templates-amount-grain_lbs", "lots");
  grain.focus();
  fireEvent.submit(screen.getByTestId("feed_templates-amount-form-f1"));
  expect(await form().findByRole("alert")).toHaveTextContent("Grain (lbs) must be a number");
  expect(grain).toHaveFocus();
  expect(api.put).not.toHaveBeenCalled();
});

test("after a refusal, the form keeps what was typed and says a save stopped part way (card Q56 decision 4)", async () => {
  rows = [{ ...MISSING_BOTH, grain_lbs: 3 }];
  api.put.mockImplementation(() => {
    rows = [{ ...MISSING_BOTH, grain_lbs: 3, amount_fill_pending: { hay_lbs: 6 } }];   // another save is carrying 6
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  expect(await form().findByRole("alert")).toHaveTextContent(STALE);
  expect(await screen.findByTestId("feed_templates-amount-note")).toHaveTextContent("A save of this amount stopped part way. Save the amount you want to finish it.");
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");   // the amount saved now finishes it
  expect(toast.error).not.toHaveBeenCalled();
});

test("after a refusal closes the form, a check in the next form opened leaves focus in the field being typed in", async () => {
  rows = [{ ...MISSING_BOTH, grain_lbs: 3 }, { ...MISSING_BOTH, id: "f2", meal: "evening" }];
  api.put.mockImplementation(() => {
    rows = [{ ...MISSING_BOTH, hay_lbs: 4, grain_lbs: 3 }, { ...MISSING_BOTH, id: "f2", meal: "evening" }];
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("feed_templates-add-amount-f1"));
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(screen.getByTestId("feed_templates-save-amount"));
  await waitFor(() => expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("feed_templates-add-amount-f2"));
  const grain = screen.getByTestId("feed_templates-amount-grain_lbs");
  change("feed_templates-amount-grain_lbs", "lots");
  grain.focus();
  fireEvent.submit(screen.getByTestId("feed_templates-amount-form-f2"));
  expect(await within(screen.getByTestId("feed_templates-amount-form-f2")).findByRole("alert")).toHaveTextContent("Grain (lbs) must be a number");
  expect(grain).toHaveFocus();
});
