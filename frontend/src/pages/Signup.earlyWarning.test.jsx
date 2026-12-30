// FF-02-R009, the early warning's follow-up (the lead's 8173044493): with IDENTITY_FEATURES=account_terms on, sign-up
// reads the pair the server checks on arrival and when the tab comes back, and says so before it sends if the page shows
// an older one. Two things about those reads:
// - once the account is created (the page can stay for the membership step), none warns again or keeps the form;
// - the pair kept for a reload is the latest the server named, not the first, and a read that comes back after a later
//   one is ignored.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup, { SIGNUP_KEPT_KEY, SIGNUP_KEPT_MAX_AGE_MS, __forgetRefusalForTests } from "./Signup";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";

jest.mock("../context/AuthContext", () => {
  const auth = { setSession: jest.fn(), refreshMe: jest.fn(), user: null };
  return { useAuth: () => auth };
});
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const CURRENT = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
const B = { terms_version: "2099-01-01", privacy_version: "2099-01-02" };
const C = { terms_version: "2099-02-01", privacy_version: "2099-02-02" };
const PLANS = [{ tier_code: "individual_owner", name: "Individual Owner", monthly_price_cents: 1499 }];
let served = CURRENT;
const catalog = (pair) => ({ data: { profile_types: [], birthdate_required: false, ...pair } });

beforeEach(() => {
  window.sessionStorage.clear();
  __forgetRefusalForTests();
  served = CURRENT;
  api.get.mockReset();
  api.post.mockReset();
  api.get.mockImplementation(async (url) => (url === "/auth/signup/profile-types" ? catalog(served)
    : { data: url === "/billing/plans" ? PLANS : [] }));
  api.post.mockImplementation(async (_url, body) => ({ data: { token: "t", refresh_token: "r", user: { id: "u", role: body.role } } }));
});

const PAGE = "/signup?role=horse_owner";
const open = () => render(<MemoryRouter initialEntries={[PAGE]}><Signup /></MemoryRouter>);
const catalogReads = () => api.get.mock.calls.filter(([url]) => url === "/auth/signup/profile-types").length;
const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const comeBack = () => act(() => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.dispatchEvent(new Event("visibilitychange"));
});
const keptPair = () => JSON.parse(window.sessionStorage.getItem(SIGNUP_KEPT_KEY) || "null")?.server;

function fillAccountForm() {
  type("signup-first-name", "Ada");
  type("signup-last-name", "Lovelace");
  type("signup-email", "ada@example.test");
  type("signup-phone", "5555550100");
  type("signup-state", "Missouri");
  type("signup-password", "securepass1");
  type("signup-password-confirm", "securepass1");
  fireEvent.click(screen.getByTestId("signup-step-next"));
  type("signup-profile-horse_name", "Hay");
  type("signup-profile-horse_relationship", "owner");
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
}

test("once the account is created, a tab that comes back says nothing and keeps nothing", async () => {
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  fillAccountForm();
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await screen.findByTestId("signup-step-membership");
  served = B;
  comeBack();
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(screen.queryByTestId("signup-error")).not.toBeInTheDocument();
  expect(screen.queryByTestId("signup-error-next")).not.toBeInTheDocument();
  expect(window.sessionStorage.getItem(SIGNUP_KEPT_KEY)).toBeNull();
  expect(catalogReads()).toBe(1);
});

test("the pair kept for a reload is the latest the server named", async () => {
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  served = B;
  comeBack();
  await screen.findByTestId("signup-error");
  await waitFor(() => expect(keptPair()).toEqual(B));
  served = C;
  comeBack();
  await waitFor(() => expect(catalogReads()).toBe(3));
  await waitFor(() => expect(keptPair()).toEqual(C));
});

test("a read that comes back after a later one is ignored", async () => {
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  const answers = [];
  api.get.mockImplementation((url) => (url === "/auth/signup/profile-types"
    ? new Promise((resolve) => { answers.push(resolve); }) : Promise.resolve({ data: [] })));
  comeBack();
  comeBack();
  await waitFor(() => expect(answers).toHaveLength(2));
  await act(async () => { answers[1](catalog(C)); });
  await waitFor(() => expect(keptPair()).toEqual(C));
  await act(async () => { answers[0](catalog(B)); });
  await act(async () => { await Promise.resolve(); });
  expect(keptPair()).toEqual(C);
});

test.each(["before", "after"])("an earlier catalog success survives a refresh failure arriving %s it", async (failureOrder) => {
  const reads = [];
  api.get.mockImplementation(() => new Promise((resolve, reject) => { reads.push({ resolve, reject }); }));
  open();
  await waitFor(() => expect(reads).toHaveLength(1));
  comeBack();
  await waitFor(() => expect(reads).toHaveLength(2));

  const acceptCatalog = () => act(async () => {
    reads[0].resolve({ data: { ...catalog(B).data, birthdate_required: true } });
  });
  const failRefresh = () => act(async () => { reads[1].reject(new Error("Catalog unavailable")); });
  if (failureOrder === "before") {
    await failRefresh();
    await acceptCatalog();
  } else {
    await acceptCatalog();
    await failRefresh();
  }

  expect(screen.getByTestId("signup-birthdate")).toBeInTheDocument();
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  expect(keptPair()).toEqual(B);
  expect(api.post).not.toHaveBeenCalled();
});

