// Founder, 10 Nov 2026: the server refuses a self-serve owner with no paid plan in force (core/paywall_gate.py) with
// 402 payment_required; whatever the screen thought, the person is sent to billing.
import { api } from "./api";

const realLocation = window.location;
let assign;

beforeEach(() => {
  assign = jest.fn();
  delete window.location;
  window.location = { pathname: "/dashboard/owner", assign, reload: jest.fn() };
});
afterEach(() => { window.location = realLocation; });

const refusing = (status, detail) => jest.fn(async (config) => { throw { config, response: { status, data: { detail } } }; });

test("a 402 payment_required sends the person to billing", async () => {
  await expect(api.get("/delegations", { adapter: refusing(402, { code: "payment_required" }) })).rejects.toBeTruthy();
  expect(assign).toHaveBeenCalledWith("/billing/subscription");
});

test("on the billing page itself it does not loop", async () => {
  window.location.pathname = "/billing/subscription";
  await expect(api.get("/delegations", { adapter: refusing(402, { code: "payment_required" }) })).rejects.toBeTruthy();
  expect(assign).not.toHaveBeenCalled();
});

test.each(["/settings", "/settings/profile", "/billing/success"])("on %s, a shell fetch refused 402 leaves the person there", async (path) => {
  window.location.pathname = path;
  await expect(api.get("/notifications", { adapter: refusing(402, { code: "payment_required" }) })).rejects.toBeTruthy();
  expect(assign).not.toHaveBeenCalled();
});

test("any other 402 is left to the page", async () => {
  // The limited-trial refusal's real shape (core/limited_trial.py).
  await expect(api.get("/horses", { adapter: refusing(402, { code: "limited_trial_expired", message: "Your limited trial has ended" }) })).rejects.toBeTruthy();
  await expect(api.get("/horses", { adapter: refusing(402, "Payment required") })).rejects.toBeTruthy();
  expect(assign).not.toHaveBeenCalled();
});
