// G-174, words approved 28 Dec (card Q56 E1 to E6): Change Amount on a fully saved meal opens a form filled in with
// each set amount. Save Amount stays off until a field differs; a blank, 0 or less is refused (E5); a saved change is
// announced (E4); a refusal shows its words.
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
const CHANGED = "Amount changed. It shows on this meal's feed tasks from the next feeding.";
const E3 = "Horses on this meal change to the new amount, except a horse with its own amount. Feed tasks change from the next feeding.";
const SET_BOTH = { id: "f1", meal: "morning", hay_type: "Timothy", hay_lbs: 50, grain_type: "sweet feed", grain_lbs: 3 };
const save = () => screen.getByTestId("feed_templates-save-amount");
const openChange = async () => fireEvent.click(await screen.findByTestId("feed_templates-change-amount-f1"));

test("only a fully saved meal with a set amount offers Change Amount, after Add Amount when an amount is missing", async () => {
  rows = [{ ...SET_BOTH, grain_lbs: 0 },                                                  // hay set, grain missing
    { ...SET_BOTH, id: "f2", grain_lbs: null, amount_fill_pending: { grain_lbs: 2 } },   // an Add Amount save stopped
    { ...MISSING_BOTH, id: "f3" },                                                        // nothing set
    { id: "f4", meal: "evening", hay_type: null, hay_lbs: null, grain_type: null, grain_lbs: null }];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await screen.findByTestId("feed_templates-change-amount-f1");
  expect(screen.getAllByRole("button", { name: /Amount$/ }).map(b => [b.textContent, b.dataset.testid])).toEqual([
    ["Add Amount", "feed_templates-add-amount-f1"], ["Change Amount", "feed_templates-change-amount-f1"],
    ["Add Amount", "feed_templates-add-amount-f2"], ["Add Amount", "feed_templates-add-amount-f3"]]);
});

test("the form has a field for each set amount, filled in with it, and says which horses and feedings change", async () => {
  rows = [SET_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  expect(form().getByLabelText("Hay (lbs)")).toHaveValue("50");
  expect(form().getByLabelText("Grain (lbs)")).toHaveValue("3");
  expect(screen.getByTestId("feed_templates-amount-note")).toHaveTextContent(new RegExp(`^${E3.replace(/\./g, "\\.")}$`));
  expect(form().getByRole("button", { name: "Save Amount" })).toBeDisabled();
  expect(form().getByRole("button", { name: "Cancel" })).toBeEnabled();
  expect(screen.queryByTestId("feed_templates-change-amount-f1")).not.toBeInTheDocument();
});

test("Save Amount stays off until a field differs from the amount shown", async () => {
  rows = [SET_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "50.0");
  expect(save()).toBeDisabled();
  change("feed_templates-amount-hay_lbs", "5");
  expect(save()).toBeEnabled();
  change("feed_templates-amount-hay_lbs", "50");
  expect(save()).toBeDisabled();
});

test("only the changed amount is sent to Change Amount, and the change is announced", async () => {
  rows = [SET_BOTH];
  api.put.mockImplementation(() => { rows = [{ ...SET_BOTH, hay_lbs: 5 }]; return Promise.resolve({ data: { id: "f1" } }); });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(save());
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(CHANGED));
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(api.put.mock.calls[0].slice(0, 2)).toEqual(["/feed-templates/f1/amount-change", { hay_lbs: 5, shown: { hay_lbs: 50 } }]);
  expect(await screen.findByText("morning · 5 lb Timothy · 3 lb sweet feed")).toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("feed_templates-change-amount-f1")).toHaveFocus());
});

test.each([["", "Hay (lbs) must be more than 0."], ["0", "Hay (lbs) must be more than 0."],
  ["-1", "Hay (lbs) must be more than 0."], ["abc", "Hay (lbs) must be a number"]])("hay %p is refused with its words and nothing is sent", async (typed, words) => {
  rows = [SET_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", typed);
  fireEvent.click(save());
  expect(await form().findByRole("alert")).toHaveTextContent(new RegExp(`^${words.replace(/[.()]/g, "\\$&")}$`));
  expect(api.put).not.toHaveBeenCalled();
});

test("a blank grain amount is refused with its own words", async () => {
  rows = [SET_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-grain_lbs", " ");
  fireEvent.click(save());
  expect(await form().findByRole("alert")).toHaveTextContent(/^Grain \(lbs\) must be more than 0\.$/);
  expect(api.put).not.toHaveBeenCalled();
});

test("a meal a care instruction manages shows the server's words and keeps the form", async () => {
  rows = [SET_BOTH];
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "care_assignment_held", message: A11 } } } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(save());
  expect(await form().findByRole("alert")).toHaveTextContent(A11);
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  expect(toast.success).not.toHaveBeenCalled();
});

