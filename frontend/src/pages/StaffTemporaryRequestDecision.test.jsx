import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
  expect.objectContaining({ _expectedUser: "staff1", _expectedBarn: "b1", _expectedSessionVersion: sessionIdentity.version(), _renewOnly: true })]]);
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
  act(() => {
    if (dimension === "account") { mockUser = { ...mockUser, id: "staff2" }; sessionIdentity.set(mockUser); }
    if (dimension === "barn") { activeBarn.set("b2"); sessionIdentity.set({ ...mockUser, barn_id: "b2" }); }
  });
  view.rerender(page());
  api.get.mockResolvedValue(response()); open("rowan");
  await screen.findByText("No pending service requests for this horse.");
  await act(async () => finish({ status: 200, data: approved }));
  expect(screen.queryByText(/recorded decision/i)).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, "/horses/rowan/temporary-requests"]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the horse can't be changed while a decision sends or its readback runs, and can again once it is shown", async () => {
  let finish;
  let reread;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  api.get.mockResolvedValueOnce(response(row)).mockImplementationOnce(() => new Promise(resolve => { reread = resolve; }));
  render(page()); open();
  const form = await review();
  const horseChoice = screen.getByLabelText("Horse");
  expect(horseChoice).toBeEnabled();
  fill(form, "approve"); send(form);
  expect(await screen.findByText("Sending decision…")).toBeInTheDocument();
  expect(horseChoice).toBeDisabled();
  await act(async () => finish({ status: 200, data: approved }));
  expect(await screen.findByText("Checking the recorded decision…")).toBeInTheDocument();
  expect(horseChoice).toBeDisabled();
  await act(async () => reread(response(approved)));
  expect(await screen.findByText("Recorded decision: Approved")).toBeInTheDocument();
  expect(horseChoice).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["the horse leaves the list", "the session is confirmed again"])("the horse choice is free again when %s while a decision sends", async situation => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page()); open();
  const form = await review();
  fill(form, "approve"); send(form);
  expect(screen.getByLabelText("Horse")).toBeDisabled();
  if (situation === "the horse leaves the list") {
    view.rerender(<StaffTemporaryRequests key={JSON.stringify([mockUser.id, activeBarn.get(), mockUser.role])}
      horses={[{ id: "rowan", name: "Rowan", barn_id: activeBarn.get() }]} />);
  } else {
    act(() => sessionIdentity.set({ ...mockUser }));   // the same person, but a new session: this decision isn't theirs to finish
    view.rerender(page());
  }
  await waitFor(() => expect(screen.getByLabelText("Horse")).toBeEnabled());
  expect(screen.queryByRole("form", { name: "Decide temporary service request" })).toBeNull();
  await act(async () => finish({ status: 200, data: approved }));
  expect(screen.queryByText(/recorded decision/i)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the horse choice is free again when a session re-check that renders nothing moves the session on", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  render(page()); open();
  const form = await review();
  fill(form, "approve"); send(form);
  expect(screen.getByLabelText("Horse")).toBeDisabled();
  // A reconnect re-check whose /auth/me gets no answer confirms the cached user again: the same object, so nothing on
  // the page renders for it, but the session (and with it this decision's sender) has moved on.
  act(() => { sessionIdentity.beginValidation(); sessionIdentity.set(mockUser); });
  await waitFor(() => expect(screen.getByLabelText("Horse")).toBeEnabled());
  expect(screen.queryByText("Sending decision…")).toBeNull();
  await act(async () => finish({ status: 200, data: approved }));
  expect(screen.getByLabelText("Horse")).toBeEnabled();
  expect(screen.queryByText(/recorded decision/i)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([
  ["the barn changes", () => activeBarn.set("b2")],
  // Another tab's sign-in writes the token; this tab's barn is set again, a notice with no session change of its own.
  ["the credentials change under it", () => { localStorage.setItem("equine_token", "another-tab"); activeBarn.set("b1"); }],
])("a decision on its way lets go when %s, though the session version doesn't move", async (_situation, change) => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  try {
    render(page()); open();
    const form = await review();
    fill(form, "approve"); send(form);
    expect(await screen.findByText("Sending decision…")).toBeInTheDocument();
    const version = sessionIdentity.version();
    act(change);
    expect(sessionIdentity.version()).toBe(version);
    await waitFor(() => expect(screen.queryByText("Sending decision…")).toBeNull());
    const horseChoice = screen.queryByLabelText("Horse");
    if (horseChoice) expect(horseChoice).toBeEnabled();
    await act(async () => finish({ status: 200, data: approved }));
    expect(screen.queryByText(/recorded decision/i)).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  } finally { localStorage.removeItem("equine_token"); }
});

test("a decision whose answer can't be confirmed frees the horse choice", async () => {
  api.post.mockRejectedValue(new Error("offline"));
  render(page()); open();
  const form = await review();
  fill(form, "approve"); send(form);
  expect(await screen.findByText("The decision response could not be confirmed.")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByLabelText("Horse")).toBeEnabled());
});

