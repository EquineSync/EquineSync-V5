// #1587 PR 3: accepting an invitation asks for the Terms of Service and Privacy Policy when the server says so
// (IDENTITY_FEATURES=account_terms: GET /invites/verify answers terms_required). Two unchecked boxes, each naming the
// version shown; the acceptance sends both yeses and both versions. A refusal of the versions is handled as on sign-up
// and the agreement at sign-in: a page older than the server is shut and says to reload (on the web) or to update the
// app; a page newer than the server says to try again later and keeps the boxes. Without the switch, the form is as on
// main and sends nothing new.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { toast } from "sonner";
import AcceptInvite from "./AcceptInvite";
import {
  LEGAL_VERSIONS_AHEAD_ON_WEB, LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB,
} from "./Signup";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: (s) => s }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => mockNative() }));

const invite = (terms_required) => ({ data: { email: "new@example.com", role: "horse_owner", full_name: "New",
  invited_by_name: "Admin", expires_at: "2026-12-31", barn: { name: "Barn" },
  ...(terms_required === undefined ? {} : { terms_required }) } });
const show = () => render(<MemoryRouter initialEntries={["/accept-invite?token=t1"]}><AcceptInvite /></MemoryRouter>);
const passwords = () => {
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
};
const agree = () => {
  fireEvent.click(screen.getByTestId("accept-terms"));
  fireEvent.click(screen.getByTestId("accept-privacy"));
};
const refusal = (terms_version, privacy_version) => ({ response: { status: 409, data: { detail: {
  code: "legal_versions_changed", message: "We couldn't confirm you were shown the current Terms of Service and Privacy Policy.",
  terms_version, privacy_version } } } });

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); toast.error.mockReset(); mockNative.mockReturnValue(false);
});

test("asked: two unchecked boxes naming the versions shown, and no acceptance until both are ticked", async () => {
  api.get.mockResolvedValue(invite(true));
  show();
  const terms = await screen.findByTestId("accept-terms");
  const privacy = screen.getByTestId("accept-privacy");
  expect(terms).not.toBeChecked();
  expect(privacy).not.toBeChecked();
  expect(screen.getByTestId("accept-terms-label")).toHaveTextContent(`Terms of Service (version ${TERMS_VERSION})`);
  expect(screen.getByTestId("accept-privacy-label")).toHaveTextContent(`Privacy Policy (version ${PRIVACY_VERSION})`);
  expect(screen.getByTestId("accept-terms-link")).toHaveAttribute("href", "/terms");
  expect(screen.getByTestId("accept-privacy-link")).toHaveAttribute("href", "/privacy");
  passwords();
  expect(screen.getByTestId("accept-submit")).toBeDisabled();
  fireEvent.click(terms);
  expect(screen.getByTestId("accept-submit")).toBeDisabled();
  fireEvent.click(privacy);
  expect(screen.getByTestId("accept-submit")).not.toBeDisabled();
});

