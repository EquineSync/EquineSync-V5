// FF-05-R002-A, words approved 27 Dec (card Q28 A1 to A3): a saved meal names each feed with its amount, or says
// the amount is not set; setup says what the feeder is told; an amount entered must be more than 0.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../../lib/api";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import CrudStep from "./CrudStep";
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, preserve: jest.fn().mockResolvedValue(true), restore: jest.fn(), error: "", busy: false }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, track: jest.fn() }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null, refresh: jest.fn() }) }));
jest.mock("./FormPrimitives", () => ({ Field: ({ label, value, onChange, testid, type }) => <label>{label}<input data-testid={testid} type={type} value={value ?? ""} onChange={e => onChange(e.target.value)} /></label>, Select: ({ label, value, onChange, options, testid }) => <label>{label}<select data-testid={testid} value={value} onChange={e => onChange(e.target.value)}><option value="" />{options.map(o => <option key={o.v} value={o.v}>{o.l}</option>)}</select></label> }));

const NOTE = "Feeders are told to ask a barn manager before feeding a meal whose amount is not set.";
const change = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const meals = rows => api.get.mockImplementation(path => Promise.resolve({ data: path === "/feed-templates" ? rows : [] }));
beforeEach(() => {
  const recovery = { status: "account", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation(() => recovery); api.get.mockReset(); api.post.mockReset(); api.delete.mockReset();
  meals([]);
});

test("a saved meal names each feed with its amount or says it is not set, and setup says what the feeder is told", async () => {
  meals([
    { id: "f1", meal: "morning", hay_type: "Timothy", hay_lbs: null, grain_type: "sweet feed", grain_lbs: 3, supplements: "biotin" },
    { id: "f2", meal: "midday", hay_type: "Orchard", hay_lbs: 0, grain_type: null, grain_lbs: 0 },   // an old blank saved as 0
    { id: "f3", meal: "evening", hay_type: null, hay_lbs: 0, grain_type: null, grain_lbs: null },
  ]);
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  const first = await screen.findByText("morning · Timothy, amount not set · 3 lb sweet feed · biotin");
  expect(first).not.toHaveClass("capitalize");   // the words show as approved
  expect(screen.getByText("midday · Orchard, amount not set")).toBeInTheDocument();
  expect(screen.getByText("evening · no hay or grain listed")).toBeInTheDocument();
  expect(screen.getByTestId("feed_templates-note")).toHaveTextContent(NOTE);
  expect(screen.queryByText(/0 ?lb/)).not.toBeInTheDocument();
});

test("with every named feed's amount set there is no note, and an amount with no type keeps the feed's own word", async () => {
  meals([{ id: "f1", meal: "morning", hay_type: "Timothy", hay_lbs: 6, grain_type: null, grain_lbs: 2.5 }]);
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await screen.findByText("morning · 6 lb Timothy · 2.5 lb grain");
  expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
});

test.each([["feed_templates-hay_lbs", "0", "Hay (lbs)"], ["feed_templates-hay_lbs", "-1", "Hay (lbs)"], ["feed_templates-grain_lbs", "0", "Grain (lbs)"]])(
  "%s set to %s is refused before anything is sent", async (field, value, label) => {
    render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
    await screen.findByText("None yet — add your first above.");
    change("feed_templates-meal", "morning"); change("feed_templates-hay_type", "Timothy"); change(field, value);
    fireEvent.click(screen.getByTestId("feed_templates-add"));
    expect(await screen.findByRole("alert")).toHaveTextContent(`${label} must be more than 0. Leave it blank if you don't know the amount yet.`);
    expect(api.post).not.toHaveBeenCalled();
  });

test("a named feed with its amount left blank is sent without an amount, never as 0", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "new-meal" } } });
  render(<CrudStep kind="feed_templates" onAnyChange={jest.fn()} />);
  await screen.findByText("None yet — add your first above.");
  change("feed_templates-meal", "morning"); change("feed_templates-hay_type", "Timothy");
  change("feed_templates-hay_lbs", "5"); change("feed_templates-hay_lbs", "");   // typed, then cleared
  fireEvent.click(screen.getByTestId("feed_templates-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].data).toEqual({ meal: "morning", hay_type: "Timothy" });
});
