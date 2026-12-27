// What a page that sells a plan says before its button is pressed (Terms 4.8; #1594, the founder's L15 answer of
// 19 Nov 2026): that the plan renews until it is cancelled, the way to cancel, and where cancelling is explained.
// One file, so every page that sells a plan says the same thing.
//
// True of today's code: a plan bought on the web is cancelled in Stripe's portal, which "Manage in Stripe" on the
// My Membership page opens. A plan bought inside the app is not sold with these words: the store's own sheet states
// its terms, and the store manages its cancellation.
import React from "react";
import { Link } from "react-router-dom";

const EVERY = { monthly: "every month", six_month: "every six months", annual: "every year" };

// With one cycle to name, the plan's own period is said. A list of plans, each with cycles of its own, names none.
export const renewalSentence = (cycle) => (EVERY[cycle]
  ? `This plan renews automatically ${EVERY[cycle]} until you cancel.`
  : "A plan renews automatically each billing period until you cancel.");

// The Terms page gives each section an id made from its heading (LegalPage's sectionId): "4. Payments" holds the
// cancellation paragraph.
export const CANCELLING_TERMS_PATH = "/terms#payments";

// `here`: the page is the My Membership page itself, so the way to cancel is "on this page".
// `id`: the paragraph's id, so the button it speaks for can name it in aria-describedby (#1754). The words are on screen
// beside or above the button; tied to it, they are also heard with the button by a keyboard or screen-reader user.
export default function PurchaseTerms({ cycle, here = false, id, testid = "purchase-terms", className = "", linkClassName = "" }) {
  return (
    <p id={id} className={className} data-testid={testid}>
      {renewalSentence(cycle)} Cancel any time with Manage in Stripe on {here ? "this page" : "the My Membership page"}.{" "}
      {/* Opens beside the purchase, which is not left behind. */}
      <Link to={CANCELLING_TERMS_PATH} target="_blank" rel="noopener noreferrer" className={linkClassName}>How cancelling works</Link>
    </p>
  );
}