describe("staff care-request decisions", () => {
  const care = { ...row, kind: "care_change", requested: "Synthetic turnout change" };
  const referred = { ...care, status: "care_approval_needed", decision: { by: "staff1" } };
  const note = "Referral recorded for care-plan review.";
  const careButton = "View pending care changes";
  async function reviewCare() {
    fireEvent.click(await screen.findByRole("button", { name: careButton }));
    fireEvent.click(screen.getByRole("button", { name: care.requested }));
    const form = screen.getByRole("form", { name: "Decide temporary care change" });
    expect(within(form).queryByRole("option", { name: "Approve" })).toBeNull();
    return form;
  }
  function refer(form) {
    change(form, "Decision", "send_to_care_approval");
    send(form);
  }
  test.each(["admin", "barn_owner", "barn_manager", "trainer_id", "trainer_user_id"])("%s can record one referral and read the exact care row", async authority => {
    if (authority.startsWith("trainer")) {
      mockUser.role = "trainer";
      assignment[authority] = mockUser.id;
    } else mockUser.role = authority;
    let finish;
    api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    api.get.mockResolvedValueOnce(response(care)).mockResolvedValueOnce(response(referred));
    render(page()); open();
    const form = await reviewCare();
    refer(form); send(form);
    expect(api.post.mock.calls).toEqual([[path + "/req1/decision", { decision: "send_to_care_approval" },
      expect.objectContaining({ _expectedUser: "staff1", _expectedBarn: "b1", _renewOnly: true })]]);
    await act(async () => finish({ status: 200, data: referred }));
    await screen.findByText(note);
    expect(screen.queryByText(/care item created|instructions updated|task created|notification sent|medication changed/i)).toBeNull();
    expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
  });
  test("declining a care change requires a reason and reads the actual recorded reason", async () => {
    api.get.mockResolvedValueOnce(response(care)).mockResolvedValueOnce(response({ ...care, status: "declined",
      decision: { by: "staff1", reason: "Recorded reason from the server" } }));
    render(page()); open(); const form = await reviewCare();
    change(form, "Decision", "decline");
    change(form, "Reason for declining", "   "); send(form);
    expect(api.post).not.toHaveBeenCalled();
    change(form, "Reason for declining", " Alternate visit arranged "); send(form);
    await screen.findByText("Recorded decision: Declined");
    expect(screen.getByText("Recorded reason from the server")).toBeInTheDocument();
    expect(api.post.mock.calls).toEqual([[path + "/req1/decision", { decision: "decline", reason: "Alternate visit arranged" }, expect.anything()]]);
  });
  test.each(["read only", "unassigned", "self", "missing requester", "missing actor", "terminal", "other barn"])("%s has no care decision entry", async scenario => {
    const sample = { ...care };
    if (scenario === "read only") mockUser.role = "groom";
    if (scenario === "unassigned") mockUser.role = "trainer";
    if (scenario === "self") sample.requested_by = mockUser.id;
    if (scenario === "missing requester") delete sample.requested_by;
    if (scenario === "missing actor") mockUser.id = "";
    if (scenario === "terminal") sample.status = "declined";
    if (scenario === "other barn") sample.barn_id = "b2";
    api.get.mockResolvedValue(response(sample));
    render(page());
    if (mockUser.id) { await act(async () => open()); expect(api.get).toHaveBeenCalledTimes(1); }
    expect(screen.queryByRole("button", { name: careButton })).toBeNull();
    expect(screen.queryByText(care.requested)).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });
  test.each([409, 403])("a %s preserves the refusal and identifies another recorded decision without claiming success", async status => {
    api.post.mockRejectedValue(error(status));
    api.get.mockResolvedValueOnce(response(care)).mockResolvedValueOnce(response({ ...referred, decision: { by: "staff2" } }));
    render(page()); open(); refer(await reviewCare());
    await screen.findByText(note);
    expect(screen.getByText("Another staff member recorded this decision.")).toBeInTheDocument();
    expect(screen.getByText(status === 409 ? /changed before/i : /decision was refused/i)).toBeInTheDocument();
    expect(screen.queryByText(/Private server detail/i)).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
  test.each(["applied", "pending", "different ID", "missing actor", "wrong kind", "read refused"])("lost acknowledgement uses only a GET for %s", async outcome => {
    api.post.mockRejectedValue(new Error("Lost response"));
    api.get.mockResolvedValueOnce(response(care));
    if (outcome === "read refused") api.get.mockRejectedValueOnce(error(403));
    else {
      const lookup = { applied: referred, pending: care, "different ID": { ...referred, id: "other" },
        "missing actor": { ...referred, decision: {} }, "wrong kind": approved };
      api.get.mockResolvedValueOnce(response(lookup[outcome]));
    }
    render(page()); open(); refer(await reviewCare());
    const check = await screen.findByRole("button", { name: "Check decision status" });
    expect(api.get).toHaveBeenCalledTimes(1);
    fireEvent.click(check);
    await screen.findByText(outcome === "applied" ? note : outcome === "pending" ? "This request is still pending." : "Decision status is unavailable.");
    expect(screen.queryByRole("form")).toBeNull();
    expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
    expect(api.post).toHaveBeenCalledTimes(1);
  });
  test.each(["horse", "account", "barn", "assignment"])("late readback after a %s switch withholds the old care decision", async dimension => {
    mockUser.role = "trainer"; assignment.trainer_id = mockUser.id;
    let finish;
    api.get.mockResolvedValueOnce(response(care)).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const view = render(page()); open(); refer(await reviewCare());
    await screen.findByText("Checking the recorded decision…");
    act(() => {
      if (dimension === "account") { mockUser = { ...mockUser, id: "staff2" }; sessionIdentity.set(mockUser); }
      if (dimension === "barn") { activeBarn.set("b2"); sessionIdentity.set({ ...mockUser, barn_id: "b2" }); }
    });
    if (dimension === "assignment") assignment.trainer_id = "other-trainer";
    view.rerender(page());
    if (dimension === "horse") fireEvent.change(screen.getByLabelText("Horse"), { target: { value: "rowan" } });
    await act(async () => finish(response(referred)));
    expect(screen.queryByText(note)).toBeNull();
    expect(screen.queryByRole("form")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("what the decider sees and keeps", () => {
  const refusal = detail => ({ response: { status: 422, data: { detail } } });
  const passed = "The end date has passed; approve it with current dates or decline it.";

  test("a refused approval shows the server's words, keeps the typed text and can be sent again", async () => {
    let refuse;
    api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject; }));
    api.get.mockResolvedValueOnce(response(row)).mockResolvedValueOnce(response(approved));
    render(page()); open(); const form = await review();
    fill(form, "approve"); send(form);
    expect(within(form).getByLabelText("Approved arrangement")).toBeDisabled();
    expect(within(form).getByRole("status")).toHaveTextContent("Sending decision…");
    act(() => document.activeElement.blur());   // what a browser does when the button just pressed is disabled
    send(form);
    expect(api.post).toHaveBeenCalledTimes(1);
    await act(async () => refuse(refusal(passed)));
    expect(within(form).getByRole("alert")).toHaveTextContent(passed);
    expect(within(form).getByRole("status")).toBeEmptyDOMElement();
    expect(within(form).getByRole("button", { name: "Record decision" })).toHaveFocus();
    expect(within(form).getByLabelText("Approved arrangement")).toHaveValue("Use east aisle");
    expect(within(form).getByLabelText("Approved arrangement")).toBeEnabled();
    expect(api.get).toHaveBeenCalledTimes(1);   // nothing was recorded, so there is nothing to read back
    change(form, "Approved end date (optional)", "2030-12-28"); send(form);
    await screen.findByText("Recorded decision: Approved");
    expect(api.post.mock.calls.map(([, body]) => body)).toEqual([
      { decision: "approve", approved_arrangement: "Use east aisle" },
      { decision: "approve", approved_arrangement: "Use east aisle", end_date: "2030-12-28" }]);
  });

  test("someone who has moved on by the time a decision is refused stays where they are", async () => {
    let refuse;
    api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject; }));
    // Somewhere else on the page: the horse choice itself is held while the decision sends.
    render(<>{page()}<button type="button">Elsewhere</button></>); open(); const form = await review();
    fill(form, "decline"); send(form);
    const elsewhere = screen.getByRole("button", { name: "Elsewhere" });
    act(() => elsewhere.focus());
    await act(async () => refuse(refusal(passed)));
    expect(within(form).getByRole("alert")).toHaveTextContent(passed);
    expect(elsewhere).toHaveFocus();
  });

  test("a refusal without words says what to do, and a 422 after a horse switch is dropped", async () => {
    api.post.mockRejectedValueOnce(refusal([{ msg: "synthetic" }]));
    render(page()); open(); const form = await review(); fill(form, "decline");
    await act(async () => send(form));
    expect(within(form).getByRole("alert")).toHaveTextContent("Check what you entered and try again.");
    expect(within(form).getByLabelText("Reason for declining")).toHaveValue("Alternate visit arranged");
    let refuse;
    api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject; }));
    send(form);
    fireEvent.change(screen.getByLabelText("Horse"), { target: { value: "rowan" } });
    await act(async () => refuse(refusal(passed)));
    expect(screen.queryByText(passed)).toBeNull();
    expect(screen.queryByRole("form")).toBeNull();
  });

  test("the form shows the provider asked for, the attached documents and the dates", async () => {
    const asked = { ...row, provider_user_id: "vet-1", provider_name: "Dr Synthetic",
      documents: [{ id: "d1", title: "Rehab plan" }, { id: "d2", title: null, available: false }] };
    api.get.mockResolvedValue(response(asked));
    render(page()); open(); const form = await review();
    expect(form).toHaveTextContent("Provider asked for · Dr Synthetic");
    expect(form).toHaveTextContent("Documents attached · Rehab plan; a document that isn't available to you");
    expect(form).toHaveTextContent("Requested dates · 2030-12-20 to 2030-12-25");
    expect(form).not.toHaveTextContent("vet-1");
  });

  test("a provider whose account has gone is said to be gone, and a request naming none says nothing", async () => {
    api.get.mockResolvedValue(response({ ...row, provider_user_id: "vet-1", provider_name: null }));
    const view = render(page()); open();
    expect(await review()).toHaveTextContent("Provider asked for · no longer available");
    view.unmount();
    api.get.mockResolvedValue(response(row));
    render(page()); open(); const form = await review();
    expect(form).not.toHaveTextContent(/Provider asked for|Documents attached/);
  });

  test("each review button says which request it opens, and the keyboard follows it there and back", async () => {
    const second = { ...row, id: "req2", requested: "Teeth check", requested_dates: { start_date: "2031-01-05", end_date: "2031-01-06" } };
    api.get.mockResolvedValue(response(row, second));
    render(page()); open();
    const buttons = await screen.findAllByRole("button", { name: "Review request" });
    expect(buttons[0]).toHaveAccessibleDescription("Hoof check Requested dates 2030-12-20 to 2030-12-25");
    expect(buttons[1]).toHaveAccessibleDescription("Teeth check Requested dates 2031-01-05 to 2031-01-06");
    fireEvent.click(buttons[1]);
    expect(screen.getByRole("heading", { name: "Decision for Teeth check" })).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("heading", { name: "Temporary requests" })).toHaveFocus();
  });

  test("services and care changes are listed apart, each with its own decision", async () => {
    const care = { ...row, id: "care1", kind: "care_change", requested: "Night turnout" };
    api.get.mockResolvedValue(response(row, care));
    render(page()); open();
    const services = within(await screen.findByRole("list", { name: "Pending service requests" }));
    expect(services.getByText("Hoof check")).toBeInTheDocument();
    expect(services.queryByText("Night turnout")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "View pending care changes" }));
    expect(screen.getByRole("heading", { name: "Pending care changes" })).toHaveFocus();
    const changes = within(screen.getByRole("list", { name: "Pending care changes" }));
    expect(changes.queryByText("Hoof check")).toBeNull();
    fireEvent.click(changes.getByRole("button", { name: "Night turnout" }));
    const form = screen.getByRole("form", { name: "Decide temporary care change" });
    expect(within(form).getAllByRole("option").map(option => option.value)).toEqual(["", "send_to_care_approval", "decline"]);
    change(form, "Decision", "send_to_care_approval");
    expect(form).toHaveTextContent("It doesn't change the horse's care instructions, tasks or medication.");
    api.post.mockResolvedValue({ status: 200, data: {} });
    await act(async () => send(form));
    expect(api.post.mock.calls.map(([url]) => url)).toEqual([path + "/care1/decision"]);
  });
});