test("an unchanged catalog pair on tab return preserves the original draft expiry", async () => {
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  try {
    served = B;
    open();
    await waitFor(() => expect(keptPair()).toEqual(B));
    type("signup-first-name", "Ada");
    const snapshot = () => JSON.parse(window.sessionStorage.getItem(SIGNUP_KEPT_KEY));
    expect(snapshot().form.first_name).toBe("Ada");
    expect(snapshot().saved_at).toBe(start);
    clock.mockReturnValue(start + SIGNUP_KEPT_MAX_AGE_MS - 1);
    comeBack();
    await act(async () => {});
    expect(catalogReads()).toBe(2);
    expect(snapshot().saved_at).toBe(start);
    // A real edit still updates the draft.
    type("signup-first-name", "Adaline");
    expect(snapshot().form.first_name).toBe("Adaline");
    expect(snapshot().saved_at).toBe(start + SIGNUP_KEPT_MAX_AGE_MS - 1);
  } finally {
    clock.mockRestore();
  }
});

test("successful signup after mixed version warnings leaves the draft cleared", async () => {
  const older = { terms_version: "2000-01-01", privacy_version: "2000-01-02" };
  api.post.mockRejectedValueOnce({ response: { data: { detail: { code: "legal_versions_changed", ...older } } } });
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  fillAccountForm();
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await waitFor(() => expect(keptPair()).toEqual(older));
  served = B;
  comeBack();
  await waitFor(() => expect(keptPair()).toEqual(B));
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await screen.findByTestId("signup-step-membership");
  await act(async () => {});
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/signup")).toHaveLength(2);
  expect(window.sessionStorage.getItem(SIGNUP_KEPT_KEY)).toBeNull();
});

test("a tab return clears the catalog warning when the server rolls back to the displayed pair", async () => {
  served = B;
  open();
  expect(await screen.findByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  expect(screen.getByTestId("signup-error")).toBeInTheDocument();
  expect(screen.queryByTestId("signup-birthdate")).not.toBeInTheDocument();
  type("signup-first-name", "Ada");

  api.get.mockResolvedValueOnce({ data: { ...catalog(CURRENT).data, birthdate_required: true } });
  comeBack();
  await screen.findByTestId("signup-birthdate");
  expect(catalogReads()).toBe(2);
  expect(screen.getByTestId("signup-first-name")).toHaveValue("Ada");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByTestId("signup-error")).not.toBeInTheDocument();
  expect(screen.queryByTestId("signup-error-next")).not.toBeInTheDocument();
});

test("a matching catalog retires the old draft even if the next page cannot read the catalog", async () => {
  served = B;
  const page = open();
  await screen.findByTestId("signup-error-next");
  type("signup-first-name", "Ada");
  const saved = () => window.sessionStorage.getItem(SIGNUP_KEPT_KEY);
  expect(JSON.parse(saved())).toMatchObject({ server: B, form: { first_name: "Ada" } });

  served = CURRENT;
  comeBack();
  await waitFor(() => expect(screen.queryByTestId("signup-error")).toBeNull());
  expect(screen.getByTestId("signup-first-name")).toHaveValue("Ada");
  type("signup-first-name", "Adaline");
  expect(screen.getByTestId("signup-first-name")).toHaveValue("Adaline");

  // A hard reload keeps the tab's storage, unlike an in-app unmount.
  const atReload = saved();
  page.unmount();
  if (atReload !== null) window.sessionStorage.setItem(SIGNUP_KEPT_KEY, atReload);
  api.get.mockRejectedValueOnce(new Error("Catalog unavailable"));
  await act(async () => { open(); });
  expect(catalogReads()).toBe(3);
  expect(api.post).not.toHaveBeenCalled();
  expect({
    savedBeforeReload: atReload,
    firstName: screen.getByTestId("signup-first-name").value,
    warning: screen.queryByTestId("signup-error")?.textContent,
  }).toEqual({ savedBeforeReload: null, firstName: "", warning: undefined });
});

test.each([
  ["a refusal", C],
  ["a page ahead of the server", { terms_version: "2000-01-01", privacy_version: "2000-01-02" }],
])("a matching catalog preserves the draft kept for %s", async (_reason, pair) => {
  api.post.mockRejectedValueOnce({ response: { data: { detail: { code: "legal_versions_changed", ...pair } } } });
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  fillAccountForm();
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await waitFor(() => expect(keptPair()).toEqual(pair));

  comeBack();
  await act(async () => {});
  expect(catalogReads()).toBe(2);
  expect(keptPair()).toEqual(pair);
  expect(screen.getByTestId("signup-error")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
