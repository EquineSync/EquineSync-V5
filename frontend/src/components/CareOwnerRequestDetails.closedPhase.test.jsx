import React from "react";
import { render, screen, within } from "@testing-library/react";
import CareOwnerRequestDetails from "./CareOwnerRequestDetails";

// G-079: a withdrawn or cancelled request is over. Its dates stay as what was asked, but it shows no date phase:
// not the phase label, the phase sentence or the ended note (core.care_owner_requests ENDED_NOTE says the barn
// reviews what happens next, which is not true of a closed request).
const ENDED_NOTE = "The requested dates have passed. Nothing went back to the earlier care and nothing was marked done on its own; the barn reviews what happens next.";
const SENTENCES = ["The requested dates have not started.",
  "Today falls within the requested dates. The request itself changes no care plan.", ENDED_NOTE];
const STATES = {
  upcoming: { phase: "upcoming", today: "2026-11-01", afterward: "review", review_required: false, end_review: null },
  in_effect: { phase: "in_effect", today: "2026-11-12", afterward: "review", review_required: false, end_review: null },
  ended: { phase: "ended", today: "2026-11-25", afterward: "review", review_required: false, end_review: null, note: ENDED_NOTE },
};
const CLOSED = {
  withdrawn: { status: "withdrawn", at: "2026-11-05T10:00:00+00:00", by: { user_id: "owner-1", name: "Olive Owner" }, reason: null },
  cancelled: { status: "cancelled", at: "2026-11-05T10:00:00+00:00", by: { user_id: "mgr-1", name: "Mia Manager" }, reason: "The vet advised against it." },
};
const request = (fields = {}) => ({
  id: "cor_1", horse_id: "h1", category: "care_change", details: "Synthetic change", duration: "temporary",
  temporary: { start_date: "2026-11-10", end_date: "2026-11-24", timezone: "America/New_York", afterward: "review" },
  status: "submitted", requested_by: { user_id: "owner-1", name: "Olive Owner" }, created_at: "2026-11-01T09:00:00+00:00",
  closed: null, status_history: [], ...fields,
});

describe.each(["owner", "barn"])("read by the %s side", audience => {
  test.each(Object.keys(CLOSED).flatMap(status => Object.keys(STATES).map(phase => [status, phase])))(
    "a %s request shows no date phase while its dates read %s", (status, phase) => {
      render(<CareOwnerRequestDetails audience={audience} item={request({ status, closed: CLOSED[status], temporary_state: STATES[phase] })} />);
      const details = screen.getByTestId("care-request-details-cor_1");
      expect(screen.queryByTestId("care-request-phase-cor_1")).toBeNull();
      SENTENCES.forEach(sentence => expect(details).not.toHaveTextContent(sentence));
      // What was asked, and what was recorded, stay.
      expect(screen.getByTestId("care-request-dates-cor_1")).toHaveTextContent("2026");
      expect(within(details).getByText("Asked for afterward: The barn reviews what happens next")).toBeInTheDocument();
      expect(screen.getByTestId("care-request-status-cor_1")).toHaveTextContent(status === "withdrawn" ? "Withdrawn" : "Cancelled");
      expect(details).toHaveTextContent(status === "withdrawn" ? "Withdrawn " : "Reason: The vet advised against it.");
    });

  test.each(Object.keys(STATES))("an open request still shows its date phase while its dates read %s", phase => {
    render(<CareOwnerRequestDetails audience={audience} item={request({ temporary_state: STATES[phase] })} />);
    const label = { upcoming: "Upcoming", in_effect: "In effect", ended: "Ended" }[phase];
    expect(screen.getByTestId("care-request-phase-cor_1")).toHaveTextContent(label);
    const sentence = { upcoming: SENTENCES[0], in_effect: SENTENCES[1], ended: ENDED_NOTE }[phase];
    expect(screen.getByTestId("care-request-details-cor_1")).toHaveTextContent(sentence);
  });
});

test("a recorded end review on a request later withdrawn still shows", () => {
  const review = { outcome: "no_change", note: "Synthetic review note", by: { user_id: "mgr-1", name: "Mia Manager" }, at: "2026-11-25T10:00:00+00:00" };
  render(<CareOwnerRequestDetails audience="owner" item={request({ status: "withdrawn", closed: CLOSED.withdrawn,
    temporary_state: { ...STATES.ended, end_review: review } })} />);
  expect(screen.getByTestId("care-request-end-review-cor_1")).toHaveTextContent("The barn reviewed the end: no change is needed.");
  expect(screen.queryByTestId("care-request-phase-cor_1")).toBeNull();
});
