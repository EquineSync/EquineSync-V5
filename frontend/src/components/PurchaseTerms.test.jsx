// Terms 4.8 (#1594, founder's L15 "add both", 19 Nov 2026): wherever a plan is bought, the page says that the plan
// renews and how to cancel, before the button is pressed.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import PurchaseTerms, { renewalSentence } from "./PurchaseTerms";

const show = (props) => render(<MemoryRouter><PurchaseTerms {...props} /></MemoryRouter>);

test.each([
  ["monthly", "This plan renews automatically every month until you cancel."],
  ["six_month", "This plan renews automatically every six months until you cancel."],
  ["annual", "This plan renews automatically every year until you cancel."],
])("a %s plan says how often it renews", (cycle, words) => {
  expect(renewalSentence(cycle)).toBe(words);
});

test("with no one cycle to name, it still says a plan renews until cancelled", () => {
  expect(renewalSentence(undefined)).toBe("A plan renews automatically each billing period until you cancel.");
  expect(renewalSentence("weekly")).toBe("A plan renews automatically each billing period until you cancel.");
});

test("it names the way to cancel and links to how cancelling works", () => {
  show({ cycle: "monthly" });
  expect(screen.getByTestId("purchase-terms").textContent).toBe(
    "This plan renews automatically every month until you cancel. "
    + "Cancel any time with Manage in Stripe on the Subscription page. How cancelling works");
  const link = screen.getByRole("link", { name: "How cancelling works" });
  // The Terms' payments section holds the cancellation paragraph (LegalPage's sectionId of "4. Payments").
  expect(link).toHaveAttribute("href", "/terms#payments");
  // The purchase is not left behind: the Terms open beside it.
  expect(link).toHaveAttribute("target", "_blank");
});

test("on the Subscription page itself it says 'on this page', under the test id it is given", () => {
  show({ cycle: "annual", here: true, testid: "terms-here" });
  expect(screen.getByTestId("terms-here").textContent).toBe(
    "This plan renews automatically every year until you cancel. "
    + "Cancel any time with Manage in Stripe on this page. How cancelling works");
});
