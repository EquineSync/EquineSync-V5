// #1587 PR 1: the sign-up page sends the Terms of Service and Privacy Policy versions it shows beside the two boxes,
// and the server records those versions. When the server answers that they aren't the current ones (only with
// IDENTITY_FEATURES=account_terms on), nothing was created: the page says so, clears both boxes and stays on the step
// that holds them. On the web it says to reload and links to this page, since re-ticking the boxes would send the same
// versions again; in the native app, which bundles this page and its versions, a reload changes nothing, so it says to
// update the app.
// The lead's addition (#1587, 15 Dec): load the current page before asking again, and keep what the person typed, except
// the password. Here the bundle's versions are older than the server's: the refusal names newer ones, and a reload is
// a fresh page whose bundle may show them (mockBundle) or may not. A page newer than the server (deployed first) is
// told the server hasn't caught up: nothing on the page can help, so it isn't shut, and what was typed is kept too.
// What is kept is for the reload only: leaving sign-up within the app forgets it (a shared computer's next visitor).
// The server's two versions differ, so a test fails if the page mixes up the Terms and the Privacy Policy.
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import {
  LEGAL_VERSIONS_AHEAD_IN_APP, LEGAL_VERSIONS_AHEAD_ON_WEB, LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB,
  SIGNUP_KEPT_KEY, SIGNUP_KEPT_MAX_AGE_MS, SIGNUP_KEPT_NOTE, SIGNUP_KEPT_PASSWORD_NOTE, __forgetRefusalForTests,
} from "./Signup";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative() }));
// The versions a page's bundle shows. null is this build's; a test sets it to stand for a newer bundle after a reload.
let mockBundle = null;
jest.mock("../lib/legalVersions", () => {
  const actual = jest.requireActual("../lib/legalVersions");
  return {
    ...actual,
    get TERMS_VERSION() { return mockBundle ? mockBundle.terms : actual.TERMS_VERSION; },
    get PRIVACY_VERSION() { return mockBundle ? mockBundle.privacy : actual.PRIVACY_VERSION; },
  };
});

// The server's words, for clients that predate this answer.
const CHANGED = "We couldn't confirm you were shown the current Terms of Service and Privacy Policy. Reload the page, or update the app, to read them, then agree again.";

beforeEach(() => {
  window.sessionStorage.clear();
  mockBundle = null;
  __forgetRefusalForTests();
  mockNative.mockReturnValue(false);
  api.get.mockReset();
  api.post.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({
    data: url === "/auth/signup/profile-types" ? { profile_types: [], birthdate_required: false } : [] }));
});

// A horse owner (the first profile type, not a limited one) fills the account step, then every profile field.
const PAGE = "/signup?role=horse_owner";
const FACILITY = "/signup?profile_type=equine_facility_owner&role=barn_owner";
const open = (path = PAGE, { strict = false } = {}) => {
  const page = <MemoryRouter initialEntries={[path]}><Signup /></MemoryRouter>;
  return render(strict ? <React.StrictMode>{page}</React.StrictMode> : page);
};
// The clock the page reads, moved on by `ms` from here on (jest.restoreAllMocks puts it back).
const realNow = Date.now.bind(Date);
const clockAhead = (ms) => jest.spyOn(Date, "now").mockImplementation(() => realNow() + ms);

