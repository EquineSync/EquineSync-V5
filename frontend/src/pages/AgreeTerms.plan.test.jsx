// #1587 (the lead, comment 7793067402): a person held by the Terms hold can stop a paid plan without agreeing. Beside
// "Your data" and "Sign out", a held person with a plan that can be cancelled has one control that opens the same
// customer portal as the billing page. The plans come from GET /account/deletion-check, which the hold allows. A store
// subscription, or a portal that can't open, says where to go instead, in the words those places already use.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AgreeTerms, { AGREE_HELD_PLAN } from "./AgreeTerms";
import { NATIVE_BILLING_NOTE, storeManagedNote } from "../lib/nativeShell";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { api } from "../lib/api";

const mockAuth = { user: null, refreshMe: jest.fn(), logout: jest.fn() };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => mockNative() }));

const HELD = { state: "none", terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION, held: true };
const NOTHING = { plans_to_cancel: [], facility_plans: [], store_subscriptions: [] };
const realLocation = window.location;
let assign;

const open = ({ held = true, check = NOTHING } = {}) => {
  mockAuth.user = { id: "u1", role: "barn_manager", terms_status: held ? HELD : { ...HELD, held: false } };
  api.get.mockImplementation(async (url) => {
    if (url === "/account/deletion-check") {
      if (check instanceof Error) throw check;
      return { data: { decision: "block", ...check } };
    }
    throw new Error(`unexpected ${url}`);
  });
  return render(<MemoryRouter><AgreeTerms held={held} /></MemoryRouter>);
};

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); mockNative.mockReturnValue(false);
  assign = jest.fn();
  delete window.location;
  window.location = { ...realLocation, origin: "https://app.example.test", assign };
});
afterEach(() => { window.location = realLocation; });

test("a held barn-plan buyer gets one control that opens the barn's portal", async () => {
  api.post.mockResolvedValueOnce({ data: { url: "https://stripe.test/portal" } });
  open({ check: { ...NOTHING, facility_plans: [{ plan_tier_code: "starter_barn", status: "active" }] } });
  const control = await screen.findByTestId("agree-held-plan");
  expect(AGREE_HELD_PLAN).toBe("Manage or cancel your plan");
  expect(control).toHaveTextContent(AGREE_HELD_PLAN);
  expect(screen.getAllByTestId("agree-held-plan")).toHaveLength(1);
  fireEvent.click(control);
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://stripe.test/portal"));
  expect(api.post).toHaveBeenCalledWith("/subscriptions/customer-portal", { origin_url: "https://app.example.test" });
});

test("a held person with a plan of their own opens the portal for that plan", async () => {
  api.post.mockResolvedValueOnce({ data: { url: "https://stripe.test/portal" } });
  open({ check: { ...NOTHING, plans_to_cancel: [{ plan_tier_code: "private_owner_plus", status: "active" }] } });
  fireEvent.click(await screen.findByTestId("agree-held-plan"));
  await waitFor(() => expect(assign).toHaveBeenCalled());
  expect(api.post).toHaveBeenCalledWith("/subscriptions/customer-portal",
    { origin_url: "https://app.example.test", scope: "own" });
});

test("a held member with no plan sees no control", async () => {
  open();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/account/deletion-check"));
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-plan-note")).toBeNull();
});

test("a store subscription says where it's managed, with no control", async () => {
  open({ check: { ...NOTHING, store_subscriptions: [{ plan_tier_code: "individual_owner", manage_through: "the App Store" }] } });
  expect(await screen.findByTestId("agree-held-plan-note")).toHaveTextContent(storeManagedNote("the App Store"));
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
});

test.each([
  ["a plain refusal", "No Stripe customer on file. Subscribe to a plan first."],
  ["a refusal with a code", { code: "subscription_source_conflict", message: "This subscription is managed through the App Store." }],
])("a portal that can't open says why, in its own words: %s", async (_, detail) => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
  open({ check: { ...NOTHING, facility_plans: [{ plan_tier_code: "starter_barn", status: "active" }] } });
  fireEvent.click(await screen.findByTestId("agree-held-plan"));
  expect(await screen.findByTestId("agree-held-plan-error"))
    .toHaveTextContent(typeof detail === "string" ? detail : detail.message);
  expect(assign).not.toHaveBeenCalled();
});

test("in the app, a plan bought on the web says it's managed outside the app, with no control", async () => {
  mockNative.mockReturnValue(true);
  open({ check: { ...NOTHING, plans_to_cancel: [{ plan_tier_code: "private_owner_plus", status: "active" }] } });
  expect(await screen.findByTestId("agree-held-plan-note")).toHaveTextContent(NATIVE_BILLING_NOTE);
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("when the plans can't be read, no control is offered and the agreement still works", async () => {
  open({ check: new Error("offline") });
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.getByTestId("agree-form")).toBeInTheDocument();
});

test("someone who isn't held isn't asked about plans", async () => {
  open({ held: false });
  await new Promise((r) => setTimeout(r, 20));
  expect(api.get).not.toHaveBeenCalled();
});
