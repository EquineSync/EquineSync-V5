// #1587 (the lead, comment 7793067402): a person held by the Terms hold can stop a paid plan without agreeing. Beside
// "Your data" and "Sign Out", a held person with a plan that can be cancelled has a control that opens the same
// customer portal as the billing page. The plans come from GET /account/deletion-check, which the hold allows. A store
// subscription, or a portal that can't open, says where to go instead.
// The portal opens the barn the person is standing in, and only for its management, so a barn plan gets a control only
// when the check says it opens here (`portal_opens_here`); a plan of their own opens with scope "own"; and nothing is
// offered when the check says the portal can't be opened at all (`portal_available`). Independent review, 17 Dec.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AgreeTerms, {
  AGREE_HELD_BARN_PLAN, AGREE_HELD_PLAN, HELD_BARN_PLAN_ELSEWHERE, HELD_PLAN_UNAVAILABLE, PORTAL_FALLBACK,
} from "./AgreeTerms";
import { NATIVE_BILLING_NOTE, storeManagedNote } from "../lib/nativeShell";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { api } from "../lib/api";

const mockAuth = { user: null, refreshMe: jest.fn(), logout: jest.fn() };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => mockNative() }));

const HELD = { state: "none", terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION, held: true };
const NOTHING = { plans_to_cancel: [], facility_plans: [], store_subscriptions: [], portal_available: true };
const OWN = [{ plan_tier_code: "private_owner_plus", status: "active" }];
const BARN_HERE = [{ plan_tier_code: "starter_barn", status: "active", portal_opens_here: true }];
const BARN_ELSEWHERE = [{ plan_tier_code: "starter_barn", status: "active", portal_opens_here: false }];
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
const settled = () => waitFor(() => expect(api.get).toHaveBeenCalledWith("/account/deletion-check"));

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); mockNative.mockReturnValue(false);
  assign = jest.fn();
  delete window.location;
  window.location = { ...realLocation, origin: "https://app.example.test", assign };
});
afterEach(() => { window.location = realLocation; });

test("the words are true of today's routes", () => {
  expect(AGREE_HELD_PLAN).toBe("Manage or cancel your plan");
  expect(AGREE_HELD_BARN_PLAN).toBe("Manage or cancel your barn's plan");
  expect(HELD_PLAN_UNAVAILABLE).toBe("Your plan can't be cancelled in the app right now. Email support@equine-sync.com to cancel it.");
  expect(HELD_BARN_PLAN_ELSEWHERE).toBe(
    "You pay for a barn's EquineSync plan that can't be opened from here. Email support@equine-sync.com to move the barn's billing or end its plan.");
  expect(PORTAL_FALLBACK).toBe("Could not open the Stripe portal. Email support@equine-sync.com to cancel your plan.");
});

test("a held barn-plan buyer whose plan opens here gets one control that opens the barn's portal", async () => {
  api.post.mockResolvedValueOnce({ data: { url: "https://stripe.test/portal" } });
  open({ check: { ...NOTHING, facility_plans: BARN_HERE } });
  const control = await screen.findByTestId("agree-held-barn-plan");
  expect(control).toHaveTextContent(AGREE_HELD_BARN_PLAN);
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-plan-note")).toBeNull();
  fireEvent.click(control);
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://stripe.test/portal"));
  expect(api.post).toHaveBeenCalledWith("/subscriptions/customer-portal", { origin_url: "https://app.example.test" });
});

test("a held person with a plan of their own opens the portal for that plan", async () => {
  api.post.mockResolvedValueOnce({ data: { url: "https://stripe.test/portal" } });
  open({ check: { ...NOTHING, plans_to_cancel: OWN } });
  const control = await screen.findByTestId("agree-held-plan");
  expect(control).toHaveTextContent(AGREE_HELD_PLAN);
  expect(screen.queryByTestId("agree-held-barn-plan")).toBeNull();
  fireEvent.click(control);
  await waitFor(() => expect(assign).toHaveBeenCalled());
  expect(api.post).toHaveBeenCalledWith("/subscriptions/customer-portal",
    { origin_url: "https://app.example.test", scope: "own" });
});

test("someone with both a barn plan and their own gets a control for each, each opening its own portal", async () => {
  api.post.mockResolvedValue({ data: { url: "https://stripe.test/portal" } });
  const both = { check: { ...NOTHING, plans_to_cancel: OWN, facility_plans: BARN_HERE } };
  const first = open(both);
  fireEvent.click(await screen.findByTestId("agree-held-plan"));
  await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenLastCalledWith("/subscriptions/customer-portal",
    { origin_url: "https://app.example.test", scope: "own" });
  first.unmount();
  open(both);
  fireEvent.click(await screen.findByTestId("agree-held-barn-plan"));
  await waitFor(() => expect(assign).toHaveBeenCalledTimes(2));
  expect(api.post).toHaveBeenLastCalledWith("/subscriptions/customer-portal", { origin_url: "https://app.example.test" });
});