const toTheBoxes = async (path = PAGE, profile = fillProfile) => {
  open(path);
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Owner" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  profile(await screen.findByTestId("signup-step-profile"));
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

const createButton = () => screen.getAllByTestId("signup-step-next").slice(-1)[0];
const createAccount = () => fireEvent.click(createButton());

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
  expect(reload).toHaveTextContent("Reload This Page");
  expect(reload).toHaveAttribute("href", "/signup?role=horse_owner");
  expect(screen.getByTestId("signup-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).not.toBeChecked();
  expect(screen.getByTestId("signup-step-profile")).toBeInTheDocument();
  // This page still shows the refused versions, so it doesn't ask again: the boxes and Create Account stay shut.
  expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
  expect(screen.getByTestId("signup-accept-privacy")).toBeDisabled();
  expect(createButton()).toBeDisabled();
  expect(createButton()).toHaveClass("disabled:opacity-40", "disabled:cursor-not-allowed");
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
  expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
  expect(screen.getByTestId("signup-accept-privacy")).toBeDisabled();
  expect(createButton()).toBeDisabled();
});

test("any other refusal leaves the boxes as the person set them", async () => {
  api.post.mockRejectedValue({ response: { status: 400, data: { detail: "Email already registered" } } });
  await toTheBoxes();
  createAccount();
  expect(await screen.findByTestId("signup-error")).toHaveTextContent("Email already registered");
  expect(screen.queryByTestId("signup-error-next")).toBeNull();
  expect(screen.getByTestId("signup-accept-terms")).toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).toBeChecked();
  expect(screen.getByTestId("signup-accept-terms")).toBeEnabled();
  expect(createButton()).toBeEnabled();
});

// The server's versions are newer than this bundle's.
const SERVER = { terms_version: "2027-01-01", privacy_version: "2027-02-01" };
const NEWER = { terms: "2027-01-01", privacy: "2027-02-01" };
const refuseVersions = (server = SERVER) => api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
  code: "legal_versions_changed", message: CHANGED, ...server,
} } } });
const keptRaw = () => window.sessionStorage.getItem(SIGNUP_KEPT_KEY);
const kept = () => JSON.parse(keptRaw());
const value = (id) => screen.getByTestId(id).value;
// A reload: a fresh page, which forgets this page's refusal and loads the bundle given (this build's when null). The
// browser unloads the old page without React unmounting it, so what the page does on leaving sign-up doesn't run:
// storage is as the old page left it.
const reload = (bundle, path = PAGE, options) => {
  const left = keptRaw();
  cleanup();
  if (left === null) window.sessionStorage.removeItem(SIGNUP_KEPT_KEY);
  else window.sessionStorage.setItem(SIGNUP_KEPT_KEY, left);
  __forgetRefusalForTests();
  mockBundle = bundle;
  api.post.mockReset();
  api.post.mockReturnValue(new Promise(() => {}));
  open(path, options);
};
const typePasswordAndContinue = async () => {
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass2" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass2" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  return screen.findByTestId("signup-step-profile");
};
const refusedOnce = async (path, profile) => {
  refuseVersions();
  await toTheBoxes(path, profile);
  createAccount();
  await screen.findByTestId("signup-error");
};
// What a refused page kept, written as the page writes it.
const keptEntry = (over = {}) => JSON.stringify({
  path: PAGE, saved_at: Date.now(), server: SERVER,
  form: { first_name: "Ada", last_name: "Owner", email: "ada@example.test", phone: "5555550100", country: "United States",
    state: "Missouri", location: "", birthdate: "" },
  profile: {},
  ...over,
});

test("on the web a version refusal keeps what was typed and the server's versions, never the password or the boxes", async () => {
  await refusedOnce();
  const raw = keptRaw();
  expect(raw).not.toBeNull();
  expect(raw).not.toContain("securepass1");
  const entry = JSON.parse(raw);
  expect(entry.path).toBe(PAGE);
  expect(entry.server).toEqual(SERVER);
  expect(typeof entry.saved_at).toBe("number");
  expect(entry.form).toMatchObject({
    first_name: "Ada", last_name: "Owner", email: "ada@example.test", phone: "5555550100", state: "Missouri",
  });
  ["password", "accept_terms", "accept_privacy", "role"].forEach((k) => expect(entry.form).not.toHaveProperty(k));
  expect(Object.values(entry.profile)).toContain("Test value");
});

