// FD-2026-09-27-37 slice two: the return page shows the bank-transfer pending
// and returned states (terms 3.2, 3.4, 3.6) and the receipt breakdown (section 6).
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
import { api } from "../lib/api";
import TrainerPackagePurchase from "./TrainerPackagePurchase";
import { creditLine } from "../components/PackageCreditHistory";

const base = { id: "tpp_1", package_name: "Ten lessons", lesson_credits_total: 10, lesson_credits_remaining: 0,
  package_price_cents: 16050, trainer_proceeds_cents: 15000, platform_service_fee_cents: 1050 };

function show(row, query = "?paid=1") {
  api.get.mockResolvedValue({ data: [row] });
  return render(
    <MemoryRouter initialEntries={[`/billing/trainer-packages/tpp_1${query}`]}>
      <Routes><Route path="/billing/trainer-packages/:purchaseId" element={<TrainerPackagePurchase />} /></Routes>
    </MemoryRouter>,
  );
}

test("a pending bank transfer explains the settlement wait and itemises the discount", async () => {
  show({ ...base, status: "pending", payment_rail: "bank_transfer", discount_cents: 321, amount_cents: 15729, price: 157.29 });
  expect(await screen.findByTestId("trainer-package-purchase-awaiting-settlement")).toHaveTextContent("4 business days");
  expect(screen.queryByTestId("trainer-package-purchase-pending")).toBeNull();
  const receipt = screen.getByTestId("trainer-package-receipt");
  expect(receipt).toHaveTextContent("$160.50");
  expect(receipt).toHaveTextContent("Bank transfer discount");
  expect(receipt).toHaveTextContent("$3.21");
  expect(receipt).toHaveTextContent("You pay");
  expect(receipt).toHaveTextContent("$157.29");
  expect(receipt).toHaveTextContent("Trainer receives");
  expect(receipt).toHaveTextContent("$150.00");
  expect(receipt).toHaveTextContent("EquineSync platform service fee");
});

test("a returned bank transfer says no credits were issued and names the fee", async () => {
  show({ ...base, status: "failed", payment_rail: "bank_transfer", discount_cents: 321, amount_cents: 15729, returned_payment_fee_due_cents: 2500 }, "");
  const failed = await screen.findByTestId("trainer-package-purchase-failed");
  expect(failed).toHaveTextContent("No lesson credits were issued");
  expect(failed).toHaveTextContent("$25.00 returned-payment fee");
});

test("a card purchase still shows the waiting-for-confirmation text while pending", async () => {
  show({ ...base, status: "pending", payment_rail: "card", discount_cents: 0, price: 160.5 });
  expect(await screen.findByTestId("trainer-package-purchase-pending")).toBeInTheDocument();
  expect(screen.queryByTestId("trainer-package-purchase-awaiting-settlement")).toBeNull();
  expect(screen.getByTestId("trainer-package-receipt")).not.toHaveTextContent("discount");
});

test("F-26-6: the headline follows the purchase state, not the query string", async () => {
  show({ ...base, status: "active", payment_rail: "bank_transfer", lesson_credits_remaining: 4, price: 157.29 }, "");
  await screen.findByTestId("trainer-package-purchase-tpp_1");
  expect(screen.getByText("Paid — your lesson credits are ready.")).toBeInTheDocument();
  expect(screen.queryByText("This purchase was not completed.")).toBeNull();
});

// #1775 (the lead's ruling, 29 Nov 2026): a bank account that failed microdeposit verification was never debited.
// The purchase is cancelled with no fee, and the page says so in the words of the buyer's notice, never "returned".
test("a bank account that could not be verified says no payment was taken and no fee applies", async () => {
  show({ ...base, status: "failed", payment_rail: "bank_transfer", settlement_status: "verification_failed",
    discount_cents: 321, amount_cents: 15729 }, "");
  const failed = await screen.findByTestId("trainer-package-purchase-failed");
  expect(failed.textContent).toBe("Your bank account could not be verified, so no payment was taken and no lesson "
    + "credits were issued. No fee applies. You can buy the package again with a card or another bank account.");
  expect(screen.getByText("Your bank account could not be verified; this purchase is cancelled.")).toBeInTheDocument();
  expect(screen.queryByText(/returned/i)).toBeNull();
  expect(screen.queryByText(/\$25\.00/)).toBeNull();
});

test("a returned transfer keeps its own words and fee, whatever else the row says", async () => {
  show({ ...base, status: "failed", payment_rail: "bank_transfer", settlement_status: "returned",
    returned_payment_fee_due_cents: 2500 }, "");
  const failed = await screen.findByTestId("trainer-package-purchase-failed");
  expect(failed).toHaveTextContent("Your bank transfer was returned unpaid.");
  expect(failed).toHaveTextContent("$25.00 returned-payment fee");
  expect(screen.getByText("Your bank transfer was returned; this purchase is cancelled.")).toBeInTheDocument();
});

// FF-14-R007 (a): the purchase page also lists the lesson each credit was used on.
test("a purchase with credits used opens its credit history", async () => {
  const use = { lesson_id: "l1", kind: "lesson", lesson_start: "2026-12-02T16:00:00+00:00", used_at: "2026-12-02T17:30:00+00:00", returned: false, returned_at: null, returned_to: null };
  show({ ...base, status: "active", lesson_credits_remaining: 9, barn_timezone: "America/Denver", credit_uses: [use] }, "");
  const history = await screen.findByTestId("trainer-package-purchase-history");
  await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
  expect(history).toHaveTextContent(creditLine(use, "America/Denver"));
});

test("a purchase without a history in the answer shows none", async () => {
  show({ ...base, status: "active", lesson_credits_remaining: 10 }, "");
  await screen.findByTestId("trainer-package-purchase-tpp_1");
  expect(screen.queryByTestId("trainer-package-purchase-history")).toBeNull();
});
