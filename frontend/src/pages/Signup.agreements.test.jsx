// #1587 PR 1: the sign-up page sends the Terms of Service and Privacy Policy versions it shows beside the two boxes,
// and the server records those versions. When the server answers that they aren't the current ones (only with
// IDENTITY_FEATURES=account_terms on), nothing was created: the page says so, clears both boxes and stays on the step
// that holds them. On the web it says to reload and links to this page, since re-ticking the boxes would send the same
// versions again; in the native app, which bundles this page and its versions, a reload changes nothing, so it says to
// update the app.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB } from "./Signup";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative() }));

// The server's words, for clients that predate this answer.
const CHANGED = "We couldn't confirm you were shown the current Terms of Service and Privacy Policy. Reload the page, or update the app, to read them, then agree again.";

beforeEach(() => {
  mockNative.mockReturnValue(false);
  api.get.mockReset();
  api.post.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({
    data: url === "/auth/signup/profile-types" ? { profile_types: [], birthdate_required: false } : [] }));
});

// A horse owner (the first profile type, not a limited one) fills the account step, then every profile field.
const toTheBoxes = async () => {
  render(<MemoryRouter initialEntries={["/signup?role=horse_owner"]}><Signup /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Owner" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  const step = await screen.findByTestId("signup-step-profile");
  step.querySelectorAll('[data-testid^="signup-profile-"]').forEach((el) => {
    if (el.tagName === "SELECT") {
      const option = Array.from(el.options).find((o) => o.value);
      fireEvent.change(el, { target: { value: option.value } });
    } else if (el.type === "checkbox") {
      if (!el.checked) fireEvent.click(el);
    } else if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
      fireEvent.change(el, { target: { value: el.type === "number" ? "5" : "Test value" } });
    }
  });
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
};

const createAccount = () => fireEvent.click(screen.getAllByTestId("signup-step-next").slice(-1)[0]);

test("the request carries the two versions the boxes show", async () => {
  api.post.mockReturnValue(new Promise(() => {}));   // the account step is all this test reads
  await toTheBoxes();
  const consent = screen.getByTestId("signup-consent");
  expect(consent).toHaveTextContent(`(version ${TERMS_VERSION})`);
  expect(consent).toHaveTextContent(`(version ${PRIVACY_VERSION})`);
  createAccount();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
  const [, payload] = api.post.mock.calls.find(([url]) => url === "/auth/signup");
  expect(payload).toMatchObject({
    accept_terms: true, accept_privacy: true, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
  });
});

test("on the web a version change clears both boxes, keeps the step and links to a reload", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "legal_versions_changed", message: CHANGED, terms_version: "2027-01-01", privacy_version: "2027-01-01",
  } } } });
  await toTheBoxes();
  createAccount();
  const error = await screen.findByTestId("signup-error");
  expect(error).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(error).not.toHaveTextContent("update the app");
  const reload = screen.getByTestId("signup-error-next");
  expect(reload).toHaveTextContent("Reload this page");
  expect(reload).toHaveAttribute("href", "/signup?role=horse_owner");
  expect(screen.getByTestId("signup-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).not.toBeChecked();
  expect(screen.getByTestId("signup-step-profile")).toBeInTheDocument();
});

test("in the native app a version change says to update the app, not to reload", async () => {
  mockNative.mockReturnValue(true);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "legal_versions_changed", message: CHANGED, terms_version: "2027-01-01", privacy_version: "2027-01-01",
  } } } });
  await toTheBoxes();
  createAccount();
  const error = await screen.findByTestId("signup-error");
  expect(error).toHaveTextContent(LEGAL_VERSIONS_CHANGED_IN_APP);
  expect(error).not.toHaveTextContent("Reload");
  expect(screen.queryByTestId("signup-error-next")).toBeNull();
  expect(LEGAL_VERSIONS_CHANGED_IN_APP).toMatch(/update the app/i);
  expect(screen.getByTestId("signup-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).not.toBeChecked();
});

test("any other refusal leaves the boxes as the person set them", async () => {
  api.post.mockRejectedValue({ response: { status: 400, data: { detail: "Email already registered" } } });
  await toTheBoxes();
  createAccount();
  expect(await screen.findByTestId("signup-error")).toHaveTextContent("Email already registered");
  expect(screen.queryByTestId("signup-error-next")).toBeNull();
  expect(screen.getByTestId("signup-accept-terms")).toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).toBeChecked();
});