test("a reload that shows the server's versions fills in what was kept, asks for the password again and sends them", async () => {
  await refusedOnce();
  const keptProfile = kept().profile;
  reload(NEWER);
  expect(await screen.findByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_NOTE);
  expect(SIGNUP_KEPT_NOTE).toMatch(/except your password/);
  expect(keptRaw()).toBeNull();
  expect(screen.queryByTestId("signup-error")).toBeNull();
  expect(screen.getByTestId("signup-step-account")).toBeInTheDocument();
  expect(value("signup-first-name")).toBe("Ada");
  expect(value("signup-last-name")).toBe("Owner");
  expect(value("signup-email")).toBe("ada@example.test");
  expect(value("signup-phone")).toBe("5555550100");
  expect(value("signup-state")).toBe("Missouri");
  expect(value("signup-password")).toBe("");
  expect(value("signup-password-confirm")).toBe("");
  await typePasswordAndContinue();
  const consent = screen.getByTestId("signup-consent");
  expect(consent).toHaveTextContent("(version 2027-01-01)");
  expect(consent).toHaveTextContent("(version 2027-02-01)");
  expect(screen.getByTestId("signup-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).not.toBeChecked();
  expect(screen.getByTestId("signup-accept-terms")).toBeEnabled();
  // Back on the first step the note has done its job: the password is typed.
  fireEvent.click(screen.getByTestId("signup-step-back"));
  expect(screen.queryByTestId("signup-kept-note")).toBeNull();
  await typePasswordAndContinue();
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  createAccount();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
  const [, payload] = api.post.mock.calls.find(([url]) => url === "/auth/signup");
  expect(payload).toMatchObject({
    email: "ada@example.test", full_name: "Ada Owner", phone: "5555550100", state: "Missouri", password: "securepass2",
    accept_terms: true, accept_privacy: true, terms_version: "2027-01-01", privacy_version: "2027-02-01",
    profile: keptProfile,
  });
});

test("leaving sign-up forgets what was kept, and the same page opened again stays shut and says to reload", async () => {
  await refusedOnce();
  cleanup();                                      // the person leaves sign-up within the app (e.g. to sign in)
  expect(keptRaw()).toBeNull();                   // nothing of theirs is left for the next person at this computer
  api.post.mockReset();
  open();                                         // sign-up again within the same loaded page
  await screen.findByTestId("signup-step-account");
  expect(value("signup-first-name")).toBe("");
  expect(screen.queryByTestId("signup-kept-note")).toBeNull();
  expect(screen.getByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  cleanup();
  await toTheBoxes();                             // its clicks on the shut boxes do nothing a browser would do
  expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
  expect(screen.getByTestId("signup-accept-privacy")).toBeDisabled();
  expect(createButton()).toBeDisabled();
  fireEvent.click(createButton());
  expect(api.post).not.toHaveBeenCalled();
  // What is typed now is kept for the reload the page asks for.
  await waitFor(() => expect(kept().form.first_name).toBe("Ada"));
});

test.each([
  ["the same bundle again (a cached page)", null],
  ["a bundle that shows the new Terms but the old Privacy Policy", { terms: "2027-01-01", privacy: PRIVACY_VERSION }],
  ["a bundle that shows newer Terms but the old Privacy Policy", { terms: "2028-01-01", privacy: PRIVACY_VERSION }],
])("a reload that loads %s fills in what was typed, says the versions are unconfirmed, and keeps it again", async (_l, bundle) => {
  await refusedOnce();
  reload(bundle);
  await screen.findByTestId("signup-step-account");
  expect(value("signup-first-name")).toBe("Ada");
  expect(value("signup-password")).toBe("");
  expect(SIGNUP_KEPT_PASSWORD_NOTE).toBe("We kept what you typed, except your password. Type your password again.");
  expect(screen.getByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_PASSWORD_NOTE);
  expect(screen.getByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  await waitFor(() => expect(keptRaw()).not.toBeNull());
  expect(kept()).toMatchObject({ path: PAGE, server: SERVER, form: { first_name: "Ada" } });
  // Whether the server now agrees with this page isn't known here, so the page may ask; the server checks it.
  await typePasswordAndContinue();
  expect(screen.getByTestId("signup-accept-terms")).toBeEnabled();
});

test("a sign-up that succeeds after an unconfirmed reload leaves nothing kept and no warning on the next step", async () => {
  await refusedOnce();
  reload(null);
  await screen.findByTestId("signup-step-account");
  api.post.mockResolvedValue({ data: { token: "t", refresh_token: "r", user: { id: "u1", role: "horse_owner" } } });
  await typePasswordAndContinue();
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  createAccount();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
  await waitFor(() => expect(screen.queryByTestId("signup-step-profile")).toBeNull());
  expect(keptRaw()).toBeNull();
  expect(screen.queryByTestId("signup-error")).toBeNull();
});

test("after an unconfirmed reload the page's own errors show in place of the versions warning", async () => {
  await refusedOnce();
  reload(null);
  await screen.findByTestId("signup-step-account");
  // Continue without the password: what to fix first is the password.
  fireEvent.click(screen.getByTestId("signup-step-next"));
  expect(screen.getByTestId("signup-error")).toHaveTextContent("Please complete: a password of at least 8 characters.");
  expect(screen.queryByTestId("signup-error-next")).toBeNull();
  await typePasswordAndContinue();
  // Nothing else is wrong now, so the warning is back.
  expect(screen.getByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  createAccount();                                  // the boxes aren't ticked
  expect(screen.getByTestId("signup-error"))
    .toHaveTextContent("Please agree to the Terms of Service and the Privacy Policy to continue.");
  expect(screen.queryByTestId("signup-error-next")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockRejectedValue({ response: { status: 400, data: { detail: "Email already registered" } } });
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  createAccount();
  await waitFor(() => expect(screen.getByTestId("signup-error")).toHaveTextContent("Email already registered"));
  expect(screen.getByTestId("signup-error")).not.toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
});

test("a reload that loads a bundle newer than the server fills in what was typed and asks for the password, without a warning", async () => {
  await refusedOnce();
  reload({ terms: "2028-01-01", privacy: "2028-01-01" });
  expect(await screen.findByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_PASSWORD_NOTE);
  expect(value("signup-first-name")).toBe("Ada");
  expect(value("signup-password")).toBe("");
  // This page shows newer versions than the server named, so another reload can't help, and it doesn't say to.
  expect(screen.queryByTestId("signup-error")).toBeNull();
  await waitFor(() => expect(kept()).toMatchObject({ path: PAGE, server: SERVER, form: { first_name: "Ada" } }));
  await typePasswordAndContinue();
  expect(screen.getByTestId("signup-consent")).toHaveTextContent("(version 2028-01-01)");
  expect(screen.getByTestId("signup-accept-terms")).toBeEnabled();
});

test.each([
  ["on the web, from a page newer in both", false, { terms: "2028-01-01", privacy: "2028-01-01" }],
  ["on the web, from a page level in the Terms and newer in the Privacy Policy", false,
    { terms: "2027-01-01", privacy: "2028-01-01" }],
  ["on the web, from a page newer in the Terms and level in the Privacy Policy", false,
    { terms: "2028-01-01", privacy: "2027-02-01" }],
  ["in the native app, from an app newer in both", true, { terms: "2028-01-01", privacy: "2028-01-01" }],
])("%s, a refusal says the server hasn't caught up, and the boxes stay as they were", async (_l, native, bundle) => {
  mockNative.mockReturnValue(native);
  mockBundle = bundle;
  await refusedOnce();
  const words = native ? LEGAL_VERSIONS_AHEAD_IN_APP : LEGAL_VERSIONS_AHEAD_ON_WEB;
  expect(words).toMatch(/^This (page|app) shows a newer Terms of Service or Privacy Policy than our server has yet\. Try again later\.$/);
  const error = screen.getByTestId("signup-error");
  expect(error).toHaveTextContent(words);
  expect(error).not.toHaveTextContent(/reload|update the app/i);
  expect(screen.queryByTestId("signup-error-next")).toBeNull();
  expect(screen.getByTestId("signup-accept-terms")).toBeChecked();
  expect(screen.getByTestId("signup-accept-privacy")).toBeChecked();
  expect(screen.getByTestId("signup-accept-terms")).toBeEnabled();
  expect(createButton()).toBeEnabled();
});

test("a refusal from a page newer than the server keeps what was typed, and a reload onto it fills it in without a warning", async () => {
  const ahead = { terms: "2028-01-01", privacy: "2028-01-01" };
  mockBundle = ahead;
  await refusedOnce();
  expect(kept()).toMatchObject({ path: PAGE, server: SERVER, form: { first_name: "Ada", email: "ada@example.test" } });
  expect(keptRaw()).not.toContain("securepass1");
  reload(ahead);
  expect(await screen.findByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_PASSWORD_NOTE);
  expect(value("signup-first-name")).toBe("Ada");
  expect(screen.queryByTestId("signup-error")).toBeNull();
});

test("a refusal that names this page's own versions says it couldn't confirm them, and stays shut", async () => {
  refuseVersions({ terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION });
  await toTheBoxes();
  createAccount();
  expect(await screen.findByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
  expect(createButton()).toBeDisabled();
});

test("a reload after a refusal that named no versions fills in what was typed without a warning", async () => {
  refuseVersions({});
  await toTheBoxes();
  createAccount();
  await screen.findByTestId("signup-error");
  expect(kept().server).toBeNull();
  reload(null);
  expect(await screen.findByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_PASSWORD_NOTE);
  expect(value("signup-first-name")).toBe("Ada");
  expect(screen.queryByTestId("signup-error")).toBeNull();
});

test.each([
  ["newer Terms but an older Privacy Policy", { terms: "2028-01-01", privacy: PRIVACY_VERSION }],
  ["older Terms but a newer Privacy Policy", { terms: TERMS_VERSION, privacy: "2028-01-01" }],
])("a page with %s than the server's still says to reload, and stays shut", async (_l, bundle) => {
  mockBundle = bundle;
  await refusedOnce();
  expect(screen.getByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
  expect(createButton()).toBeDisabled();
  expect(kept().server).toEqual(SERVER);
});

test("a version refusal that names no versions counts as one this page is behind", async () => {
  mockBundle = { terms: "2028-01-01", privacy: "2028-01-01" };
  refuseVersions({});
  await toTheBoxes();
  createAccount();
  expect(await screen.findByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
  expect(kept().server).toBeNull();
});

test.each([["on the web", false], ["in the native app", true]])(
  "%s a refused page opened again more than 15 minutes later asks afresh", async (_l, native) => {
    mockNative.mockReturnValue(native);
    await refusedOnce();
    cleanup();
    api.post.mockReset();
    api.post.mockReturnValue(new Promise(() => {}));
    clockAhead(SIGNUP_KEPT_MAX_AGE_MS + 1000);
    try {
      await toTheBoxes();                           // the same loaded page: only time has passed
      expect(screen.queryByTestId("signup-error")).toBeNull();
      expect(screen.getByTestId("signup-accept-terms")).toBeEnabled();
      expect(screen.getByTestId("signup-accept-terms")).toBeChecked();
      createAccount();
      await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
    } finally {
      jest.restoreAllMocks();
    }
  });

test("what was kept lasts 15 minutes from the last change, not from the refusal", async () => {
  await refusedOnce();
  try {
    clockAhead(14 * 60 * 1000);
    fireEvent.click(screen.getByTestId("signup-step-back"));
    fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550199" } });
    await waitFor(() => expect(kept().form.phone).toBe("5555550199"));
    clockAhead(16 * 60 * 1000);
    reload(NEWER);
    expect(await screen.findByTestId("signup-kept-note")).toHaveTextContent(SIGNUP_KEPT_NOTE);
    expect(value("signup-first-name")).toBe("Ada");
    expect(value("signup-phone")).toBe("5555550199");
  } finally {
    jest.restoreAllMocks();
  }
});

test("a reload under React's StrictMode fills in what was kept and keeps it for the next reload", async () => {
  await refusedOnce();
  reload(null, PAGE, { strict: true });           // effects run, are undone and run again, as in development
  await screen.findByTestId("signup-step-account");
  await waitFor(() => expect(value("signup-first-name")).toBe("Ada"));
  expect(value("signup-email")).toBe("ada@example.test");
  expect(screen.getByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  await waitFor(() => expect(kept().form.first_name).toBe("Ada"));
});

test("edits made after a refusal are kept for the reload", async () => {
  await refusedOnce();
  fireEvent.click(screen.getByTestId("signup-step-back"));
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550199" } });
  await waitFor(() => expect(kept().form.phone).toBe("5555550199"));
  expect(keptRaw()).not.toContain("securepass1");
});

test("a facility's ticked services and their disciplines come back after the reload", async () => {
  const facility = (step) => {
    fillProfile(step);
    fireEvent.click(screen.getByTestId("signup-facility-service-boarding"));
    fireEvent.click(screen.getByTestId("signup-facility-service-riding_lessons_western"));
    fireEvent.change(screen.getByTestId("signup-profile-lesson_disciplines_western"), { target: { value: "Reining" } });
  };
  await refusedOnce(FACILITY, facility);
  expect(kept().profile.facility_services).toEqual(["boarding", "riding_lessons_western"]);
  reload(NEWER, FACILITY);
  await screen.findByTestId("signup-kept-note");
  await typePasswordAndContinue();
  expect(screen.getByTestId("signup-facility-service-boarding")).toBeChecked();
  expect(screen.getByTestId("signup-facility-service-riding_lessons_western")).toBeChecked();
  expect(screen.getByTestId("signup-facility-service-training")).not.toBeChecked();
  expect(value("signup-profile-lesson_disciplines_western")).toBe("Reining");
});

test("in the native app a version refusal keeps nothing, since no reload follows", async () => {
  mockNative.mockReturnValue(true);
  await refusedOnce();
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

test.each([
  ["kept too long ago", () => Date.now() - SIGNUP_KEPT_MAX_AGE_MS - 1000],
  ["dated in the future", () => Date.now() + 60 * 1000],
  ["dated with text, not a number", () => String(Date.now())],
])("an entry %s is not filled in", async (_label, savedAt) => {
  window.sessionStorage.setItem(SIGNUP_KEPT_KEY, keptEntry({ saved_at: savedAt() }));
  open();
  await screen.findByTestId("signup-step-account");
  expect(keptRaw()).toBeNull();
  expect(value("signup-first-name")).toBe("");
  expect(screen.queryByTestId("signup-kept-note")).toBeNull();
  expect(screen.queryByTestId("signup-error")).toBeNull();
});

test("a kept entry never fills the password, the boxes or the role", async () => {
  mockBundle = NEWER;
  window.sessionStorage.setItem(SIGNUP_KEPT_KEY, keptEntry({ form: {
    first_name: "Ada", password: "leaked-pass", accept_terms: "true", accept_privacy: "true", role: "rider",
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

test("storage that refuses a write still shows the refusal and its reload, and stays shut", async () => {
  const setItem = jest.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
  try {
    await refusedOnce();
    expect(screen.getByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
    expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
    expect(screen.getByTestId("signup-accept-terms")).toBeDisabled();
    expect(setItem).toHaveBeenCalled();
  } finally {
    jest.restoreAllMocks();
  }
});
