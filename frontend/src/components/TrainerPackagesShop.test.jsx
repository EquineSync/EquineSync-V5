// G1 close-out A6: the owner's package shop opens hosted Checkout and shows
// the API's refusals verbatim, charging nothing.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { toast } from "sonner";
import { api } from "../lib/api";
import TrainerPackagesShop from "./TrainerPackagesShop";
import { creditLine } from "./PackageCreditHistory";
import LessonPackages from "../pages/LessonPackages";

// The API's `price` is the Package Price (proceeds plus the 7% platform
// service fee, FD-2026-09-27-37); the shop shows that one figure and no fee line.
const pkg = { id: "tpkg_1", name: "Ten lessons", trainer_name: "Avery Trainer", price: 481.5, trainer_proceeds_cents: 45000, platform_service_fee_cents: 3150, package_price_cents: 48150, ach_discount_cents: 963, ach_price_cents: 47187, lesson_credits: 10, active: true };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/trainer-packages") return Promise.resolve({ data: [pkg] });
    if (url === "/trainer-package-purchases") return Promise.resolve({ data: [] });
    if (url === "/trainer-packages/buyable-riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley Rider" }] });
    if (url === "/trainer-packages/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  delete window.location;
  window.location = { assign: jest.fn(), href: "http://localhost/" };
});

test("buying for a rider starts the API checkout and follows its URL", async () => {
  api.post.mockResolvedValue({ data: { url: "https://checkout.stripe.test/s/abc", stripe_checkout_session_id: "cs_test" } });
  render(<TrainerPackagesShop />);
  await userEvent.selectOptions(await screen.findByTestId("trainer-package-rider"), "r1");
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-packages/tpkg_1/purchase", { rider_id: "r1", payment_rail: "card", credit_expiry_seen: null }));
  await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://checkout.stripe.test/s/abc"));
});

test("the expiry terms the shop showed go with the purchase (FF-14-R006)", async () => {
  const terms = { expires: true, expires_after_days: 90, at_expiry: "forfeit", refund_form: null, terms_version: 1 };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/trainer-packages" ? [{ ...pkg, credit_expiry: terms }]
    : url === "/trainer-packages/buyable-riders" ? [{ id: "r1", full_name: "Riley Rider" }] : [] }));
  api.post.mockResolvedValue({ data: { url: "https://checkout.stripe.test/s/abc" } });
  render(<TrainerPackagesShop />);
  expect(await screen.findByTestId("shop-package-terms-tpkg_1")).toHaveTextContent("Credits expire 90 days after they are issued.");
  await userEvent.selectOptions(await screen.findByTestId("trainer-package-rider"), "r1");
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-packages/tpkg_1/purchase", { rider_id: "r1", payment_rail: "card", credit_expiry_seen: terms }));
});

test("terms that changed since the shop loaded are refused and the packages load again", async () => {
  const detail = "This package's terms changed since you opened it. Review them, then choose Buy again. Nothing was charged.";
  api.post.mockRejectedValue({ response: { status: 409, data: { detail } } });
  render(<TrainerPackagesShop />);
  await userEvent.selectOptions(await screen.findByTestId("trainer-package-rider"), "r1");
  const loads = () => api.get.mock.calls.filter(([url]) => url === "/trainer-packages").length;
  const before = loads();
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  expect(await screen.findByTestId("trainer-package-notice")).toHaveTextContent(detail);
  await waitFor(() => expect(loads()).toBe(before + 1));
  expect(window.location.assign).not.toHaveBeenCalled();
});

