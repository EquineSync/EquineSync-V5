// The sign-up steps: the password typed twice, what is still missing, and the plan step after the account exists.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import Signup from "./Signup";

jest.mock("../context/AuthContext", () => {
  const auth = { setSession: jest.fn(), refreshMe: jest.fn(), user: null };
  return { useAuth: () => auth };
});
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const PLANS = [
  { tier_code: "individual_owner", name: "Individual Owner", monthly_price_cents: 1499 },
  { tier_code: "enterprise", name: "Enterprise", monthly_price_cents: 0, contact_sales: true },
];
const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const next = () => fireEvent.click(screen.getByTestId("signup-step-next"));
const open = (path = "/signup?role=horse_owner") =>
  render(<MemoryRouter initialEntries={[path]}><Signup /></MemoryRouter>);
const fillAccount = () => {
  type("signup-first-name", "Ada");
  type("signup-last-name", "Lovelace");
  type("signup-email", "ada@example.test");
  type("signup-phone", "5555550100");
  type("signup-state", "Missouri");
  type("signup-password", "securepass1");
};
const toPlans = async () => {
  open();
  fillAccount();
  type("signup-password-confirm", "securepass1");
  next();
  type("signup-profile-horse_name", "Hay");
  type("signup-profile-horse_relationship", "owner");
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  next();
  await screen.findByTestId("signup-step-membership");
};

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
  api.get.mockImplementation(async (url) => ({ data: url === "/billing/plans" ? PLANS : [] }));
  api.post.mockImplementation(async (_url, body) => ({ data: { token: "t", refresh_token: "r", user: { id: "u", role: body.role } } }));
});

test("the password is typed twice, and the two must match", () => {
  open();
  fillAccount();
  next();
  expect(screen.getByTestId("signup-error")).toHaveTextContent("Please complete: your password a second time.");
  type("signup-password-confirm", "securepass2");
  expect(screen.getByTestId("signup-password-mismatch")).toBeInTheDocument();
  next();
  expect(screen.getByTestId("signup-error")).toHaveTextContent("The two passwords don't match.");
  expect(screen.queryByTestId("signup-step-profile")).toBeNull();
  type("signup-password-confirm", "securepass1");
  expect(screen.queryByTestId("signup-password-mismatch")).toBeNull();
  next();
  expect(screen.getByTestId("signup-step-profile")).toBeInTheDocument();
});

test("each password box has its own show button", () => {
  open();
  fireEvent.click(screen.getByRole("button", { name: "Show password" }));
  expect(screen.getByLabelText(/^Password/)).toHaveAttribute("type", "text");
  expect(screen.getByLabelText(/^Confirm password/)).toHaveAttribute("type", "password");
  fireEvent.click(screen.getByRole("button", { name: "Show confirmed password" }));
  expect(screen.getByLabelText(/^Confirm password/)).toHaveAttribute("type", "text");
});

test("Continue says what is still missing", () => {
  open();
  type("signup-first-name", "Ada");
  next();
  expect(screen.getByTestId("signup-error")).toHaveTextContent(
    "Please complete: last name, a valid email, phone, state or province, a password of at least 8 characters.");
});

test.each([
  ["/signup?role=horse_owner", "Tell Us About Your Horse"],
  ["/signup?profile_type=farrier&role=service_provider", "Tell Us About the Services You Provide"],
])("the profile step of %s asks in words that fit", (path, words) => {
  open(path);
  fillAccount();
  type("signup-password-confirm", "securepass1");
  next();
  expect(screen.getByRole("heading", { name: words })).toBeInTheDocument();
});

test("once the account exists there is no Back to a second sign-up, and the second password is not sent", async () => {
  await toPlans();
  expect(screen.queryByTestId("signup-step-back")).toBeNull();
  expect(screen.getByTestId("signup-account-created")).toBeInTheDocument();
  const signups = api.post.mock.calls.filter(([url]) => url === "/auth/signup");
  expect(signups).toHaveLength(1);
  expect(Object.keys(signups[0][1]).filter((k) => /password/.test(k))).toEqual(["password"]);
});

test.each([
  ["fails", async () => { throw new Error("offline"); }],
  ["comes back empty", async () => ({ data: [] })],
])("a plan list that %s says so and can be tried again", async (_name, answer) => {
  api.get.mockImplementation(async (url) => (url === "/billing/plans" ? answer() : { data: [] }));
  await toPlans();
  expect(await screen.findByTestId("signup-plan-failed")).toHaveTextContent("We couldn't load the plans.");
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/billing/plans").length;
  expect(reads()).toBe(1);
  api.get.mockImplementation(async () => ({ data: PLANS }));
  fireEvent.click(screen.getByTestId("signup-plan-retry"));
  expect(await screen.findByTestId("signup-tier-individual_owner")).toBeInTheDocument();
  expect(screen.queryByTestId("signup-plan-failed")).toBeNull();
  expect(reads()).toBe(2);
});

test("a custom plan is asked for at the support address", async () => {
  await toPlans();
  fireEvent.click(await screen.findByTestId("signup-tier-enterprise"));
  await waitFor(() => expect(screen.getByTestId("signup-contact-sales").getAttribute("href")).toMatch(/^mailto:support@equine-sync\.com\?/));
});

test("the path someone chose is named once, with one way to change it", () => {
  open("/signup?profile_type=farrier&role=service_provider");
  expect(screen.getByTestId("signup-enrollment-context")).toHaveTextContent("You're Signing Up As");
  expect(screen.getByTestId("signup-enrollment-context")).toHaveTextContent("Farrier");
  expect(screen.getByTestId("signup-change-enrollment")).toHaveAttribute("href", "/enroll");
  expect(screen.queryByTestId("signup-role-grid")).toBeNull();
});
