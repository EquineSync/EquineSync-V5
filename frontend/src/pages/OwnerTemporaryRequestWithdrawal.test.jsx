import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import OwnerHorses from "./OwnerHorses";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: () => null }));
jest.mock("../components/EquipmentComparisonCard", () => () => null);
jest.mock("../components/TackLoansCard", () => () => null);
jest.mock("../components/OwnerTackCard", () => () => null);
jest.mock("../components/TackRecommendationsCard", () => ({ MyTackRecommendations: () => null }));
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: () => null }));

const horses = [{ id: "fern", name: "Synthetic Fern", owned: true }, { id: "rowan", name: "Synthetic Rowan", owned: true }];
const path = "/horses/fern/temporary-requests";
const mine = { id: "req-1", horse_id: "fern", requested_by: "synthetic-requester", status: "pending",
  requested_dates: { start_date: "2026-12-20", end_date: "2026-12-25" } };
const other = { ...mine, id: "req-2", requested_by: "synthetic-co-owner" };
const withdrawn = { ...mine, status: "withdrawn" };
const reply = items => ({ data: { items } });
const refusal = status => ({ response: { status, data: { detail: "Synthetic private detail" } } });
let read;
const page = () => <MemoryRouter><OwnerHorses /></MemoryRouter>;
async function select(id = "fern") {
  const panel = await screen.findByRole("region", { name: "Temporary request history" });
  fireEvent.change(within(panel).getByLabelText("Horse"), { target: { value: id } });
  return within(panel);
}
const action = panel => panel.findByRole("button", { name: "Withdraw request" });

beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: mine.requested_by, role: "horse_owner", barn_id: "b1", minor_status: "adult" };
  activeBarn.set("b1");
  sessionIdentity.set(mockUser);
  read = jest.fn().mockResolvedValue(reply([mine, other]));
  api.get.mockImplementation((url, config) => {
    if (url === "/owner/horses") return Promise.resolve(reply(horses));
    if (url.endsWith("/options")) return Promise.resolve({ data: { horse_id: url.split("/")[2], may_ask: true, why_not: null,
      providers: [], documents: [], max_documents: 10 } });
    return url === "/temporary-requests/capabilities" ? Promise.resolve({ data: { available: true } }) : read(url, config);
  });
  api.post.mockResolvedValue({ status: 200, data: withdrawn });
});
afterEach(() => { sessionIdentity.set(null); activeBarn.clear(); });

test("the requester withdraws once and confirms the exact row on the selected horse", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  read.mockResolvedValueOnce(reply([other, mine])).mockResolvedValueOnce(reply([other, withdrawn]));
  render(page());
  const panel = await select();
  const button = await action(panel);
  expect(panel.getAllByRole("button", { name: "Withdraw request" })).toHaveLength(1);
  expect(panel.queryByText(/synthetic-requester|synthetic-co-owner/)).toBeNull();
  fireEvent.click(button);
  fireEvent.click(button);
  expect(api.post.mock.calls).toEqual([[path + "/req-1/withdraw", null, expect.objectContaining({
    _expectedUser: mine.requested_by, _expectedBarn: "b1", _expectedSessionVersion: sessionIdentity.version(), _renewOnly: true,
  })]]);
  await act(async () => finish({ status: 200, data: withdrawn }));
  expect(await panel.findByText("Withdrawal confirmed in history.")).toBeInTheDocument();
  expect(panel.getByText("Withdrawn")).toBeInTheDocument();
  expect(panel.getByText("Pending")).toBeInTheDocument();
  expect(read.mock.calls.map(([url]) => url)).toEqual([path, path]);
});

test("each of two pending requests for the same dates has a withdrawal that says which request it is", async () => {
  read.mockResolvedValue(reply([{ ...mine, kind: "service", requested: "Hoof check" },
    { ...mine, id: "req-3", kind: "care_change", requested: "Night turnout" }]));
  render(page());
  const panel = await select();
  await panel.findByText("Hoof check", { exact: false });
  const buttons = panel.getAllByRole("button", { name: "Withdraw request" });
  expect(buttons.map(button => button)).toHaveLength(2);
  expect(buttons[0]).toHaveAccessibleDescription("Temporary service Hoof check");
  expect(buttons[1]).toHaveAccessibleDescription("Care change Night turnout");
  api.post.mockResolvedValue({ status: 200, data: withdrawn });
  await act(async () => { fireEvent.click(buttons[1]); });
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([path + "/req-3/withdraw"]);
});

