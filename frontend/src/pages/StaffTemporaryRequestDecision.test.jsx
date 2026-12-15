import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import StaffTemporaryRequests from "./StaffTemporaryRequests";
import { activeBarn, api, sessionIdentity } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const horse = { id: "fern", name: "Fern", barn_id: "b1" };
const row = { id: "req1", horse_id: "fern", barn_id: "b1", kind: "service", status: "pending",
  requested_by: "synthetic-owner", requested: "Hoof check", requested_dates: { start_date: "2030-12-20", end_date: "2030-12-25" } };
const approved = { ...row, status: "approved", decision: { by: "staff1", approved_arrangement: "Use east aisle",
  approved_dates: { start_date: "2030-12-21", end_date: "2030-12-25" } } };
const declined = { ...row, status: "declined", decision: { by: "another-manager", reason: "Alternate visit arranged" } };
const path = "/horses/fern/temporary-requests";
const response = (...items) => ({ data: { items } });
const error = status => ({ response: { status, data: { detail: "Private server detail" } } });
let assignment;
const page = () => <StaffTemporaryRequests key={JSON.stringify([mockUser.id, activeBarn.get(), mockUser.role])}
  horses={[{ ...horse, ...assignment, barn_id: activeBarn.get() }, { id: "rowan", name: "Rowan", barn_id: activeBarn.get() }]} />;
function open(id = "fern") {
  fireEvent.change(screen.getByLabelText("Horse"), { target: { value: id } });
  fireEvent.click(screen.getByRole("button", { name: "View pending requests" }));
}
async function review() {
  fireEvent.click(await screen.findByRole("button", { name: "Review request" }));
  return screen.getByRole("form", { name: "Decide temporary service request" });
}
const change = (form, label, value) => fireEvent.change(within(form).getByLabelText(label), { target: { value } });
function fill(form, action) {
  change(form, "Decision", action);
  change(form, action === "approve" ? "Approved arrangement" : "Reason for declining",
    action === "approve" ? "Use east aisle" : "Alternate visit arranged");
}
const send = form => fireEvent.submit(form);
beforeEach(() => {
  jest.resetAllMocks();
  activeBarn.set("b1");
  mockUser = { id: "staff1", role: "barn_manager", barn_id: "b1" };
  sessionIdentity.set(mockUser);
  assignment = {};
  api.get.mockResolvedValue(response(row));
  api.post.mockResolvedValue({ status: 200, data: approved });
});
afterEach(() => { sessionIdentity.set(null); activeBarn.clear(); });

test.each(["default", "changed"])("manager explicitly approves once with %s dates and reads back the exact terms", async dates => {
  let finish;
  const returned = dates === "default" ? { ...approved, decision: { ...approved.decision, approved_dates: row.requested_dates } } : approved;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  api.get.mockResolvedValueOnce(response(row)).mockResolvedValueOnce(response(returned));
  render(page()); open();
  const form = await review();
  fill(form, "approve");
  if (dates === "changed") change(form, "Approved start date (optional)", "2030-12-21");
  send(form); send(form);
  expect(api.post.mock.calls).toEqual([[path + "/req1/decision", { decision: "approve", approved_arrangement: "Use east aisle",
    ...(dates === "changed" ? { start_date: "2030-12-21" } : {}) },
  expect.objectContaining({ _expectedUser: "staff1", _expectedBarn: "b1", _expectedSessionVersion: sessionIdentity.version(), _retried: true })]]);
  await act(async () => finish({ status: 200, data: returned }));
  expect(await screen.findByText("Recorded decision: Approved")).toBeInTheDocument();
  expect(screen.getByText("Use east aisle")).toBeInTheDocument();
  for (const day of Object.values(returned.decision.approved_dates)) expect(screen.getByText(day)).toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
});

