// Limit 13 of #1778, with the real AuthProvider: once the delegate's accept is saved, a screen gated on the signed-in
// user's delegated capability (lib/permissions.js can()) shows it without a new sign-in or a reload, because the card
// has /auth/me read again. A decline reads nothing, and a reply for an account that has since changed is not applied.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import { can } from "../lib/permissions";
import DelegationCard from "./DelegationCard";

jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
// Someone who cannot delegate: the editor is off, and an answer is a plain request (as in DelegationCard.test.jsx).
// Its read is one function, as the hook's is: the card reads the list again whenever it changes.
const mockRead = (...args) => require("../lib/api").api.get(...args);
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({
  disabled: true, locked: false, pending: null, busy: false, recovery: { status: "ready" },
  read: mockRead, refreshSource: jest.fn(), capture: () => () => true,
  sourceReview: null, reviewSource: async () => false, acceptReviewedSource: () => {}, requestConfig: {},
  guardLeave: (action) => action(), execute: async () => null,
}) }));

const CAP = "incident:resolve";
const groom = (held) => ({ id: "g", full_name: "Gus Groom", role: "groom", barn_id: "barn-a", delegated_capabilities: held });
const other = { id: "o", full_name: "Olive Owner", role: "horse_owner", barn_id: "barn-a", delegated_capabilities: [] };
const offer = (extra = {}) => ({ id: "d2", from_name: "Ada", to_name: "Gus", capabilities: [CAP], starts_at: "2026-12-01", ends_at: "2026-12-09",
  reason: "Show weekend", status: "pending", live: false, lapsed: false, can_respond: true, can_withdraw: false, ...extra });
const defer = () => { let resolve; const promise = new Promise((yes) => { resolve = yes; }); return { promise, resolve }; };

function Gate() {  // a screen gated on the capability, as the incident and care screens are
  const { user, loading } = useAuth();
  return <output data-testid="gate">{loading ? "confirming account" : user ? (can(user, CAP) ? "may resolve incidents" : "may not resolve incidents") : "signed out"}</output>;
}
const mount = () => render(<AuthProvider><Gate /><DelegationCard /></AuthProvider>);
const meReads = () => api.get.mock.calls.filter(([url]) => url === "/auth/me").length;

let me, saved;
beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-g", refresh_token: "refresh-g" });
  saved = false; me = () => groom(saved ? [CAP] : []);
  jest.spyOn(api, "get").mockImplementation(async (url) => {
    if (url === "/auth/me") return { data: me() };
    if (url === "/delegations") return { data: { acceptance_required: true, can_delegate: false, active_for_me: saved ? [CAP] : [], delegable_capabilities: [],
      delegations: [saved ? offer({ status: "active", live: true, can_respond: false }) : offer()] } };
    return { data: [] };
  });
  jest.spyOn(api, "post").mockImplementation(async () => { saved = true; return { data: { id: "d2", status: "active" } }; });
});
afterEach(() => { jest.restoreAllMocks(); });

test("once the delegate accepts, a screen gated on the capability shows it, from one more read of the signed-in user", async () => {
  mount();
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
  expect(meReads()).toBe(2);
  expect(api.post).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live"));
});

test("a decline reads the signed-in user no more, and the screen stays as it was", async () => {
  api.post.mockImplementation(async () => ({ data: { id: "d2", status: "declined" } }));
  mount();
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(meReads()).toBe(1);
  expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
});

test("an accept answered 409, because it was already accepted on another tab, still shows the capability on the gated screen", async () => {
  saved = true;  // accepted elsewhere; this tab's list is older and still offers Accept
  let first = true;
  const read = api.get.getMockImplementation();
  api.get.mockImplementation(async (url) => {
    if (url === "/delegations" && first) { first = false; return { data: { acceptance_required: true, can_delegate: false, active_for_me: [], delegable_capabilities: [], delegations: [offer()] } }; }
    return read(url);
  });
  me = () => groom([]);  // this tab's session was read before the accept elsewhere
  api.post.mockImplementation(async () => { throw { response: { status: 409, data: { detail: "This delegation is not awaiting an answer" } } }; });
  mount();
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
  me = () => groom([CAP]);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
  expect(meReads()).toBe(2);
  await waitFor(() => expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live"));
});

// This one passes without the card's re-read too: it pins that the re-read the card asks for relies on AuthContext's
// own check (refreshMe keeps nothing read for an account other than the one signed in), not on anything in the card.
// api.post is spied here, so the client's own check, which refuses a response for an earlier session, is not run.
test("an accept whose answer lands after another account signed in puts nothing of the former account on the new one", async () => {
  const answer = defer();
  api.post.mockImplementation(() => answer.promise);
  let session;
  function Session() { session = useAuth(); return null; }
  render(<AuthProvider><Session /><Gate /><DelegationCard /></AuthProvider>);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  act(() => { tokens.set({ token: "access-o", refresh_token: "refresh-o" }); session.setSession(other); });
  expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
  saved = true;  // the former account's accept is saved, and a late read of /auth/me still answers for it
  await act(async () => { answer.resolve({ data: { id: "d2", status: "active" } }); });
  await act(async () => {});
  expect(session.user.id).toBe("o");
  expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
});
