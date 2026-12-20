// The three temporary-request writes that carry no command key (a request, a staff decision, a withdrawal) are never
// sent again by the client after a 401. It renews the session once (lib/api.js, _renewOnly), the write is refused as
// it was, and the screen says to select its own button again; a renewal the server refuses ends at sign-in. These run
// through the real client and its interceptors, with the server's answers given by a stand-in adapter.
import React from "react";
import axios from "axios";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as loginReturn from "../lib/loginReturn";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { activeBarn, api, sessionIdentity, tokens } from "../lib/api";
import OwnerTemporaryRequestHistory from "./OwnerTemporaryRequestHistory";
import StaffTemporaryRequests from "./StaffTemporaryRequests";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const path = "/horses/fern/temporary-requests";
const dates = { start_date: "2030-12-20", end_date: "2030-12-23" };
const owner = { id: "o1", role: "horse_owner", barn_id: "b1", minor_status: "adult" };
const staff = { id: "staff1", role: "barn_manager", barn_id: "b1" };
const pending = { id: "req-1", horse_id: "fern", barn_id: "b1", requested_by: "o1", kind: "service", status: "pending",
  requested: "Synthetic hoof check", requested_dates: dates };
const approved = { ...pending, status: "approved", decision: { by: "staff1", approved_arrangement: "Use east aisle",
  approved_dates: dates } };
const withdrawn = { ...pending, status: "withdrawn" };

const answer = (config, data, status = 200) => ({ data, status, statusText: "OK", headers: {}, config });
const unauthorized = (config) => Object.assign(new Error("Request failed with status code 401"),
  { config, response: { status: 401, data: { detail: "Could not validate credentials" } } });
let listed;   // what a read of the horse's requests answers
let writes;   // each write the server received, with what it answers
let original;
let unregister;
const owned = [{ id: "fern", name: "Fern", owned: true }];
function serve(onWrite) {
  writes = [];
  api.defaults.adapter = async (config) => {
    if (config.method === "get") {
      if (config.url.endsWith("/options")) {
        return answer(config, { horse_id: "fern", may_ask: true, why_not: null, providers: [], documents: [], max_documents: 10 });
      }
      return answer(config, { items: listed });
    }
    writes.push(config);
    return onWrite(config, writes.length);
  };
}
const renewal = (outcome) => jest.spyOn(axios, "post").mockImplementation(async (url) => {
  if (!url.endsWith("/auth/refresh")) throw new Error(`Unexpected ${url}`);
  return outcome();
});
const renewed = () => ({ data: { token: "token-2", refresh_token: "refresh-2" } });
const refused = () => { throw Object.assign(new Error("refresh expired"), { response: { status: 401 } }); };

let passed;   // the config each write's screen hands to api.post, before the client's interceptors fill anything in
beforeEach(() => {
  localStorage.clear();
  passed = jest.spyOn(api, "post");
  original = api.defaults.adapter;
  unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  activeBarn.set("b1");
  listed = [];
});
afterEach(() => {
  api.defaults.adapter = original;
  unregister();
  jest.restoreAllMocks();
  sessionIdentity.set(null);
  tokens.clear();
  activeBarn.clear();
});
// The press that sends it again carries the screen's own session version and the renew-only flag. The client checks
// that version before anything is sent (lib/api.js); were the screen to leave it out, the client would fill in
// whatever version is current then.
function expectScreenVersion() {
  const writesPassed = passed.mock.calls.map(([, , config]) => config);
  expect(writesPassed).toHaveLength(2);
  for (const config of writesPassed) {
    expect(config).toEqual(expect.objectContaining({ _renewOnly: true, _expectedSessionVersion: sessionIdentity.version() }));
  }
}
function signIn(user) {
  mockUser = user;
  sessionIdentity.set(user);
  tokens.set({ token: "token-1", refresh_token: "refresh-1" });
}

// ---- a request (OwnerTemporaryRequestSubmission) ----

async function askForService() {
  render(<OwnerTemporaryRequestHistory horses={owned} />);
  fireEvent.change(screen.getByLabelText("Horse"), { target: { value: "fern" } });
  const form = await screen.findByRole("form", { name: "Request a temporary service" });
  const change = (label, value) => fireEvent.change(within(form).getByLabelText(label), { target: { value } });
  change("Requested service", pending.requested);
  change("Start date", dates.start_date);
  change("End date", dates.end_date);
  change("Afterward", "staff_review");
  return form;
}

test("a request refused with a 401: one renewal, nothing sent again, and Submit request sends it once more", async () => {
  signIn(owner);
  const refreshing = renewal(renewed);
  serve((config, n) => { if (n === 1) throw unauthorized(config); listed = [pending]; return answer(config, pending, 201); });
  const form = await askForService();
  fireEvent.submit(form);
  expect(await screen.findByRole("alert")).toHaveTextContent("Your sign-in was renewed and the request was not submitted. Select Submit request again.");
  expect(refreshing).toHaveBeenCalledTimes(1);
  expect(writes).toHaveLength(1);
  expect(tokens.getAccess()).toBe("token-2");
  const button = screen.getByRole("button", { name: "Submit request" });
  await waitFor(() => expect(button).toHaveFocus());
  fireEvent.submit(screen.getByRole("form", { name: "Request a temporary service" }));
  expect(await screen.findByText("Request confirmed in history.")).toBeInTheDocument();
  expect(writes).toHaveLength(2);
  expect(writes[1].data).toBe(writes[0].data);   // what was typed, sent as it was
  expect(writes[1].headers.Authorization).toBe("Bearer token-2");
  expectScreenVersion();
  expect(refreshing).toHaveBeenCalledTimes(1);
});