test("if the reload after a 409 fails, the refusal and the last packages stay on screen (CodeRabbit, 16 Nov)", async () => {
  const detail = "This package's terms changed since you opened it. Review them, then choose Buy again. Nothing was charged.";
  api.post.mockRejectedValue({ response: { status: 409, data: { detail } } });
  const bought = { id: "tpp_kept", package_name: "Ten lessons", price: 481.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 4 };
  const first = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === "/trainer-package-purchases" ? Promise.resolve({ data: [bought] }) : first(url)));
  render(<TrainerPackagesShop />);
  await userEvent.selectOptions(await screen.findByTestId("trainer-package-rider"), "r1");
  expect(await screen.findByTestId("shop-purchase-tpp_kept")).toBeInTheDocument();
  api.get.mockImplementation(() => Promise.reject(new Error("offline")));  // every read of the reload fails
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  expect(await screen.findByTestId("trainer-package-notice")).toHaveTextContent(detail);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-packages/buyable-riders"));
  await new Promise((resolve) => setTimeout(resolve, 0));  // let the failed reload settle
  expect(screen.getByTestId("trainer-package-notice")).toHaveTextContent(detail);
  const again = screen.getByTestId("shop-package-buy-tpkg_1");
  expect(again).toBeEnabled();  // the riders were kept too, so the buyer can try again
  expect(screen.getByTestId("shop-purchase-tpp_kept")).toBeInTheDocument();  // and the purchases (lead's reviewer, 17 Nov)
  await userEvent.click(again);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
});

test("a refusal from the API is shown as returned and nothing navigates", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This trainer has not completed payout onboarding." } } });
  render(<TrainerPackagesShop />);
  await userEvent.selectOptions(await screen.findByTestId("trainer-package-rider"), "r1");
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  expect(await screen.findByTestId("trainer-package-notice")).toHaveTextContent("This trainer has not completed payout onboarding.");
  expect(window.location.assign).not.toHaveBeenCalled();
});

test("buying without choosing a rider never reaches the API", async () => {
  render(<TrainerPackagesShop />);
  await screen.findByTestId("trainer-package-rider");
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  expect(api.post).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalled();
});

test("the shop shows the one regular price with no fee line (FD-2026-09-27-37 clause 2.1)", async () => {
  render(<TrainerPackagesShop />);
  const card = await screen.findByTestId("shop-package-tpkg_1");
  expect(card).toHaveTextContent("$481.50");
  expect(card).not.toHaveTextContent("$450.00");
  expect(card).not.toHaveTextContent(/fee/i);
});

test("when bank transfer is offered, the rail is chosen here with both prices shown before anything is authorised", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/trainer-packages") return Promise.resolve({ data: [pkg] });
    if (url === "/trainer-packages/buyable-riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley Rider" }] });
    if (url === "/trainer-packages/payment-options") return Promise.resolve({ data: { rails: [
      { rail: "card", label: "Card", discount_bps: 0 },
      { rail: "bank_transfer", label: "Bank transfer", discount_bps: 200, settlement_business_days: 4, returned_payment_fee_cents: 2500 },
    ] } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: { url: "https://checkout.stripe.test/s/ach" } });
  render(<TrainerPackagesShop />);
  await userEvent.selectOptions(await screen.findByTestId("trainer-package-rider"), "r1");
  await userEvent.click(screen.getByTestId("shop-package-buy-tpkg_1"));
  expect(api.post).not.toHaveBeenCalled();

  const chooser = await screen.findByTestId("shop-rail-chooser-tpkg_1");
  expect(screen.getByTestId("shop-rail-card-tpkg_1")).toHaveTextContent("$481.50");
  const bank = screen.getByTestId("shop-rail-bank-tpkg_1");
  expect(bank).toHaveTextContent("save $9.63");      // 2% of $481.50, rounded down
  expect(bank).toHaveTextContent("$471.87");
  expect(bank).toHaveTextContent("4 business days");
  expect(bank).toHaveTextContent("$25.00 returned-payment fee");

  await userEvent.click(bank.querySelector("input"));
  await userEvent.click(screen.getByTestId("shop-rail-continue-tpkg_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-packages/tpkg_1/purchase", { rider_id: "r1", payment_rail: "bank_transfer", credit_expiry_seen: null }));
  await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://checkout.stripe.test/s/ach"));
  expect(chooser).toBeInTheDocument();
});

