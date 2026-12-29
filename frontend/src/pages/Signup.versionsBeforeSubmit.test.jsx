// FF-02-R009: with IDENTITY_FEATURES=account_terms on, the sign-up catalog (GET /auth/signup/profile-types) names the
// Terms and Privacy versions sign-up checks. A page that shows an older version says so on arrival, before anything is
// typed or sent, with the words and the reload a refusal brings; the server still checks at submit. The catalog is read
// again when the tab comes back into view, so a tab left open across a version change hears of it before sending. A page
// newer than the server, or a catalog that names no versions (the switch off), changes nothing here.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup, { LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB, __forgetRefusalForTests } from "./Signup";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative() }));

const NEWER = { terms_version: "2099-01-01", privacy_version: "2099-01-02" };
const OLDER = { terms_version: "2000-01-01", privacy_version: "2000-01-02" };
let served = null;   // the pair the catalog names; null names none (the switch off)

beforeEach(() => {
  window.sessionStorage.clear();
  __forgetRefusalForTests();
  mockNative.mockReturnValue(false);
  served = null;
  api.get.mockReset();
  api.post.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({
    data: url === "/auth/signup/profile-types" ? { profile_types: [], birthdate_required: false, ...(served || {}) }
      : [] }));
});

const PAGE = "/signup?role=horse_owner";
const open = () => render(<MemoryRouter initialEntries={[PAGE]}><Signup /></MemoryRouter>);
const catalogReads = () => api.get.mock.calls.filter(([url]) => url === "/auth/signup/profile-types").length;
const comeBack = () => act(() => {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.dispatchEvent(new Event("visibilitychange"));
});

test("a page that shows the current pair says nothing", async () => {
  served = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  expect(screen.queryByTestId("signup-error")).not.toBeInTheDocument();
});

test("on the web a page that shows an older version says so on arrival and links to a reload", async () => {
  served = NEWER;
  open();
  const error = await screen.findByTestId("signup-error");
  expect(error).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", PAGE);
  expect(api.post).not.toHaveBeenCalled();
});

test("in the app it says to update the app", async () => {
  mockNative.mockReturnValue(true);
  served = NEWER;
  open();
  expect(await screen.findByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_IN_APP);
  expect(screen.queryByTestId("signup-error-next")).not.toBeInTheDocument();
});

test("a catalog that names no versions, as with the switch off, changes nothing", async () => {
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  expect(screen.queryByTestId("signup-error")).not.toBeInTheDocument();
});

test("a page newer than the server says nothing before it sends", async () => {
  served = OLDER;
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  expect(screen.queryByTestId("signup-error")).not.toBeInTheDocument();
});

test("a tab that comes back after the versions changed reads them again and says so", async () => {
  served = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
  open();
  await waitFor(() => expect(catalogReads()).toBe(1));
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  expect(screen.queryByTestId("signup-error")).not.toBeInTheDocument();
  served = NEWER;
  comeBack();
  expect(await screen.findByTestId("signup-error")).toHaveTextContent(LEGAL_VERSIONS_CHANGED_ON_WEB);
  expect(catalogReads()).toBe(2);
  expect(screen.getByTestId("signup-first-name")).toHaveValue("Ada");   // what was typed stays
});
