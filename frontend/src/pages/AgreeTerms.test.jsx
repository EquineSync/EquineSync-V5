// #1587 PR 5a: the page where a signed-in person agrees to the current Terms of Service and Privacy Policy
// (IDENTITY_FEATURES=terms_prompt). It sends the versions it shows, as sign-up does, and the server checks them. A
// refusal of those versions is handled as on sign-up: a page older than the server is shut and says to reload (on the
// web) or to update the app; a page newer than the server says to try again later and keeps the boxes.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AgreeTerms, {
  AGREE_CHANGED_IN_APP, AGREE_DONE, AGREE_INTRO_NONE, AGREE_INTRO_OLDER, AGREE_NOT_ASKED, AGREE_NOTHING,
} from "./AgreeTerms";
import { LEGAL_VERSIONS_AHEAD_IN_APP, LEGAL_VERSIONS_AHEAD_ON_WEB, LEGAL_VERSIONS_CHANGED_ON_WEB } from "./Signup";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { api } from "../lib/api";

const mockAuth = { user: null, refreshMe: jest.fn() };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative() }));

const CURRENT = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
// The server's versions differ per document, so mixing them up fails a test.
const SERVER_NEWER = { terms_version: "2027-01-01", privacy_version: "2027-02-01" };
const SERVER_OLDER = { terms_version: "2026-01-01", privacy_version: "2026-02-01" };

const open = (status) => {
  mockAuth.user = { id: "u1", role: "barn_manager", ...(status ? { terms_status: { ...CURRENT, ...status } } : {}) };
  return render(<MemoryRouter initialEntries={["/agree"]}><AgreeTerms /></MemoryRouter>);
};
const refuse = (server) => api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
  code: "legal_versions_changed", message: "The server's own words.", ...server,
} } } });
const tickBoth = () => {
  fireEvent.click(screen.getByTestId("agree-terms"));
  fireEvent.click(screen.getByTestId("agree-privacy"));
};
const submit = () => fireEvent.click(screen.getByTestId("agree-submit"));

beforeEach(() => {
  api.post.mockReset();
  mockAuth.refreshMe.mockReset();
  mockAuth.refreshMe.mockResolvedValue(null);
  mockNative.mockReturnValue(false);
});

test("someone with no agreement on record reads both versions and starts with both boxes unticked", () => {
  open({ state: "none" });
  expect(AGREE_INTRO_NONE).toBe("Please read and agree to our Terms of Service and Privacy Policy.");
  expect(screen.getByTestId("agree-intro")).toHaveTextContent(AGREE_INTRO_NONE);
  const form = screen.getByTestId("agree-form");
  expect(form).toHaveTextContent(`(version ${TERMS_VERSION})`);
  expect(form).toHaveTextContent(`(version ${PRIVACY_VERSION})`);
  expect(screen.getByTestId("agree-terms-link")).toHaveAttribute("href", "/terms");
  expect(screen.getByTestId("agree-privacy-link")).toHaveAttribute("href", "/privacy");
  expect(screen.getByTestId("agree-terms")).not.toBeChecked();
  expect(screen.getByTestId("agree-privacy")).not.toBeChecked();
  expect(screen.getByTestId("agree-submit")).toBeDisabled();
  fireEvent.click(screen.getByTestId("agree-terms"));
  expect(screen.getByTestId("agree-submit")).toBeDisabled();       // each document needs its own yes
  fireEvent.click(screen.getByTestId("agree-privacy"));
  expect(screen.getByTestId("agree-submit")).toBeEnabled();
});

test("someone who agreed to an earlier version is told the documents were updated", () => {
  open({ state: "older", agreed_terms_version: "2026-09-14", agreed_privacy_version: "2026-09-14" });
  expect(AGREE_INTRO_OLDER).toBe(
    "We've updated our Terms of Service or Privacy Policy since you agreed. Please read and agree to the current versions.");
  expect(screen.getByTestId("agree-intro")).toHaveTextContent(AGREE_INTRO_OLDER);
  expect(screen.getByTestId("agree-terms")).not.toBeChecked();
});

