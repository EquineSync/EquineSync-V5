import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { api, tokens, sessionIdentity } from "../lib/api";
import ProfileMenu from "./ProfileMenu";
import LoginRedirect from "./LoginRedirect";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  tokens: { getAccess: jest.fn(), getRefresh: jest.fn(), clear: jest.fn(), set: jest.fn() },
  activeBarn: { get: jest.fn(), clear: jest.fn() },
  sessionIdentity: { get: jest.fn(), set: jest.fn() },
}));
jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));

const member = { id: "actor-a", full_name: "Audit Author", role: "barn_owner", barn_id: "barn-a" };
let flush, seal, submit, discard, session;
function Editor() {
  const recovery = useInputRecovery();
  React.useEffect(() => recovery.register("private-invoice", {
    label: "Private invoice", dirty: () => true, flush, submit, discard,
  }), [recovery]);
  React.useEffect(() => registerRecoveryLifecycle({ seal }), []);
  return <input aria-label="Private invoice input" defaultValue="1." />;
}
function ProtectedPage() {
  const auth = useAuth(); session = auth;
  if (auth.loading) return <p>Loading account</p>;
  if (!auth.user) return <LoginRedirect />;
  return <><ProfileMenu /><Editor /></>;
}
function Location() { return <output data-testid="location">{useLocation().pathname}</output>; }
const mount = () => render(<MemoryRouter initialEntries={["/billing"]}><AuthProvider><InputRecoveryProvider>
  <Routes><Route path="/billing" element={<ProtectedPage />} /><Route path="/login" element={<h1>Sign in</h1>} /></Routes><Location />
</InputRecoveryProvider></AuthProvider></MemoryRouter>);
beforeAll(() => {
  window.PointerEvent = MouseEvent;
  HTMLElement.prototype.hasPointerCapture = () => false;
  HTMLElement.prototype.setPointerCapture = () => {};
  HTMLElement.prototype.releasePointerCapture = () => {};
  HTMLElement.prototype.scrollIntoView = () => {};
});
beforeEach(() => {
  jest.clearAllMocks();
  window.matchMedia = jest.fn(() => ({ matches: false, addEventListener: jest.fn(), removeEventListener: jest.fn() }));
  tokens.getAccess.mockReturnValue("synthetic-access"); tokens.getRefresh.mockReturnValue("synthetic-refresh");
  api.get.mockResolvedValue({ data: member }); api.post.mockResolvedValue({ data: { ok: true } });
  sessionIdentity.get.mockReturnValue({ userId: member.id });
  flush = jest.fn(async () => true); seal = jest.fn(async () => true);
  submit = jest.fn(async () => true); discard = jest.fn(async () => true);
});
async function openSignout() {
  const interaction = userEvent.setup();
  await interaction.click(await screen.findByRole("button", { name: "Open profile menu" }));
  await interaction.click(screen.getByRole("menuitem", { name: "Sign out" }));
  expect(await screen.findByRole("alertdialog")).toBeVisible();
  return interaction;
}

test("actual auth sign-out Save completes once without another draft dialog over login", async () => {
  mount(); const interaction = await openSignout();
  await interaction.click(screen.getByRole("button", { name: "Save draft", exact: true }));
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/login"));
  expect(screen.getByRole("heading", { name: "Sign in" })).toBeVisible();
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(flush).toHaveBeenCalledTimes(1); expect(seal).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/auth/logout", { refresh_token: "synthetic-refresh" });
  expect(tokens.clear).toHaveBeenCalledTimes(1);
  expect(submit).not.toHaveBeenCalled(); expect(discard).not.toHaveBeenCalled();
});

test("actor loss closes the prior decision and late private save cannot sign out another session", async () => {
  let finish; flush.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  mount(); const interaction = await openSignout();
  await interaction.click(screen.getByRole("button", { name: "Save draft", exact: true }));
  expect(flush).toHaveBeenCalledTimes(1);
  act(() => session.setSession(null));
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/login"));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  await act(async () => finish(true));
  expect(api.post).not.toHaveBeenCalled(); expect(tokens.clear).not.toHaveBeenCalled();
  expect(seal).not.toHaveBeenCalled(); expect(submit).not.toHaveBeenCalled(); expect(discard).not.toHaveBeenCalled();
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

test("actual auth Stay retains the account and unfinished input without saving or signing out", async () => {
  mount(); const interaction = await openSignout();
  await interaction.click(screen.getByRole("button", { name: "Stay", exact: true }));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent("/billing");
  expect(screen.getByRole("textbox", { name: "Private invoice input" })).toHaveValue("1.");
  expect(session.user.id).toBe(member.id);
  expect(flush).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(tokens.clear).not.toHaveBeenCalled(); expect(submit).not.toHaveBeenCalled(); expect(discard).not.toHaveBeenCalled();
});

test("failed private Save keeps the actual session and input in place", async () => {
  flush.mockRejectedValue(new Error("Private save unavailable"));
  mount(); const interaction = await openSignout();
  await interaction.click(screen.getByRole("button", { name: "Save draft", exact: true }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Private save unavailable");
  expect(screen.getByTestId("location")).toHaveTextContent("/billing");
  expect(screen.getByRole("textbox", { name: "Private invoice input" })).toHaveValue("1.");
  expect(session.user.id).toBe(member.id);
  expect(api.post).not.toHaveBeenCalled(); expect(tokens.clear).not.toHaveBeenCalled();
  expect(seal).not.toHaveBeenCalled(); expect(submit).not.toHaveBeenCalled(); expect(discard).not.toHaveBeenCalled();
});

test.each(["resolve", "reject"])("old account save %s cannot affect the next account's newly registered decision", async (outcome) => {
  let finish, fail;
  const originalFlush = flush;
  originalFlush.mockImplementation(() => new Promise((resolve, reject) => { finish = resolve; fail = reject; }));
  mount(); const interaction = await openSignout();
  await interaction.click(screen.getByRole("button", { name: "Save draft", exact: true }));
  flush = jest.fn(async () => true);
  act(() => session.setSession({ ...member, id: "actor-b", full_name: "Next Author" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  const nextInteraction = await openSignout();
  await act(async () => outcome === "resolve" ? finish(true) : fail(new Error("Old account save failed")));
  expect(screen.getByRole("alertdialog")).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(session.user.id).toBe("actor-b");
  expect(api.post).not.toHaveBeenCalled(); expect(tokens.clear).not.toHaveBeenCalled();
  await nextInteraction.click(screen.getByRole("button", { name: "Save draft", exact: true }));
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/login"));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(originalFlush).toHaveBeenCalledTimes(1); expect(flush).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(1); expect(tokens.clear).toHaveBeenCalledTimes(1);
  expect(submit).not.toHaveBeenCalled(); expect(discard).not.toHaveBeenCalled();
});
