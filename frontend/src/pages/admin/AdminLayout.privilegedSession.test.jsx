// P01-D (D-03): the admin shell reacts to the server's privileged-session verdict
// (the X-Privileged-Session header on a refused request, or the sign-in's own
// state from /auth/me): enrolment, step-up, or sign in again. It never retries
// the refused request and never substitutes a remembered device.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockUser;
const mockLogout = jest.fn();
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), interceptors: { response: { use: jest.fn(() => 7), eject: jest.fn() } } },
  parseDate: (iso) => new Date(iso),
}));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, loading: false, logout: mockLogout }) }));
jest.mock("./AdminSidebar", () => () => <nav data-testid="sidebar" />);
jest.mock("./AdminTopbar", () => () => <header data-testid="topbar" />);
jest.mock("../../components/MfaCard", () => () => <div data-testid="mfa-card">enrol here</div>);
import { api } from "../../lib/api";
import AdminLayout, { PRIVILEGED_SESSION_EVENT } from "./AdminLayout";

const PLATFORM = { id: "es-platform", role: "horse_owner", platform_role: "platform_admin", email: "p@equinesync.test" };

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); mockLogout.mockReset(); mockLogout.mockResolvedValue(true);
  api.get.mockResolvedValue({ data: { status: "ok", audit: { degraded: false, failures_in_window: 0, window_seconds: 600 } } });
  mockUser = { ...PLATFORM, privileged_session: { ok: true, code: null } };
});

const signal = (code) => act(() => { window.dispatchEvent(new CustomEvent(PRIVILEGED_SESSION_EVENT, { detail: { code } })); });

test("an ok session renders the shell and installs the response interceptor", async () => {
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  expect(await screen.findByTestId("admin-layout-shell")).toBeInTheDocument();
  expect(api.interceptors.response.use).toHaveBeenCalled();
});

test("enrolment required (from /auth/me) shows the enrolment panel instead of the shell", async () => {
  mockUser = { ...PLATFORM, privileged_session: { ok: false, code: "enrolment_required" } };
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  expect(screen.getByTestId("admin-enrolment-required")).toHaveTextContent("Set up your authenticator app");
  expect(screen.getByTestId("admin-enrolment-required")).toHaveTextContent("A remembered device never substitutes");
  expect(screen.getByTestId("mfa-card")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-layout-shell")).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/admin/portal/health");
  // "Sign in again with a code" ends this sign-in through the auth context (R-465-05).
  fireEvent.click(screen.getByTestId("admin-enrolment-signin"));
  await waitFor(() => expect(mockLogout).toHaveBeenCalledTimes(1));
});

test.each([
  ["expired_idle", "30 minutes without activity"],
  ["expired_absolute", "12-hour limit"],
  ["revoked", "has ended"],
  ["mfa_not_proven", "did not complete the second factor"],
  ["no_session", "no admin session"],
])("%s from a refused request shows sign in again with a redirect back", async (code, text) => {
  render(<MemoryRouter initialEntries={["/admin/portal/billing"]}><AdminLayout /></MemoryRouter>);
  await screen.findByTestId("admin-layout-shell");
  signal(code);
  const notice = await screen.findByTestId("admin-session-ended");
  expect(notice).toHaveAttribute("data-code", code);
  expect(notice).toHaveTextContent(text);
  expect(notice).toHaveTextContent("Your ordinary account access is unaffected");
  expect(screen.queryByTestId("admin-layout-shell")).toBeNull();
  // "Sign in again" is a real sign-out (the refused session ends; the layout's
  // unauthenticated branch then sends the person to the login page), not a
  // link that would restore the same refused session (R-465-05).
  expect(screen.getByTestId("admin-session-ended-signin").tagName).toBe("BUTTON");
  fireEvent.click(screen.getByTestId("admin-session-ended-signin"));
  await waitFor(() => expect(mockLogout).toHaveBeenCalledTimes(1));
});

test("a sign-out the dirty-work guard refuses keeps the notice up with the reason", async () => {
  mockLogout.mockResolvedValue(false);
  render(<MemoryRouter initialEntries={["/admin/portal/billing"]}><AdminLayout /></MemoryRouter>);
  await screen.findByTestId("admin-layout-shell");
  signal("expired_idle");
  fireEvent.click(await screen.findByTestId("admin-session-ended-signin"));
  expect(await screen.findByTestId("admin-session-ended-signin-error")).toHaveTextContent("could not be ended yet");
  expect(screen.getByTestId("admin-session-ended")).toBeInTheDocument();
});

test("the interceptor turns the exposed response header into the shell's signal", async () => {
  render(<MemoryRouter initialEntries={["/admin/portal/billing"]}><AdminLayout /></MemoryRouter>);
  await screen.findByTestId("admin-layout-shell");
  // The error handler registered on api.interceptors.response receives the
  // refused response; axios lower-cases header names, as the browser exposes them (R-465-06).
  const onError = api.interceptors.response.use.mock.calls[0][1];
  const refused = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Step-up verification required" } } };
  await act(async () => { await onError(refused).catch(() => null); });
  expect(await screen.findByTestId("admin-step-up")).toBeInTheDocument();
});

test("step-up required opens the dialog over the shell; a code verifies through /auth/mfa/step-up; the action is not retried", async () => {
  api.post.mockResolvedValue({ data: { verified: true, step_up_at: "2026-10-19T15:00:00+00:00", valid_until: "2026-10-19T15:10:00+00:00", recovery_code_used: false } });
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  await screen.findByTestId("admin-layout-shell");
  signal("step_up_required");
  const dialog = await screen.findByTestId("admin-step-up");
  expect(dialog).toHaveAttribute("role", "dialog");
  expect(screen.getByTestId("admin-layout-shell")).toBeInTheDocument();
  expect(screen.getByTestId("admin-step-up-submit")).toBeDisabled();
  fireEvent.change(screen.getByTestId("admin-step-up-code"), { target: { value: " 123456 " } });
  fireEvent.click(screen.getByTestId("admin-step-up-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/step-up", { code: "123456" }));
  expect(await screen.findByTestId("admin-step-up-verified")).toHaveTextContent("Repeat the action you were doing");
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByTestId("admin-step-up-done"));
  await waitFor(() => expect(screen.queryByTestId("admin-step-up")).toBeNull());
});

test("a wrong step-up code shows the server's message and keeps the dialog", async () => {
  api.post.mockRejectedValue({ response: { status: 401, data: { detail: "That code did not match" } } });
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  await screen.findByTestId("admin-layout-shell");
  signal("step_up_required");
  await screen.findByTestId("admin-step-up");
  fireEvent.change(screen.getByTestId("admin-step-up-code"), { target: { value: "000000" } });
  fireEvent.click(screen.getByTestId("admin-step-up-submit"));
  expect(await screen.findByTestId("admin-step-up-error")).toHaveTextContent("That code did not match");
  expect(screen.getByTestId("admin-step-up")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("admin-step-up-cancel"));
  await waitFor(() => expect(screen.queryByTestId("admin-step-up")).toBeNull());
});

test("a customer account still sees the forbidden page, not a session notice", () => {
  mockUser = { id: "c", role: "horse_owner", email: "c@x.test" };
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  expect(screen.getByTestId("admin-forbidden")).toBeInTheDocument();
});