test("two requests that read the same are told apart by when each was asked", async () => {
  const times = ["2026-12-15T09:00:00+00:00", "2026-12-14T16:30:00+00:00"];
  read.mockResolvedValue(reply(times.map((created_at, n) => ({ ...mine, id: `same-${n}`, kind: "service", requested: "Hoof check", created_at }))));
  render(page());
  const panel = await select();
  const buttons = await panel.findAllByRole("button", { name: "Withdraw request" });
  expect(buttons).toHaveLength(2);
  const shown = time => new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" })
    .format(new Date(time)).replace(/\s+/g, " ");
  expect(shown(times[0])).not.toBe(shown(times[1]));
  buttons.forEach((button, n) => {
    expect(within(button.closest("li")).getByText(shown(times[n]))).toBeInTheDocument();
    expect(button).toHaveAccessibleDescription(/^Temporary service Hoof check Asked on \S/);
  });
});

test("a request with no readable time says nothing about when it was asked", async () => {
  read.mockResolvedValue(reply([{ ...mine, created_at: "not a time" }, { ...mine, id: "req-4" }]));
  render(page());
  const panel = await select();
  await panel.findAllByText("Pending");
  expect(panel.queryByText(/Asked on/)).toBeNull();
});

test("other requesters, missing requester and all nonpending statuses have no action", async () => {
  read.mockResolvedValue(reply([other, { ...mine, id: "missing", requested_by: null },
    ...["approved", "declined", "withdrawn", "care_approval_needed", "unrecognized"].map(status => ({ ...mine, id: status, status }))]));
  render(page());
  const panel = await select();
  await panel.findByText("Unrecognized");
  expect(panel.queryByRole("button", { name: "Withdraw request" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("missing signed-in identity never grants an action", async () => {
  mockUser = { ...mockUser, id: undefined };
  sessionIdentity.set(null);
  render(page());
  const panel = await select();
  await panel.findAllByText("Pending");
  expect(panel.queryByRole("button", { name: "Withdraw request" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([403, 404])("an initial %s withholds the action and private detail", async status => {
  read.mockRejectedValue(refusal(status));
  render(page());
  const panel = await select();
  await panel.findByText(/aren't available/i);
  expect(panel.queryByRole("button", { name: "Withdraw request" })).toBeNull();
  expect(panel.queryByText(/Synthetic private detail/)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a decision wins a 409 race and history shows its result without a withdrawal receipt", async () => {
  read.mockResolvedValueOnce(reply([mine])).mockResolvedValueOnce(reply([{ ...mine, status: "approved" }]));
  api.post.mockRejectedValue(refusal(409));
  render(page());
  const panel = await select();
  fireEvent.click(await action(panel));
  expect(await panel.findByText("Approved")).toBeInTheDocument();
  expect(panel.queryByText("Withdrawal confirmed in history.")).toBeNull();
  expect(panel.queryByRole("button", { name: "Withdraw request" })).toBeNull();
  expect(read.mock.calls.map(([url]) => url)).toEqual([path, path]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["applied", "unchanged", "unavailable"])("lost response uses GET-only reconciliation: %s", async outcome => {
  read.mockResolvedValueOnce(reply([mine]));
  if (outcome === "unavailable") read.mockRejectedValueOnce(refusal(403));
  else read.mockResolvedValueOnce(reply(outcome === "applied" ? [withdrawn] : [{ ...other, status: "withdrawn" }, mine]));
  api.post.mockRejectedValue(new Error("Connection lost"));
  render(page());
  const panel = await select();
  fireEvent.click(await action(panel));
  fireEvent.click(await panel.findByRole("button", { name: "Check withdrawal status" }));
  const expected = { applied: "Withdrawal confirmed in history.", unchanged: "This request is still pending.",
    unavailable: "Withdrawal status is unavailable." };
  expect(await panel.findByText(expected[outcome])).toBeInTheDocument();
  expect(read.mock.calls.map(([url]) => url)).toEqual([path, path]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["horse", "account", "barn"])("late withdrawal acknowledgement is ignored after a %s switch", async dimension => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page());
  const panel = await select();
  fireEvent.click(await action(panel));
  if (dimension === "account") {
    mockUser = { ...mockUser, id: other.requested_by };
    sessionIdentity.set(mockUser);
  }
  if (dimension === "barn") { activeBarn.set("b2"); sessionIdentity.set({ ...mockUser, barn_id: "b2" }); }
  view.rerender(page());
  read.mockResolvedValue(reply([]));
  const current = await select("rowan");
  await current.findByText("No temporary requests for this horse.");
  await act(async () => finish({ status: 200, data: withdrawn }));
  expect(current.queryByText(/withdrawal confirmed/i)).toBeNull();
  expect(read.mock.calls.map(([url]) => url)).toEqual([path, "/horses/rowan/temporary-requests"]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a session replaced before activation sends no withdrawal", async () => {
  render(page());
  const panel = await select();
  const button = await action(panel);
  sessionIdentity.set({ ...mockUser, id: other.requested_by });
  fireEvent.click(button);
  expect(api.post).not.toHaveBeenCalled();
});
