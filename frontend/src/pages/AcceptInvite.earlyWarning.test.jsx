// FF-02-R009, the early warning's follow-up (the lead's 8173044493): with IDENTITY_FEATURES=account_terms on, the
// invitation page says before it sends that it shows an older Terms or Privacy version. Two things about that warning:
// - a page-ahead answer ("try again later") gives way to it once the server has moved past the page, with the reload;
// - a send that fails for another reason (the network, say) leaves it in place.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import AcceptInvite from "./AcceptInvite";
import { LEGAL_VERSIONS_AHEAD_ON_WEB, LEGAL_VERSIONS_CHANGED_ON_WEB } from "./Signup";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => false }));

const CURRENT = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
const NEWER = { terms_version: "2099-01-01", privacy_version: "2099-01-02" };
const OLDER = { terms_version: "2000-01-01", privacy_version: "2000-01-02" };
let served = CURRENT;
const invite = () => ({ data: { email: "new@example.com", role: "horse_owner", full_name: "New", invited_by_name: "Admin",
  expires_at: "2026-12-31", barn: { name: "Barn" }, terms_required: true, ...served } });
const show = () => render(<MemoryRouter initialEntries={["/accept-invite?token=t1"]}><AcceptInvite /></MemoryRouter>);
const comeBack = () => act(() => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.dispatchEvent(new Event("visibilitychange"));
});
const send = () => {
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  if (!screen.getByTestId("accept-terms").checked) fireEvent.click(screen.getByTestId("accept-terms"));
  if (!screen.getByTestId("accept-privacy").checked) fireEvent.click(screen.getByTestId("accept-privacy"));
  fireEvent.submit(screen.getByTestId("accept-form"));
};

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); toast.error.mockReset(); served = CURRENT;
  api.get.mockImplementation(() => Promise.resolve(invite()));
});

test("a try-later answer gives way to the warning and its reload once the server has moved past the page", async () => {
  show();
  await screen.findByTestId("accept-terms");
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "legal_versions_changed", message: "refused", ...OLDER } } } });
  send();
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_AHEAD_ON_WEB);
  served = NEWER;
  comeBack();
  await waitFor(() => expect(screen.getByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB));
  expect(screen.getByTestId("accept-terms-reload")).toHaveAttribute("href", "/accept-invite?token=t1");
});

test("a send that fails for another reason leaves the warning and its reload", async () => {
  served = NEWER;
  show();
  expect(await screen.findByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  api.post.mockRejectedValue({ message: "Network Error" });
  send();
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(screen.getByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("accept-terms-reload")).toHaveAttribute("href", "/accept-invite?token=t1");
});

test("a verification already in flight cannot replace a later try-later refusal", async () => {
  show();
  await screen.findByTestId("accept-terms");
  let refuseAcceptance;
  api.post.mockImplementationOnce(() => new Promise((_, reject) => { refuseAcceptance = reject; }));
  send();

  let finishVerification;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { finishVerification = resolve; }));
  comeBack();
  expect(finishVerification).toBeDefined();
  await act(async () => {
    refuseAcceptance({ response: { status: 409, data: { detail: {
      code: "legal_versions_changed", ...OLDER } } } });
  });
  expect(screen.getByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_AHEAD_ON_WEB);
  served = NEWER;
  await act(async () => { finishVerification(invite()); });
  expect(screen.getByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_AHEAD_ON_WEB);
  expect(screen.queryByTestId("accept-terms-reload")).not.toBeInTheDocument();

  comeBack();
  await waitFor(() => expect(screen.getByTestId("accept-terms-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB));
  expect(screen.getByTestId("accept-terms-reload")).toHaveAttribute("href", "/accept-invite?token=t1");
  expect(api.post).toHaveBeenCalledTimes(1);
});