test("a request whose renewal the server refuses ends at sign-in, and is not sent again", async () => {
  signIn(owner);
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  renewal(refused);
  serve((config) => { throw unauthorized(config); });
  fireEvent.submit(await askForService());
  await waitFor(() => expect(redirect).toHaveBeenCalledTimes(1));
  expect(writes).toHaveLength(1);
  expect(tokens.getAccess()).toBeNull();
});

// ---- a staff decision (StaffTemporaryRequestDecision) ----

async function decide() {
  render(<StaffTemporaryRequests horses={[{ id: "fern", name: "Fern", barn_id: "b1" }]} />);
  fireEvent.change(screen.getByLabelText("Horse"), { target: { value: "fern" } });
  fireEvent.click(screen.getByRole("button", { name: "View pending requests" }));
  fireEvent.click(await screen.findByRole("button", { name: "Review request" }));
  const form = screen.getByRole("form", { name: "Decide temporary service request" });
  fireEvent.change(within(form).getByLabelText("Decision"), { target: { value: "approve" } });
  fireEvent.change(within(form).getByLabelText("Approved arrangement"), { target: { value: "Use east aisle" } });
  return form;
}

test("a decision refused with a 401: one renewal, nothing sent again, and Record decision records it once more", async () => {
  signIn(staff);
  listed = [pending];
  const refreshing = renewal(renewed);
  serve((config, n) => { if (n === 1) throw unauthorized(config); listed = [approved]; return answer(config, approved); });
  const form = await decide();
  const pressed = within(form).getByRole("button", { name: "Record decision" });
  pressed.focus();
  // A browser drops focus from the button when its fieldset is disabled for the send. jsdom keeps it there, and blur()
  // does nothing to a disabled button, so focus leaves it just before the press, as it would just after.
  act(() => pressed.blur());
  fireEvent.submit(form);
  expect(document.body).toHaveFocus();
  expect(await screen.findByText("Your sign-in was renewed and the decision was not recorded. Select Record decision again.")).toBeInTheDocument();
  expect(refreshing).toHaveBeenCalledTimes(1);
  expect(writes).toHaveLength(1);
  const button = screen.getByRole("button", { name: "Record decision" });
  await waitFor(() => expect(button).toHaveFocus());
  expect(within(form).getByLabelText("Approved arrangement")).toHaveValue("Use east aisle");
  fireEvent.submit(form);
  expect(await screen.findByText("Recorded decision: Approved")).toBeInTheDocument();
  expect(writes).toHaveLength(2);
  expect(writes[1].data).toBe(writes[0].data);
  expect(writes[1].headers.Authorization).toBe("Bearer token-2");
  expectScreenVersion();
});

test("a decision whose renewal the server refuses ends at sign-in, and is not sent again", async () => {
  signIn(staff);
  listed = [pending];
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  renewal(refused);
  serve((config) => { throw unauthorized(config); });
  fireEvent.submit(await decide());
  await waitFor(() => expect(redirect).toHaveBeenCalledTimes(1));
  expect(writes).toHaveLength(1);
});

// ---- a withdrawal (useOwnerRequestWithdrawal) ----

async function withdrawal() {
  render(<OwnerTemporaryRequestHistory horses={owned} />);
  fireEvent.change(screen.getByLabelText("Horse"), { target: { value: "fern" } });
  return screen.findByRole("button", { name: "Withdraw request" });
}

test("a withdrawal refused with a 401: one renewal, nothing sent again, and Withdraw request withdraws it once more", async () => {
  signIn(owner);
  listed = [pending];
  const refreshing = renewal(renewed);
  serve((config, n) => { if (n === 1) throw unauthorized(config); listed = [withdrawn]; return answer(config, withdrawn); });
  const button = await withdrawal();
  button.focus();
  fireEvent.click(button);   // the button goes while the withdrawal sends, and focus falls to the page
  expect(await screen.findByText("Your sign-in was renewed and the request was not withdrawn. Select Withdraw request again.")).toBeInTheDocument();
  expect(refreshing).toHaveBeenCalledTimes(1);
  expect(writes).toHaveLength(1);
  const again = screen.getByRole("button", { name: "Withdraw request" });
  await waitFor(() => expect(again).toHaveFocus());
  fireEvent.click(again);
  expect(await screen.findByText("Withdrawal confirmed in history.")).toBeInTheDocument();
  expect(writes).toHaveLength(2);
  expect(writes[1].url).toBe(`${path}/req-1/withdraw`);
  expect(writes[1].headers.Authorization).toBe("Bearer token-2");
  expectScreenVersion();
});

test("a withdrawal whose renewal the server refuses ends at sign-in, and is not sent again", async () => {
  signIn(owner);
  listed = [pending];
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  renewal(refused);
  serve((config) => { throw unauthorized(config); });
  fireEvent.click(await withdrawal());
  await waitFor(() => expect(redirect).toHaveBeenCalledTimes(1));
  expect(writes).toHaveLength(1);
});