test("while one portal opens, both controls wait", async () => {
  api.post.mockReturnValue(new Promise(() => {}));
  open({ check: { ...NOTHING, plans_to_cancel: OWN, facility_plans: BARN_HERE } });
  fireEvent.click(await screen.findByTestId("agree-held-plan"));
  await waitFor(() => expect(screen.getByTestId("agree-held-barn-plan")).toBeDisabled());
  expect(screen.getByTestId("agree-held-plan")).toBeDisabled();
  fireEvent.click(screen.getByTestId("agree-held-barn-plan"));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a barn plan that opens here and one that doesn't: the control for one, the words for the other", async () => {
  open({ check: { ...NOTHING, facility_plans: [...BARN_HERE, ...BARN_ELSEWHERE] } });
  expect(await screen.findByTestId("agree-held-barn-plan")).toHaveTextContent(AGREE_HELD_BARN_PLAN);
  expect(screen.getByTestId("agree-held-plan-note")).toHaveTextContent(HELD_BARN_PLAN_ELSEWHERE);
});

test("an older server that doesn't say whether the portal opens still offers a plan of one's own", async () => {
  const { portal_available: _, ...older } = NOTHING;
  open({ check: { ...older, plans_to_cancel: OWN } });
  expect(await screen.findByTestId("agree-held-plan")).toHaveTextContent(AGREE_HELD_PLAN);
  expect(screen.queryByTestId("agree-held-plan-note")).toBeNull();
});

test.each([
  ["it doesn't open here", BARN_ELSEWHERE],
  ["the check doesn't say (an older server)", [{ plan_tier_code: "starter_barn", status: "active" }]],
])("a barn plan that won't open here gets no control and says where to go: %s", async (_, facility) => {
  open({ check: { ...NOTHING, facility_plans: facility } });
  expect(await screen.findByTestId("agree-held-plan-note")).toHaveTextContent(HELD_BARN_PLAN_ELSEWHERE);
  expect(screen.queryByTestId("agree-held-barn-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
});

test.each([
  ["a plan of their own", { plans_to_cancel: OWN }],
  ["a barn plan that opens here", { facility_plans: BARN_HERE }],
])("when the portal can't be opened, %s gets no control and says where to go", async (_, plans) => {
  open({ check: { ...NOTHING, ...plans, portal_available: false } });
  expect(await screen.findByTestId("agree-held-plan-note")).toHaveTextContent(HELD_PLAN_UNAVAILABLE);
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-barn-plan")).toBeNull();
});

test("a held member with no plan sees no control and no words", async () => {
  open();
  await settled();
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-barn-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-plan-note")).toBeNull();
});

test("a store subscription says where it's managed, once per store, with no control", async () => {
  const appStore = { plan_tier_code: "individual_owner", manage_through: "the App Store" };
  open({ check: { ...NOTHING, store_subscriptions: [appStore, appStore] } });
  expect(await screen.findByTestId("agree-held-plan-note")).toHaveTextContent(storeManagedNote("the App Store"), { normalizeWhitespace: true });
  expect(screen.getByTestId("agree-held-plan-note").textContent).toBe(storeManagedNote("the App Store"));
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
});

test("a refusal in the portal's own words with a code is shown as it is", async () => {
  const detail = { code: "subscription_source_conflict", message: "This subscription is managed through the App Store." };
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
  open({ check: { ...NOTHING, plans_to_cancel: OWN } });
  fireEvent.click(await screen.findByTestId("agree-held-plan"));
  expect(await screen.findByTestId("agree-held-plan-error")).toHaveTextContent(detail.message);
  expect(assign).not.toHaveBeenCalled();
});

test.each([
  ["no customer", 400, "No Stripe customer on file. Subscribe to a plan first."],
  ["no plan of their own", 403, "You don't have a plan of your own to manage."],
  ["a Stripe failure", 502, "Could not open billing portal: boom"],
  ["no answer", undefined, undefined],
])("any other refusal says where to go, never to subscribe: %s", async (_, status, detail) => {
  api.post.mockRejectedValueOnce(status ? { response: { status, data: { detail } } } : new Error("offline"));
  open({ check: { ...NOTHING, plans_to_cancel: OWN } });
  fireEvent.click(await screen.findByTestId("agree-held-plan"));
  expect((await screen.findByTestId("agree-held-plan-error")).textContent).toBe(PORTAL_FALLBACK);
  expect(assign).not.toHaveBeenCalled();
  expect(screen.getByTestId("agree-held-plan")).not.toBeDisabled();
});

test("in the app, a plan bought on the web says it's managed outside the app, with no control", async () => {
  mockNative.mockReturnValue(true);
  open({ check: { ...NOTHING, plans_to_cancel: OWN, facility_plans: BARN_HERE } });
  expect(await screen.findByTestId("agree-held-plan-note")).toHaveTextContent(NATIVE_BILLING_NOTE);
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-barn-plan")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("when the plans can't be read, no control is offered and the agreement still works", async () => {
  open({ check: new Error("offline") });
  await settled();
  expect(screen.queryByTestId("agree-held-plan")).toBeNull();
  expect(screen.queryByTestId("agree-held-barn-plan")).toBeNull();
  expect(screen.getByTestId("agree-form")).toBeInTheDocument();
});

test("someone who isn't held isn't asked about plans", async () => {
  open({ held: false });
  await new Promise((r) => setTimeout(r, 20));
  expect(api.get).not.toHaveBeenCalled();
});
