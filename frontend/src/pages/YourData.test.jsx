// Founder, 12 Nov 2026: downloads and account deletion work; deleting cancels a card plan with no refund. The page
// shows what deleting would do before the person confirms, and an owner who has not paid can reach it.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, tokens } from "../lib/api";
import { isNativeShell } from "../lib/nativeShell";
import YourData from "./YourData";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, tokens: { clear: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: jest.fn(() => false) }));
jest.mock("../components/SessionsCard", () => () => <div data-testid="sessions-card">Sign out everywhere</div>);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const ALLOW = { decision: "allow", reason_code: "ok", message: null, plans_to_cancel: [], store_subscriptions: [] };

const PREVIEW = [
  { kind: "removed", title: "Removed when you delete", items: ["Your name, email address, phone number and photo on your account."] },
  { kind: "kept", title: "Kept", items: ["Bills, payments and your plan's history: they are financial records."] },
  { kind: "held", title: "Held", items: ["A legal hold stops the later clean-up of the records it covers until it is lifted."] },
];
const show = ({ check = ALLOW, preview = PREVIEW, consents = async () => ({ data: [] }),
  user = { id: "o", role: "horse_owner", barn_id: "barn-a", payment_required: true }, logout = jest.fn().mockResolvedValue(true) } = {}) => {
  api.get.mockImplementation((url) => url === "/my-practice-photo-consents" ? consents() : url === "/account/deletion-check"
    ? (check instanceof Error ? Promise.reject(check) : Promise.resolve({ data: check }))
    : url === "/account/deletion-preview"
      ? (preview instanceof Error ? Promise.reject(preview) : Promise.resolve({ data: { sections: preview } }))
      : Promise.resolve({ data: { account: { email: "o@example.test" } } }));
  useAuth.mockReturnValue({ user, logout });
  render(
    <MemoryRouter initialEntries={["/settings/your-data"]}>
      <Routes>
        <Route path="/settings/your-data" element={<YourData />} />
        <Route path="/login" element={<div>Sign in page</div>} />
        <Route path="/billing/subscription" element={<div>Billing page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  return logout;
};
const confirmBox = () => screen.findByLabelText("Type DELETE to confirm");
const deleteButton = () => screen.getByRole("button", { name: /Delete My Account/ });

beforeEach(() => { jest.clearAllMocks(); isNativeShell.mockReturnValue(false); });

test("the page offers download, sign out everywhere and delete", async () => {
  show();
  expect(screen.getByTestId("your-data-download-contents")).toHaveTextContent(
    "the records about you in your current barn: your profile, your guardian links, incidents you reported, and your own activity log; and, wherever they are kept, your bills, subscription history, rider health records, tack, recurring orders, saved report settings and, if you are a provider, your licence checks. Messages are not included. We record that you asked for it.");
  expect(screen.getByRole("button", { name: /Download Your Data/ })).toBeInTheDocument();
  expect(screen.getByTestId("sessions-card")).toBeInTheDocument();
  expect(await confirmBox()).toBeInTheDocument();
});

// The Privacy Policy sends people to "Settings, Your Data, Delete Account".
test("the page and its sections carry the names the Privacy Policy gives", async () => {
  show();
  expect(await confirmBox()).toBeInTheDocument();
  expect(screen.getAllByRole("heading").map((heading) => heading.textContent))
    .toEqual(expect.arrayContaining(["Your Data", "Download Your Data", "Delete Account"]));
});

test("with guardian_terms on, the download names agreements to the Terms given for a child or for you (#1587 PR 4)", async () => {
  show({ user: { id: "o", role: "horse_owner", barn_id: "barn-a", payment_required: true, guardian_terms: true } });
  expect(screen.getByTestId("your-data-download-contents")).toHaveTextContent(
    "and, wherever they are kept, your bills, subscription history, rider health records, tack, recurring orders, saved report settings, agreements to the Terms you gave for a child or that a guardian gave for you and, if you are a provider, your licence checks.");
  expect(await confirmBox()).toBeInTheDocument();
});

test("a word other than DELETE sends nothing, even when the form is submitted", async () => {
  show();
  fireEvent.change(await confirmBox(), { target: { value: "delete" } });
  expect(deleteButton()).toBeDisabled();
  fireEvent.submit(deleteButton().closest("form"));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  expect(deleteButton()).toBeEnabled();
});

test("deleting confirms to the server, signs out on this device and goes to sign in", async () => {
  api.post.mockResolvedValue({ data: { ok: true } });
  const logout = show();
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByText("Sign in page")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/account/delete", { confirm: true, acknowledge_store_subscription: false });
  expect(logout).toHaveBeenCalledTimes(1);
  expect(tokens.clear).toHaveBeenCalled();
});

test("a double submit deletes once", async () => {
  let finish;
  api.post.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  show();
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  const form = deleteButton().closest("form");
  fireEvent.submit(form);
  fireEvent.submit(form);
  fireEvent.click(screen.getByTestId("your-data-delete"));
  expect(screen.getByTestId("your-data-delete")).toHaveTextContent("Deleting…");
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: { ok: true } });
  expect(await screen.findByText("Sign in page")).toBeInTheDocument();
});

