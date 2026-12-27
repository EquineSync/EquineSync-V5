// Terms 4.8 (#1594, founder's L15 "add both", 19 Nov 2026): wherever a plan is bought, the page says that the plan
// renews and how to cancel, before the button is pressed.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import PurchaseTerms, { CANCELLING_TERMS_PATH, renewalSentence } from "./PurchaseTerms";
import LegalPage from "../pages/LegalPage";
import { LEGAL_DOCS } from "../lib/legalVersions";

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
    + "Cancel any time with Manage in Stripe on the My Membership page. How cancelling works");
  const link = screen.getByRole("link", { name: "How cancelling works" });
  // The Terms' payments section holds the cancellation paragraph (LegalPage's sectionId of "4. Payments").
  expect(link).toHaveAttribute("href", "/terms#payments");
  // The purchase is not left behind: the Terms open beside it.
  expect(link).toHaveAttribute("target", "_blank");
});

test("on the My Membership page itself it says 'on this page', under the test id it is given", () => {
  show({ cycle: "annual", here: true, testid: "terms-here" });
  expect(screen.getByTestId("terms-here").textContent).toBe(
    "This plan renews automatically every year until you cancel. "
    + "Cancel any time with Manage in Stripe on this page. How cancelling works");
});

// #1754: the link must land on the Terms section that explains cancelling. The Terms page makes each section's id from
// its own heading, and its text is with an attorney: a renamed or renumbered heading would send the link to the top
// of the page with every test that pins "/terms#payments" still passing. This renders the Terms page itself and looks
// for the section the link names.
test("'How cancelling works' lands on a section of the Terms page that explains cancelling", () => {
  const [path, anchor] = CANCELLING_TERMS_PATH.split("#");
  expect(path).toBe(LEGAL_DOCS.terms.path);
  expect(anchor).toBeTruthy();
  const { container } = render(<MemoryRouter><LegalPage doc="terms" /></MemoryRouter>);
  const section = [...container.querySelectorAll("section[id]")].find((s) => s.id === anchor);
  expect(section).toBeDefined();
  // A sentence about cancelling a plan, not any "cancel": section 8's "Reply STOP to cancel" (SMS) must not do (the
  // independent read of #1754).
  const sentences = [...section.querySelectorAll("p")].flatMap((p) => p.textContent.split(/(?<=\.)\s+/));
  expect(sentences.filter((s) => /\bcancel/i.test(s) && /\b(subscription|plan)\b/i.test(s))).not.toHaveLength(0);
});