test("a meal changed meanwhile keeps the form, what was typed and the list as it is now", async () => {
  rows = [SET_BOTH];
  api.put.mockImplementation(() => {
    rows = [{ ...SET_BOTH, hay_lbs: 40 }];   // changed by someone else while this was saving
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(save());
  expect(await form().findByRole("alert")).toHaveTextContent(STALE);
  expect(await screen.findByText("morning · 40 lb Timothy · 3 lb sweet feed")).toBeInTheDocument();
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  expect(toast.error).not.toHaveBeenCalled();
});

test("a meal no longer fully saved closes the form and says why", async () => {
  rows = [SET_BOTH];
  api.put.mockImplementation(() => {
    rows = [{ ...SET_BOTH, grain_lbs: null, amount_fill_pending: { grain_lbs: 2 } }];
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(save());
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(STALE));
  expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("feed_templates-change-amount-f1")).not.toBeInTheDocument();
});

test("a failure with no words of its own says That could not be saved. Try again.", async () => {
  rows = [SET_BOTH];
  api.put.mockRejectedValueOnce({ message: "Request failed with status code 500", response: { status: 500, data: {} } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(save());
  expect(await form().findByRole("alert")).toHaveTextContent(/^That could not be saved\. Try again\.$/);
});

test("Cancel closes the form without sending anything and gives focus back to Change Amount", async () => {
  rows = [SET_BOTH];
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  await waitFor(() => expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveFocus());
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(form().getByRole("button", { name: "Cancel" }));
  expect(screen.queryByTestId("feed_templates-amount-form-f1")).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("feed_templates-change-amount-f1")).toHaveFocus());
  expect(api.put).not.toHaveBeenCalled();
});

test("a change that stopped part way can be saved with the amount shown, which finishes it", async () => {
  rows = [{ ...SET_BOTH, amount_change_pending: { hay_lbs: { from: 50, to: 500, replaces: [50] } } }];
  api.put.mockResolvedValue({ data: { id: "f1" } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("50");
  expect(save()).toBeEnabled();
  fireEvent.click(save());
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(CHANGED));
  expect(api.put.mock.calls[0][1]).toEqual({ hay_lbs: 50, shown: { hay_lbs: 50 } });
});

test("the change is sent with the amounts the form showed when it opened, even after the list reloads", async () => {
  rows = [SET_BOTH];
  api.post.mockImplementation(() => {
    rows = [{ ...SET_BOTH, hay_lbs: 45 }, { id: "f2", meal: "evening", hay_type: "Orchard", hay_lbs: 2, grain_type: null, grain_lbs: null }];
    return Promise.resolve({ data: { state: "completed", result: { id: "f2" } } });
  });
  api.put.mockResolvedValue({ data: { id: "f1" } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  change("feed_templates-meal", "evening"); change("feed_templates-hay_type", "Orchard"); change("feed_templates-hay_lbs", "2");
  fireEvent.click(screen.getByTestId("feed_templates-add"));   // adding a meal reloads the list under the open form
  expect(await screen.findByText("morning · 45 lb Timothy · 3 lb sweet feed")).toBeInTheDocument();
  fireEvent.click(save());
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  expect(api.put.mock.calls[0][1]).toEqual({ hay_lbs: 5, shown: { hay_lbs: 50 } });
});

test("after the meal changed meanwhile, a field nobody changed shows the meal's amount and is not sent", async () => {
  rows = [SET_BOTH];
  api.put.mockImplementationOnce(() => {
    rows = [{ ...SET_BOTH, hay_lbs: 45, grain_lbs: 4 }];   // changed by someone else while this was saving
    return Promise.reject({ response: { status: 409, data: { detail: STALE } } });
  }).mockResolvedValueOnce({ data: { id: "f1" } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await openChange();
  change("feed_templates-amount-hay_lbs", "5");
  fireEvent.click(save());
  expect(await form().findByRole("alert")).toHaveTextContent(STALE);
  await waitFor(() => expect(screen.getByTestId("feed_templates-amount-grain_lbs")).toHaveValue("4"));
  expect(screen.getByTestId("feed_templates-amount-hay_lbs")).toHaveValue("5");
  fireEvent.click(save());
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
  expect(api.put.mock.calls[1][1]).toEqual({ hay_lbs: 5, shown: { hay_lbs: 45 } });
});

test("other setup lists offer no Change Amount", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: [{ id: "i1", category: "feed", name: "Hay", quantity: 4, unit: "bales" }] }));
  render(<CrudStep kind="inventory" onAnyChange={jest.fn()} />);
  await screen.findByTestId("inventory-remove-i1");
  expect(screen.queryByText("Change Amount")).not.toBeInTheDocument();
});