test.each(["trainer_id", "trainer_user_id"])("trainer assigned by %s can decline with a reason", async field => {
  mockUser.role = "trainer"; assignment[field] = mockUser.id;
  const recorded = { ...declined, decision: { ...declined.decision, by: mockUser.id } };
  api.get.mockResolvedValueOnce(response(row)).mockResolvedValueOnce(response(recorded));
  api.post.mockResolvedValue({ status: 200, data: recorded });
  render(page()); open(); const form = await review();
  change(form, "Decision", "decline"); send(form);
  expect(api.post).not.toHaveBeenCalled();
  fill(form, "decline"); send(form);
  await screen.findByText("Recorded decision: Declined");
  expect(screen.getByText("Alternate visit arranged")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith(path + "/req1/decision", { decision: "decline", reason: "Alternate visit arranged" }, expect.anything());
});

test("a blank arrangement or a reversed effective approval range sends nothing", async () => {
  render(page()); open(); const form = await review();
  change(form, "Decision", "approve");
  change(form, "Approved arrangement", "   "); send(form);
  fill(form, "approve"); change(form, "Approved start date (optional)", "2031-01-01"); send(form);
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["groom", "unassigned trainer", "self", "missing requester", "missing actor", "care change", "approved"])("%s cannot decide", async situation => {
  if (situation === "groom") mockUser.role = "groom";
  if (situation === "unassigned trainer") { mockUser.role = "trainer"; assignment.trainer_id = "another-trainer"; }
  if (situation === "missing actor") mockUser.id = "";
  const sample = { ...row };
  if (situation === "self") sample.requested_by = mockUser.id;
  if (situation === "missing requester") delete sample.requested_by;
  if (situation === "care change") sample.kind = "care_change";
  if (situation === "approved") sample.status = "approved";
  api.get.mockResolvedValue(response(sample));
  render(page());
  if (mockUser.id) {
    open();
    await screen.findByText(sample.status === "pending" && sample.kind === "service" ? row.requested : "No pending service requests for this horse.");
  }
  expect(screen.queryByRole("button", { name: "Review request" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([409, 403])("a %s decision refusal is retained across readback of another manager's decision", async status => {
  api.post.mockRejectedValue(error(status));
  api.get.mockResolvedValueOnce(response(row)).mockResolvedValueOnce(response(declined));
  render(page()); open(); const form = await review(); fill(form, "approve"); send(form);
  await screen.findByText("Recorded decision: Declined");
  expect(screen.getByText(status === 409 ? /request changed before/i : /decision was refused/i)).toBeInTheDocument();
  expect(screen.queryByText(/your decision was saved|Private server detail/i)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
});

test.each(["pending", "another ID", "access lost", "applied"])("uncertain write requires GET-only readback: %s", async outcome => {
  api.post.mockRejectedValue(new Error("Lost acknowledgement"));
  api.get.mockResolvedValueOnce(response(row));
  if (outcome === "access lost") api.get.mockRejectedValueOnce(error(404));
  else api.get.mockResolvedValueOnce(response(outcome === "pending" ? row : outcome === "another ID" ? { ...approved, id: "different" } : approved));
  render(page()); open(); const form = await review(); fill(form, "approve"); send(form);
  const check = await screen.findByRole("button", { name: "Check decision status" });
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("form")).toBeNull();
  fireEvent.click(check);
  await screen.findByText(outcome === "pending" ? "This request is still pending." : outcome === "applied"
    ? "Recorded decision: Approved" : "Decision status is unavailable.");
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
  expect(api.post).toHaveBeenCalledTimes(1);
  if (outcome === "access lost") expect(screen.queryByText(row.requested)).toBeNull();
});

test.each(["horse", "barn", "account"])("late acknowledgement after a %s switch cannot read or populate the old decision", async dimension => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page()); open(); const form = await review(); fill(form, "approve"); send(form);
  if (dimension === "account") { mockUser = { ...mockUser, id: "staff2" }; sessionIdentity.set(mockUser); }
  if (dimension === "barn") { activeBarn.set("b2"); sessionIdentity.set({ ...mockUser, barn_id: "b2" }); }
  view.rerender(page());
  api.get.mockResolvedValue(response()); open("rowan");
  await screen.findByText("No pending service requests for this horse.");
  await act(async () => finish({ status: 200, data: approved }));
  expect(screen.queryByText(/recorded decision/i)).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, "/horses/rowan/temporary-requests"]);
  expect(api.post).toHaveBeenCalledTimes(1);
});
