// FF-02-R009: with IDENTITY_FEATURES=account_terms on, GET /invites/verify names the Terms and Privacy versions the
// accept checks. A page that shows an older version says so as the invitation opens, before anything is sent, with the
// words a refusal brings (and on the web a reload); the boxes stay, and the server still checks at submit. The link is
// read again when the tab comes back into view. A page newer than the server, or a read that names no versions,
// changes nothing here.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AcceptInvite from "./AcceptInvite";
import { LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB } from "./Signup";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: (s) => s }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => mockNative() }));

const NEWER = { terms_version: "2099-01-01", privacy_version: "2099-01-02" };
const OLDER = { terms_version: "2000-01-01", privacy_version: "2000-01-02" };
let served = null;
const invite = () => ({ data: { email: "new@example.com", role: "horse_owner", full_name: "New", invited_by_name: "Admin",
  expires_at: "2026-12-31", barn: { name: "Barn" }, terms_required: true, ...(served || {}) } });
const show = () => render(<MemoryRouter initialEntries={["/accept-invite?token=t1"]}><AcceptInvite /></MemoryRouter>);
const reads = () => api.get.mock.calls.filter(([url]) => url.startsWith("/invites/verify")).length;
const comeBack = () => act(() => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.dispatchEvent(new Event("visibilitychange"));
});

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); mockNative.mockReturnValue(false); served = null;
  api.get.mockImplementation(() => Promise.resolve(invite()));
});

test("a page that shows the current pair says nothing", async () => {
  served = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
  show();
  await screen.findByTestId("accept-terms");
  expect(screen.queryByTestId("accept-terms-error")).not.toBeInTheDocument();
});

test("on the web a page that shows an older version says so as it opens, and the boxes stay", async () => {
  served = NEWER;
  show();
  const error = await screen.findByTestId("accept-terms-error");
  expect(error).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("accept-terms-reload")).toHaveAttribute("href", "/accept-invite?token=t1");
  expect(screen.getByTestId("accept-terms")).not.toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("in the app it says to update the app", async () => {
  mockNative.mockReturnValue(true);
  served = NEWER;
  show();
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_IN_APP);
  expect(screen.queryByTestId("accept-terms-reload")).not.toBeInTheDocument();
});

test("a read that names no versions, or a page newer than the server, says nothing", async () => {
  show();
  await screen.findByTestId("accept-terms");
  expect(screen.queryByTestId("accept-terms-error")).not.toBeInTheDocument();
  served = OLDER;
  comeBack();
  await waitFor(() => expect(reads()).toBe(2));
  expect(screen.queryByTestId("accept-terms-error")).not.toBeInTheDocument();
});

test("a tab that comes back after the versions changed reads the link again and says so", async () => {
  served = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
  show();
  await screen.findByTestId("accept-terms");
  served = NEWER;
  comeBack();
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(reads()).toBe(2);
});