test("a sign-out that fails after deletion still clears this device and leaves", async () => {
  api.post.mockResolvedValue({ data: { ok: true } });
  show({ logout: jest.fn().mockRejectedValue(new Error("gone")) });
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByText("Sign in page")).toBeInTheDocument();
  expect(tokens.clear).toHaveBeenCalled();
});

test("a refusal is shown in the server's words and the person stays signed in", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "sole_barn_admin", message: "This account is the only admin/owner on its barn." } } } });
  const logout = show();
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByTestId("your-data-delete-error")).toHaveTextContent("This account is the only admin/owner on its barn.");
  expect(logout).not.toHaveBeenCalled();
  expect(tokens.clear).not.toHaveBeenCalled();
  expect(screen.queryByRole("link", { name: "Go to My Membership" })).not.toBeInTheDocument();
});

test("a plan that could not be cancelled sends the person to Billing and deletes nothing", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "subscription_cancel_failed", message: "We could not cancel your plan, so your account was not deleted." } } } });
  const logout = show({ check: { ...ALLOW, plans_to_cancel: [{ plan_tier_code: "individual_owner" }] } });
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByRole("link", { name: "Go to My Membership" })).toHaveAttribute("href", "/billing/subscription");
  expect(logout).not.toHaveBeenCalled();
});

test("where nobody can cancel in the app, the refusal sends the person to support, not to Billing", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "subscription_cancel_unavailable", message: "Email support@equine-sync.com to cancel your plan and delete your account." } } } });
  show({ check: { ...ALLOW, plans_to_cancel: [{ plan_tier_code: "individual_owner" }] } });
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByTestId("your-data-delete-error")).toHaveTextContent("Email support@equine-sync.com");
  expect(screen.queryByRole("link", { name: "Go to My Membership" })).not.toBeInTheDocument();
});

test("a barn plan the person pays for is explained before any button", async () => {
  show({ check: { decision: "block", reason_code: "facility_plan_payer", plans_to_cancel: [], store_subscriptions: [],
    facility_plans: [{ plan_tier_code: "starter_barn" }], message: "You pay for your barn's EquineSync plan, so your account was not deleted." } });
  expect(await screen.findByTestId("your-data-delete-blocked")).toHaveTextContent("You pay for your barn's EquineSync plan");
  expect(screen.queryByRole("button", { name: /Delete My Account/ })).not.toBeInTheDocument();
});

test("the plan words show before confirming, only when a plan will be cancelled", async () => {
  show({ check: { ...ALLOW, plans_to_cancel: [{ plan_tier_code: "individual_owner", status: "active" }] } });
  expect(await screen.findByTestId("your-data-plan-cancel")).toHaveTextContent(
    "cancels your EquineSync plan now. You will not be billed again, and there is no refund");
});