test("asked: the acceptance sends both yeses and the versions shown", async () => {
  api.get.mockResolvedValue(invite(true));
  api.post.mockResolvedValue({ data: { token: "a", refresh_token: "r", user: {} } });
  show();
  await screen.findByTestId("accept-terms");
  passwords();
  agree();
  fireEvent.submit(screen.getByTestId("accept-form"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({
    accept_terms: true, accept_privacy: true, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
  });
});

test.each([["off", false], ["an older server that doesn't say", undefined]])(
  "not asked (%s): no boxes, and nothing new is sent, as on main", async (_, flag) => {
    api.get.mockResolvedValue(invite(flag));
    api.post.mockResolvedValue({ data: { token: "a", refresh_token: "r", user: {} } });
    show();
    await screen.findByTestId("accept-form");
    expect(screen.queryByTestId("accept-terms")).toBeNull();
    expect(screen.queryByTestId("accept-privacy")).toBeNull();
    passwords();
    fireEvent.submit(screen.getByTestId("accept-form"));
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    const sent = api.post.mock.calls[0][1];
    for (const field of ["accept_terms", "accept_privacy", "terms_version", "privacy_version"]) {
      expect(sent).not.toHaveProperty(field);
    }
  });

test("on the web, a page older than the server is shut and says to reload", async () => {
  api.get.mockResolvedValue(invite(true));
  api.post.mockRejectedValue(refusal("2999-01-01", "2999-01-01"));
  show();
  await screen.findByTestId("accept-terms");
  passwords();
  agree();
  fireEvent.submit(screen.getByTestId("accept-form"));
  const alert = await screen.findByTestId("accept-terms-error");
  expect(alert).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("accept-terms-reload")).toHaveAttribute("href", "/accept-invite?token=t1");
  expect(screen.getByTestId("accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("accept-terms")).toBeDisabled();
  expect(screen.getByTestId("accept-privacy")).not.toBeChecked();
  expect(screen.getByTestId("accept-submit")).toBeDisabled();
  expect(toast.error).not.toHaveBeenCalled();
});

test("in the app, a page older than the server is shut and says to update the app", async () => {
  mockNative.mockReturnValue(true);
  api.get.mockResolvedValue(invite(true));
  api.post.mockRejectedValue(refusal("2999-01-01", "2999-01-01"));
  show();
  await screen.findByTestId("accept-terms");
  passwords();
  agree();
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_IN_APP);
  expect(screen.queryByTestId("accept-terms-reload")).toBeNull();
  expect(screen.getByTestId("accept-submit")).toBeDisabled();
});

test("a page newer than the server says to try again later and keeps the boxes", async () => {
  api.get.mockResolvedValue(invite(true));
  api.post.mockRejectedValue(refusal("2000-01-01", "2000-01-01"));
  show();
  await screen.findByTestId("accept-terms");
  passwords();
  agree();
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_AHEAD_ON_WEB);
  expect(screen.getByTestId("accept-terms")).toBeChecked();
  expect(screen.getByTestId("accept-privacy")).toBeChecked();
  expect(screen.getByTestId("accept-submit")).not.toBeDisabled();
});

test("a missing yes is answered in the server's words", async () => {
  api.get.mockResolvedValue(invite(true));
  api.post.mockRejectedValue({ response: { status: 422, data: { detail: {
    code: "agreements_required", missing: ["accept_privacy"],
    message: "Please agree to the Terms of Service and the Privacy Policy to continue." } } } });
  show();
  await screen.findByTestId("accept-terms");
  passwords();
  agree();
  fireEvent.submit(screen.getByTestId("accept-form"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "Please agree to the Terms of Service and the Privacy Policy to continue."));
  expect(screen.queryByTestId("accept-terms-error")).toBeNull();
});

test("a page that wasn't asked but is refused for the versions says to reload, and stays shut", async () => {
  // Loaded before the switch went on, or answered by an older server mid-deploy: the page sent no versions.
  api.get.mockResolvedValue(invite(false));
  api.post.mockRejectedValue(refusal(TERMS_VERSION, PRIVACY_VERSION));
  show();
  await screen.findByTestId("accept-form");
  passwords();
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("accept-terms-reload")).toHaveAttribute("href", "/accept-invite?token=t1");
  expect(screen.getByTestId("accept-submit")).toBeDisabled();
  expect(toast.error).not.toHaveBeenCalled();
});

test("another invitation opened in the same page starts with both boxes unticked", async () => {
  api.get.mockResolvedValue(invite(true));
  render(
    <MemoryRouter initialEntries={["/accept-invite?token=t1"]}>
      <Routes>
        <Route path="/accept-invite" element={<><AcceptInvite /><Link to="/accept-invite?token=t2" data-testid="next-link">next</Link></>} />
      </Routes>
    </MemoryRouter>);
  await screen.findByTestId("accept-terms");
  agree();
  expect(screen.getByTestId("accept-terms")).toBeChecked();
  fireEvent.click(screen.getByTestId("next-link"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invites/verify?token=t2"));
  expect(await screen.findByTestId("accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("accept-privacy")).not.toBeChecked();
});