test("a pending bank-transfer purchase is labelled as awaiting the transfer", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/trainer-packages") return Promise.resolve({ data: [pkg] });
    if (url === "/trainer-package-purchases") return Promise.resolve({ data: [
      { id: "tpp_1", package_name: "Ten lessons", price: 471.87, status: "pending", payment_rail: "bank_transfer", lesson_credits_total: 10, lesson_credits_remaining: 0 },
      { id: "tpp_2", package_name: "Ten lessons", price: 471.87, status: "failed", payment_rail: "bank_transfer", lesson_credits_total: 10, lesson_credits_remaining: 0 },
    ] });
    return Promise.resolve({ data: [] });
  });
  render(<TrainerPackagesShop />);
  expect(await screen.findByTestId("shop-purchase-tpp_1")).toHaveTextContent("awaiting bank transfer");
  expect(screen.getByTestId("shop-purchase-tpp_2")).toHaveTextContent("payment returned");
});

// #1775: a bank account that failed microdeposit verification was never debited; its purchase is not "payment returned".
test("a purchase whose bank account could not be verified is labelled so, not as a returned payment", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/trainer-packages") return Promise.resolve({ data: [pkg] });
    if (url === "/trainer-package-purchases") return Promise.resolve({ data: [
      { id: "tpp_3", package_name: "Ten lessons", price: 471.87, status: "failed", payment_rail: "bank_transfer",
        settlement_status: "verification_failed", lesson_credits_total: 10, lesson_credits_remaining: 0 },
      { id: "tpp_4", package_name: "Ten lessons", price: 471.87, status: "failed", payment_rail: "bank_transfer",
        settlement_status: "returned", lesson_credits_total: 10, lesson_credits_remaining: 0 },
    ] });
    return Promise.resolve({ data: [] });
  });
  render(<TrainerPackagesShop />);
  const unverified = await screen.findByTestId("shop-purchase-tpp_3");
  expect(unverified).toHaveTextContent("bank account not verified");
  expect(unverified).not.toHaveTextContent("payment returned");
  expect(screen.getByTestId("shop-purchase-tpp_4")).toHaveTextContent("payment returned");
});

test("the buyer reads a package's expiry terms before buying, and each purchase's expiry", async () => {
  const expiring = { ...pkg, id: "tpkg_x", credit_expiry: { expires: true, expires_after_days: 60, at_expiry: "refund", refund_form: "cash", terms_version: 1 } };
  const bought = { id: "tpp_x", package_name: "Ten lessons", price: 481.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 4, activated_at: "2025-11-02T12:00:00+00:00",
    credit_expiry: expiring.credit_expiry, credit_expires_at: "2026-01-01T12:00:00+00:00" };
  api.get.mockImplementation((url) => {
    if (url === "/trainer-packages") return Promise.resolve({ data: [pkg, expiring] });
    if (url === "/trainer-package-purchases") return Promise.resolve({ data: [bought] });
    if (url === "/trainer-packages/buyable-riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley Rider" }] });
    return Promise.resolve({ data: [] });
  });
  render(<TrainerPackagesShop />);
  expect(await screen.findByTestId("shop-package-terms-tpkg_x")).toHaveTextContent("Credits expire 60 days after they are issued. Unused credits are then refunded as cash, once the trainer confirms.");
  expect(screen.queryByTestId("shop-package-terms-tpkg_1")).not.toBeInTheDocument();  // never-expiring packages read as before
  expect(await screen.findByTestId("shop-purchase-expiry-tpp_x")).toHaveTextContent(/^Expired /);
});

