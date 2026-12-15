// #1587 PR 1: the sign-up page sends the Terms of Service and Privacy Policy versions it shows beside the two boxes,
// and the server records those versions. When the server answers that they aren't the current ones (only with
// IDENTITY_FEATURES=account_terms on), nothing was created: the page says so, clears both boxes and stays on the step
// that holds them. On the web it says to reload and links to this page, since re-ticking the boxes would send the same
// versions again; in the native app, which bundles this page and its versions, a reload changes nothing, so it says to
// update the app.
// The lead's addition (#1587, 15 Dec): the reload loads the current documents, and the page keeps what the person typed,
// except the password. Here the bundle's versions are older than the server's: the refusal names newer ones.
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import {
  LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB, SIGNUP_KEPT_KEY, SIGNUP_KEPT_MAX_AGE_MS, SIGNUP_KEPT_NOTE,
} from "./Signup";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative() }));

// The server's words, for clients that predate this answer.
const CHANGED = "We couldn't confirm you were shown the current Terms of Service and Privacy Policy. Reload the page, or update the app, to read them, then agree again.";

beforeEach(() => {
  window.sessionStorage.clear();
  mockNative.mockReturnValue(false);
  api.get.mockReset();
  api.post.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({
    data: url === "/auth/signup/profile-types" ? { profile_types: [], birthdate_required: false } : [] }));
});

// A horse owner (the first profile type, not a limited one) fills the account step, then every profile field.
const PAGE = "/signup?role=horse_owner";
const open = (path = PAGE) => render(<MemoryRouter initialEntries={[path]}><Signup /></MemoryRouter>);

const toTheBoxes = async () => {
  open();
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Owner" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  fillProfile(await screen.findByTestId("signup-step-profile"));
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
};

function fillProfile(step) {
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
}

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

// The server's versions are newer than this bundle's.
const refuseVersions = () => api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
  code: "legal_versions_changed", message: CHANGED, terms_version: "2027-01-01", privacy_version: "2027-01-01",
} } } });
const keptRaw = () => window.sessionStorage.getItem(SIGNUP_KEPT_KEY);
const value = (id) => screen.getByTestId(id).value;
// What a refused page kept, written as the page writes it.
const keptEntry = (over = {}) => JSON.stringify({
  path: PAGE, saved_at: Date.now(),
  form: { first_name: "Ada", last_name: "Owner", email: "ada@example.test", phone: "5555550100", country: "United States",
    state: "Missouri", location: "", birthdate: "" },
  profile: {},
  ...over,
});

test("on the web a version refusal keeps what was typed for the reload, never the password or the boxes", async () => {
  refuseVersions();
  await toTheBoxes();
  createAccount();
  await screen.findByTestId("signup-error");
  const raw = keptRaw();
  expect(raw).not.toBeNull();
  expect(raw).not.toContain("securepass1");
  const kept = JSON.parse(raw);
  expect(kept.path).toBe(PAGE);
  expect(kept.form).toMatchObject({
    first_name: "Ada", last_name: "Owner", email: "ada@example.test", phone: "5555550100", state: "Missouri",
  });
  expect(Object.keys(kept.form)).not.toEqual(expect.arrayContaining(["password"]));
  ["password", "accept_terms", "accept_privacy", "role"].forEach((k) => expect(kept.form).not.toHaveProperty(k));
  expect(Object.values(kept.profile)).toContain("Test value");
});