test("no plan words and no store warning when there is nothing to cancel", async () => {
  show();
  await confirmBox();
  expect(screen.queryByTestId("your-data-plan-cancel")).not.toBeInTheDocument();
  expect(screen.queryByTestId("your-data-store-warning")).not.toBeInTheDocument();
});

test("a store subscription needs the tick box, and the acknowledgement is sent", async () => {
  api.post.mockResolvedValue({ data: { ok: true } });
  show({ check: { ...ALLOW, store_subscriptions: [{ plan_tier_code: "individual_owner", manage_through: "the App Store" }] } });
  expect(await screen.findByTestId("your-data-store-warning")).toHaveTextContent(
    "Your subscription through the App Store keeps charging until you cancel it there.");
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  expect(deleteButton()).toBeDisabled();
  fireEvent.click(screen.getByTestId("your-data-store-ack"));
  expect(deleteButton()).toBeEnabled();
  fireEvent.click(deleteButton());
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/account/delete", { confirm: true, acknowledge_store_subscription: true }));
});

test("an account found unavailable on deleting reads the check again and shows why, with no form", async () => {
  // 21f: the check passed, the deletion was refused (a hold placed in between): the page reloads the check and the
  // form goes, so a second press sends nothing.
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "account_deletion_unavailable", message: "Your account can't be deleted right now. Please contact support." } } } });
  let checks = 0;
  api.get.mockImplementation((url) => url === "/account/deletion-check"
    ? Promise.resolve({ data: (checks += 1) === 1 ? ALLOW : { decision: "block", reason_code: "account_deletion_unavailable",
        message: "Your account can't be deleted right now. Please contact support.", plans_to_cancel: [], store_subscriptions: [] } })
    : url === "/account/deletion-preview" ? Promise.resolve({ data: { sections: PREVIEW } })
      : Promise.resolve({ data: { account: { email: "o@example.test" } } }));
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner" }, logout: jest.fn() });
  render(<MemoryRouter><YourData /></MemoryRouter>);
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByTestId("your-data-delete-blocked")).toHaveTextContent("Your account can't be deleted right now. Please contact support.");
  expect(screen.queryByRole("button", { name: /Delete My Account/ })).not.toBeInTheDocument();
  expect(screen.queryByTestId("your-data-delete-error")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(checks).toBe(2);
  expect(screen.queryByTestId("your-data-delete-notice")).not.toBeInTheDocument();
});

test("a held refusal after a plan was cancelled keeps the server's words above the blocked message", async () => {
  // Review of #1492: the person must still read that their plan was cancelled with no refund.
  const cancelled = "Your plan was cancelled, with no refund, but your account can't be deleted right now. Please contact support.";
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "account_deletion_unavailable", message: cancelled, plans_cancelled: 1 } } } });
  let checks = 0;
  api.get.mockImplementation((url) => url === "/account/deletion-check"
    ? Promise.resolve({ data: (checks += 1) === 1 ? ALLOW : { decision: "block", reason_code: "account_deletion_unavailable",
        message: "Your account can't be deleted right now. Please contact support.", plans_to_cancel: [], store_subscriptions: [] } })
    : url === "/account/deletion-preview" ? Promise.resolve({ data: { sections: PREVIEW } })
      : Promise.resolve({ data: { account: { email: "o@example.test" } } }));
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner" }, logout: jest.fn() });
  render(<MemoryRouter><YourData /></MemoryRouter>);
  fireEvent.change(await confirmBox(), { target: { value: "DELETE" } });
  fireEvent.click(deleteButton());
  expect(await screen.findByTestId("your-data-delete-blocked")).toBeInTheDocument();
  expect(screen.getByTestId("your-data-delete-notice")).toHaveTextContent(cancelled);
  expect(screen.queryByRole("button", { name: /Delete My Account/ })).not.toBeInTheDocument();
});