test.each([[true, /^Expired Jan 1, 2099, 10:00\sAM MT\./], [false, /start before Jan 1, 2099, 10:00\sAM MT\.$/]])(
  "a purchase's expiry reads on the barn's clock with the zone named (expired: %s)", async (expired, words) => {
    const bought = { id: "tpp_z", package_name: "Ten lessons", price: 481.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 4,
      credit_expiry: { expires: true, expires_after_days: 60, at_expiry: "forfeit", terms_version: 1 }, credit_expires_at: "2099-01-01T17:00:00+00:00",
      expired, barn_timezone: "America/Denver" };
    api.get.mockImplementation((url) => Promise.resolve({ data: url === "/trainer-package-purchases" ? [bought] : [] }));
    render(<TrainerPackagesShop />);
    expect(await screen.findByTestId("shop-purchase-expiry-tpp_z")).toHaveTextContent(words);
  });

// FF-14-R006: the payer sees account credit held with each trainer, only while the API offers it.
test("account credit with trainers is listed when the API offers it, and absent when it answers 404", async () => {
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => url === "/trainer-credit-wallets"
    ? Promise.resolve({ data: { wallets: [
        { wallet_id: "barn|t1|me", trainer_user_id: "t1", trainer_name: "Avery Trainer", balance_cents: 10500 },
        { wallet_id: "barn|t2|me", trainer_user_id: "t2", trainer_name: "Spent Trainer", balance_cents: 0 }] } })
    : base(url));
  const { unmount } = render(<TrainerPackagesShop />);
  const list = await screen.findByTestId("shop-credit-wallets");
  expect(list).toHaveTextContent("Avery Trainer");
  expect(list).toHaveTextContent("$105.00");
  expect(list).not.toHaveTextContent("Spent Trainer");  // nothing held, nothing listed
  unmount();

  api.get.mockImplementation((url) => url === "/trainer-credit-wallets" ? Promise.reject({ response: { status: 404 } }) : base(url));
  render(<TrainerPackagesShop />);
  await screen.findByTestId("shop-package-tpkg_1");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-credit-wallets"));
  expect(screen.queryByTestId("shop-credit-wallets")).toBeNull();
});

test("the lesson packages page explains shared lesson credits once in its subtitle", async () => {
  render(<LessonPackages />);
  await screen.findByText("Ten lessons");
  const rule = "When a package covers a lesson, one credit is used when that rider’s lesson with the trainer is completed. " +
    "A rider's credits are shared: any of them can be used for the rider's lessons with that trainer, whoever bought them.";
  const heading = screen.getByRole("heading", { level: 1, name: "Lesson Packages" });
  expect(within(heading.parentElement).getByText(rule, { exact: false })).toBeVisible();
  expect(screen.getAllByText(rule, { exact: false })).toHaveLength(1);
});

// FF-14-R007 (a): a family reads, on each of its purchases, the lesson each credit was used on and any credit given back.
test("each purchase opens its credit history on the barn's clock", async () => {
  const uses = [{ lesson_id: "l1", kind: "lesson", lesson_start: "2026-12-02T16:00:00+00:00", used_at: "2026-12-02T17:30:00+00:00", returned: false, returned_at: null, returned_to: null }];
  api.get.mockImplementation((url) => {
    if (url === "/trainer-packages") return Promise.resolve({ data: [pkg] });
    if (url === "/trainer-package-purchases") return Promise.resolve({ data: [
      { id: "tpp_h", package_name: "Ten lessons", price: 481.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 9, barn_timezone: "America/Denver", credit_uses: uses }] });
    return Promise.resolve({ data: [] });
  });
  render(<TrainerPackagesShop />);
  const history = await screen.findByTestId("shop-purchase-history-tpp_h");
  expect(within(screen.getByTestId("shop-purchase-tpp_h")).getByTestId("shop-purchase-history-tpp_h")).toBe(history);
  await userEvent.click(within(history).getByRole("button", { name: "Credit History" }));
  expect(within(history).getByRole("listitem")).toHaveTextContent(creditLine(uses[0], "America/Denver"));
});