test("the reloaded page fills in what was kept, asks for the password again and leaves both boxes unticked", async () => {
  refuseVersions();
  await toTheBoxes();
  createAccount();
  await screen.findByTestId("signup-error");
  const keptProfile = JSON.parse(keptRaw()).profile;
  cleanup();                                       // the reload: a fresh page, which reads the kept entry once
  api.post.mockReset();
  api.post.mockReturnValue(new Promise(() => {}));
  open();
  await screen.findByTestId("signup-kept-note");
  expect(screen.getByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_NOTE);
  expect(SIGNUP_KEPT_NOTE).toMatch(/except your password/);
  expect(keptRaw()).toBeNull();
  expect(screen.getByTestId("signup-step-account")).toBeInTheDocument();
  expect(value("signup-first-name")).toBe("Ada");
  expect(value("signup-last-name")).toBe("Owner");
  expect(value("signup-email")).toBe("ada@example.test");
  expect(value("signup-phone")).toBe("5555550100");
  expect(value("signup-state")).toBe("Missouri");
  expect(value("signup-password")).toBe("");
  expect(value("signup-password-confirm")).toBe("");
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass2" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass2" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await screen.findByTestId("signup-step-profile");
  expect(screen.getByTestId("signup-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).not.toBeChecked();
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  createAccount();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
  const [, payload] = api.post.mock.calls.find(([url]) => url === "/auth/signup");
  expect(payload).toMatchObject({
    email: "ada@example.test", full_name: "Ada Owner", phone: "5555550100", state: "Missouri", password: "securepass2",
    accept_terms: true, accept_privacy: true, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
    profile: keptProfile,
  });
});

test("in the native app a version refusal keeps nothing, since no reload follows", async () => {
  mockNative.mockReturnValue(true);
  refuseVersions();
  await toTheBoxes();
  createAccount();
  await screen.findByTestId("signup-error");
  expect(keptRaw()).toBeNull();
});

test("any other refusal keeps nothing", async () => {
  api.post.mockRejectedValue({ response: { status: 400, data: { detail: "Email already registered" } } });
  await toTheBoxes();
  createAccount();
  await screen.findByTestId("signup-error");
  expect(keptRaw()).toBeNull();
});

test("what was kept for another sign-up is not filled in, and is not kept", async () => {
  window.sessionStorage.setItem(SIGNUP_KEPT_KEY, keptEntry({ path: "/signup?role=rider" }));
  open();
  await screen.findByTestId("signup-step-account");
  expect(keptRaw()).toBeNull();
  expect(value("signup-first-name")).toBe("");
  expect(screen.queryByTestId("signup-kept-note")).toBeNull();
});

test("what was kept too long ago is not filled in", async () => {
  window.sessionStorage.setItem(SIGNUP_KEPT_KEY, keptEntry({ saved_at: Date.now() - SIGNUP_KEPT_MAX_AGE_MS - 1000 }));
  open();
  await screen.findByTestId("signup-step-account");
  expect(keptRaw()).toBeNull();
  expect(value("signup-first-name")).toBe("");
  expect(screen.queryByTestId("signup-kept-note")).toBeNull();
});

test("a kept entry never fills the password, the boxes or the role", async () => {
  window.sessionStorage.setItem(SIGNUP_KEPT_KEY, keptEntry({ form: {
    first_name: "Ada", password: "leaked-pass", accept_terms: true, accept_privacy: true, role: "rider",
  } }));
  open();
  await screen.findByTestId("signup-kept-note");
  expect(value("signup-first-name")).toBe("Ada");
  expect(value("signup-password")).toBe("");
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Owner" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  fillProfile(await screen.findByTestId("signup-step-profile"));
  expect(screen.getByTestId("signup-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).not.toBeChecked();
  api.post.mockReturnValue(new Promise(() => {}));
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  createAccount();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
  const [, payload] = api.post.mock.calls.find(([url]) => url === "/auth/signup");
  expect(payload).toMatchObject({ role: "horse_owner", password: "securepass1" });
});

test.each([
  ["an entry that isn't JSON", () => window.sessionStorage.setItem(SIGNUP_KEPT_KEY, "{not json")],
  ["storage that refuses to be read", () => jest.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  })],
])("%s leaves the page as it was", async (_label, arrange) => {
  arrange();
  try {
    open();
    await screen.findByTestId("signup-step-account");
    expect(value("signup-first-name")).toBe("");
    expect(screen.queryByTestId("signup-kept-note")).toBeNull();
  } finally {
    jest.restoreAllMocks();
  }
});

test("storage that refuses a write still shows the refusal and its reload", async () => {
  const setItem = jest.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
  try {
    refuseVersions();
    await toTheBoxes();
    createAccount();
    expect(await screen.findByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
    expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
    expect(setItem).toHaveBeenCalled();
  } finally {
    jest.restoreAllMocks();
  }
});