test("an account that may not be deleted is told why and offered no button", async () => {
  show({ check: { decision: "block", reason_code: "sole_barn_admin", message: "Transfer barn ownership first.",
    plans_to_cancel: [], store_subscriptions: [] } });
  expect(await screen.findByTestId("your-data-delete-blocked")).toHaveTextContent("Transfer barn ownership first.");
  expect(screen.queryByRole("button", { name: /Delete My Account/ })).not.toBeInTheDocument();
});

test("a check that fails offers a retry, not the button", async () => {
  show({ check: new Error("offline") });
  expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Delete My Account/ })).not.toBeInTheDocument();
});

test("download saves the file on the web", async () => {
  global.URL.createObjectURL = jest.fn(() => "blob:x");
  global.URL.revokeObjectURL = jest.fn();
  const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  show();
  fireEvent.click(screen.getByRole("button", { name: /Download Your Data/ }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledWith("/account/export");
  click.mockRestore();
});

test("inside the app the page says a file cannot be saved there and asks for nothing", async () => {
  isNativeShell.mockReturnValue(true);
  show();
  expect(screen.getByTestId("your-data-download-native")).toHaveTextContent("This app cannot save files yet.");
  expect(screen.queryByRole("button", { name: /Download Your Data/ })).not.toBeInTheDocument();
  await confirmBox();
  expect(api.get).not.toHaveBeenCalledWith("/account/export");
});

test("what is removed, kept and held is shown before the person can confirm", async () => {
  show();
  await confirmBox();
  expect(screen.getByTestId("your-data-preview-removed")).toHaveTextContent("Removed when you delete");
  expect(screen.getByTestId("your-data-preview-kept")).toHaveTextContent("Bills, payments and your plan's history");
  expect(screen.getByTestId("your-data-preview-held")).toHaveTextContent("A legal hold stops the later clean-up");
});

test.each([["unreachable", new Error("offline")], ["empty", []], ["missing", null]])(
  "without the preview (%s) there is no delete button", async (_label, preview) => {
    show({ preview });
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Delete My Account/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId("your-data-delete-preview")).not.toBeInTheDocument();
  });

test.each([
  ["empty", []],
  ["malformed", [{ consent_id: "invalid", granted_at: "2026-11-02T12:30:00Z" }]],
])("fresh Your Data remains dormant for a pending then %s photo consent list", async (_label, data) => {
  let finish;
  show({ consents: () => new Promise(resolve => { finish = resolve; }) });
  expect(screen.queryByRole("region", { name: "Practice photo consents" })).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/my-practice-photo-consents", { _expectedUser: "o", _expectedBarn: "barn-a" });
  await act(async () => finish({ data }));
  expect(screen.queryByText(/photo consent/i)).toBeNull();
  expect(screen.queryByRole("region", { name: "Practice photo consents" })).toBeNull();
});

test("fresh Your Data lets the current grantor withdraw a former barn consent during switch-off", async () => {
  const id = "b".repeat(64);
  let rows = [{ consent_id: id, granted_at: "2026-11-02T12:30:00Z", former_barn: true }];
  api.delete.mockImplementation(async () => { rows = []; return { status: 204 }; });
  show({ consents: async () => ({ data: rows }), user: { id: "original", role: "groom", barn_id: "home" } });
  expect(await screen.findByText(/Granted at a former barn/)).toBeVisible();
  expect(screen.getByText("Reference ending bbbbbbbb")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /^Withdraw photo consent: Granted at a former barn / }));
  expect(await screen.findByText("Photo consent withdrawn.")).toBeVisible();
  expect(await screen.findByText("No outstanding practice photo consents to withdraw here.")).toBeVisible();
  expect(api.delete).toHaveBeenCalledWith("/practice-media/" + id, { _expectedUser: "original", _expectedBarn: "home" });
  expect(screen.queryByRole("button", { name: /Withdraw photo consent/i })).toBeNull();
});

test("Your Data skips consent discovery for an unrecognized role", async () => {
  show({ user: { id: "o", barn_id: "barn-a", role: "unknown" } });
  await confirmBox();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/my-practice-photo-consents");
  expect(screen.queryByText(/photo consent/i)).toBeNull();
});