test("agreeing sends the versions the page shows, reads the account again and says it's done", async () => {
  api.post.mockResolvedValue({ data: { terms_status: { state: "current", ...CURRENT } } });
  open({ state: "none" });
  tickBoth();
  submit();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/terms/accept", {
    accept_terms: true, accept_privacy: true, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
  }));
  expect(await screen.findByTestId("agree-done")).toHaveTextContent(AGREE_DONE);
  expect(mockAuth.refreshMe).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("agree-continue")).toHaveAttribute("href", "/dashboard");
  expect(screen.queryByTestId("agree-form")).toBeNull();
});

test.each([
  ["has agreed to the current versions", { state: "current" }, "agree-done", () => AGREE_DONE],
  ["is a child's own login", { state: "not_asked" }, "agree-not-asked", () => AGREE_NOT_ASKED],
  ["has no status (the switch is off)", null, "agree-nothing", () => AGREE_NOTHING],
])("someone who %s is shown no boxes", (_label, status, testId, words) => {
  open(status);
  expect(screen.getByTestId(testId)).toHaveTextContent(words());
  expect(screen.queryByTestId("agree-form")).toBeNull();
  expect(screen.getByTestId("agree-continue")).toHaveAttribute("href", "/dashboard");
});

test("on the web a refusal of this page's versions clears both boxes, shuts them and links to a reload", async () => {
  refuse(SERVER_NEWER);
  open({ state: "none" });
  tickBoth();
  submit();
  const error = await screen.findByTestId("agree-error");
  expect(error).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("agree-error-next")).toHaveAttribute("href", "/agree");
  expect(screen.getByTestId("agree-terms")).not.toBeChecked();
  expect(screen.getByTestId("agree-privacy")).not.toBeChecked();
  expect(screen.getByTestId("agree-terms")).toBeDisabled();
  expect(screen.getByTestId("agree-privacy")).toBeDisabled();
  expect(screen.getByTestId("agree-submit")).toBeDisabled();
  expect(mockAuth.refreshMe).not.toHaveBeenCalled();
});

test("in the native app a refusal of this page's versions names both ways: update the app, or sign in on the web", async () => {
  mockNative.mockReturnValue(true);
  refuse(SERVER_NEWER);
  open({ state: "older" });
  tickBoth();
  submit();
  // The lead (#1587, 15 Dec): an older bundle can't load the current text, so the person updates the app or agrees on
  // the web; the words name both.
  expect(AGREE_CHANGED_IN_APP).toBe("We couldn't confirm this app shows the current Terms of Service and Privacy "
    + "Policy. Update the app, or sign in on the web, to read them and agree.");
  expect(await screen.findByTestId("agree-error")).toHaveTextContent(AGREE_CHANGED_IN_APP);
  expect(screen.queryByTestId("agree-error-next")).toBeNull();
  expect(screen.getByTestId("agree-terms")).toBeDisabled();
  expect(screen.getByTestId("agree-submit")).toBeDisabled();
});

test.each([
  ["on the web", false, () => LEGAL_VERSIONS_AHEAD_ON_WEB],
  ["in the native app", true, () => LEGAL_VERSIONS_AHEAD_IN_APP],
])("%s a refusal from a page newer than the server says to try again later and keeps the boxes", async (_l, native, words) => {
  mockNative.mockReturnValue(native);
  refuse(SERVER_OLDER);
  open({ state: "none" });
  tickBoth();
  submit();
  expect(await screen.findByTestId("agree-error")).toHaveTextContent(words());
  expect(screen.queryByTestId("agree-error-next")).toBeNull();
  expect(screen.getByTestId("agree-terms")).toBeChecked();
  expect(screen.getByTestId("agree-terms")).toBeEnabled();
  expect(screen.getByTestId("agree-submit")).toBeEnabled();
});

test("any other refusal shows the server's words and leaves the boxes as they were", async () => {
  api.post.mockRejectedValue({ response: { status: 422, data: { detail: {
    code: "agreements_required", missing: ["accept_privacy"],
    message: "Please agree to the Terms of Service and the Privacy Policy to continue.",
  } } } });
  open({ state: "none" });
  tickBoth();
  submit();
  expect(await screen.findByTestId("agree-error"))
    .toHaveTextContent("Please agree to the Terms of Service and the Privacy Policy to continue.");
  expect(screen.queryByTestId("agree-error-next")).toBeNull();
  expect(screen.getByTestId("agree-terms")).toBeChecked();
  expect(screen.getByTestId("agree-submit")).toBeEnabled();
});
