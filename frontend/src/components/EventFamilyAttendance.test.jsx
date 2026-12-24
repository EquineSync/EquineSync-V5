import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import EventFamilyAttendance, { familyTermsFields, validFamilyTerms } from "./EventFamilyAttendance";
import { eventRiders } from "../lib/eventRiderLabels";

const TERMS = { reference: "Grooming at shows: $40/day", version: 2 };
const BOTH = { may_read_fee_terms: true, may_sign: true };
const NOBODY = { may_read_fee_terms: false, may_sign: false, needs_own_billing: false };
const received = { event_id: "ev", version: 7, attendance_rule: "whole_event", fee_terms: TERMS, fee_terms_withheld: false,
  sections: [{ key: "am", title: "Arrival" }, { key: "pm", title: "Departure" }], my_riders: { r1: BOTH }, my_agreements: {}, my_duties: [] };
const write = jest.fn();
beforeEach(() => write.mockReset());

function open(change = {}, event = {}) {
  const answer = { ...received, ...change };
  expect(validFamilyTerms(answer)).toBe(true);
  const roster = eventRiders([{ rider_id: "r1", rider_name: "Casey", state: "entered" }]);
  return render(<EventFamilyAttendance data={{ ...answer, ...familyTermsFields(answer) }} event={{ status: "open", ...event }} roster={roster} write={write} />);
}
const agree = () => screen.queryByRole("button", { name: "Agree for Casey" });

test("FF-17-R009 a guardian reads the terms, confirms them, and agrees to that version once", () => {
  open();
  expect(screen.getByText("Work-fee terms · Grooming at shows: $40/day · Version 2")).toBeInTheDocument();
  expect(agree()).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: "I have read the work-fee terms, version 2, and agree to them for Casey." }));
  fireEvent.click(agree());
  expect(write.mock.calls).toEqual([["post", "/duties/attendance",
    { version: 7, rider_id: "r1", scope: "whole_event", fee_terms_version: 2 }, "Attendance agreed for Casey."]]);
});

test("FF-17-R009 a minor is told the terms exist, sees no text and gets no way to accept them", () => {
  open({ fee_terms: null, fee_terms_withheld: true, my_riders: { r1: NOBODY } });
  expect(screen.getByText("This event has work-fee terms. Only the person who agrees to them for the rider can read them.")).toBeInTheDocument();
  expect(screen.getByText("A guardian agrees for a rider until the rider is an adult and has taken over their own billing.")).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("FF-17-R009 an adult rider who hasn't taken over their own billing is told how, and gets no way to agree", () => {
  open({ fee_terms: null, fee_terms_withheld: true, my_riders: { r1: { ...NOBODY, needs_own_billing: true } } });
  expect(screen.getByText("A guardian agrees for a rider until the rider is an adult and has taken over their own billing. Ask your barn to send you a billing responsibility. You accept it on My Bills.")).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test("FF-17-R009 terms sent beside riders the reader may not read them for are never shown", () => {
  open({ my_riders: { r1: NOBODY } });
  expect(screen.queryByText(/\$40/)).toBeNull();
  expect(agree()).toBeNull();
});

test("FF-17-R009 an answer that doesn't say who may sign offers nothing and shows no terms", () => {
  const answer = { ...received, my_riders: undefined, fee_terms_withheld: undefined, my_agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 2 } } };
  open(answer);
  expect(screen.getByText(/Casey · whole event/).textContent).toBe("Casey · whole event");
  expect(screen.queryByText(/\$40/)).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

test("FF-17-R009 selected sections are agreed by name, and at least one is needed", () => {
  open({ attendance_rule: "sections", fee_terms: null });
  fireEvent.change(screen.getByLabelText("What Casey will attend"), { target: { value: "sections" } });
  expect(agree()).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: "Departure" }));
  fireEvent.click(agree());
  expect(write.mock.calls[0][2]).toEqual({ version: 7, rider_id: "r1", scope: "sections", sections: ["pm"] });
});

test.each([
  ["older terms", { scope: "whole_event", sections: [], fee_terms_version: 1 }],
  ["part of an event that now asks for all of it", { scope: "sections", sections: ["am"], fee_terms_version: 2 }],
])("FF-17-R009 an agreement to %s asks for a fresh one", (_, agreement) => {
  open({ my_agreements: { r1: agreement } });
  expect(screen.getByText("The event’s terms or attendance rule changed. Review them and agree again for Casey.")).toBeInTheDocument();
  expect(agree()).not.toBeNull();
});

test("FF-17-R009 a current agreement can be withdrawn, not agreed twice", () => {
  open({ my_agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 2 } } });
  expect(screen.getByText(/Agreed terms version 2/)).toBeInTheDocument();
  expect(agree()).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Withdraw agreement for Casey" }));
  expect(write.mock.calls).toEqual([["post", "/duties/attendance", { version: 7, rider_id: "r1", scope: "withdrawn" }, "Attendance withdrawn for Casey."]]);
});

test("FF-17-R009 a rider with assigned duties is sent to the trainer before a withdrawal", () => {
  open({ my_agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 2 } },
    my_duties: [{ id: "d1", rider_id: "r1", section: "Arrival", label: "Check in", status: "open" }] });
  expect(screen.getByText("Casey has assigned duties. Ask the trainer to unassign them before you withdraw this agreement.")).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test("FF-17-R009 a rider without a place is told what is missing", () => {
  open({ my_riders: { r1: { may_read_fee_terms: true, may_sign: false } } });
  expect(screen.getByText("Casey needs an entered or waitlisted place before you can agree.")).toBeInTheDocument();
  expect(agree()).toBeNull();
});

test("FF-17-R009 a minor sees their guardian's agreement, not the terms version, and cannot withdraw it", () => {
  open({ fee_terms: null, fee_terms_withheld: true, my_riders: { r1: NOBODY }, my_agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 2 } } });
  expect(screen.getByText(/Casey · whole event/).textContent).toBe("Casey · whole event");
  expect(screen.queryByRole("button")).toBeNull();
});

test("FF-17-R009 terms that change under an open form are not agreed to by an earlier tick", () => {
  const { rerender } = open();
  fireEvent.click(screen.getByRole("checkbox"));
  expect(agree()).toBeEnabled();
  const changed = { ...received, version: 8, fee_terms: { reference: "Grooming at shows: $60/day", version: 3 } };
  rerender(<EventFamilyAttendance data={{ ...changed, ...familyTermsFields(changed) }} event={{ status: "open" }}
    roster={eventRiders([{ rider_id: "r1", rider_name: "Casey", state: "entered" }])} write={write} />);
  expect(screen.getByRole("checkbox", { name: /version 3, and agree/ })).not.toBeChecked();
  expect(agree()).toBeDisabled();
});

test("FF-17-R009 an event that asks for no attendance lists no one as still to agree, and never asks for a fresh agreement", () => {
  const { unmount } = open({ attendance_rule: "none" });
  expect(screen.queryByText(/Not agreed yet/)).toBeNull();
  unmount();
  open({ attendance_rule: "none", my_agreements: { r1: { scope: "whole_event", sections: [], fee_terms_version: 1 } } });
  expect(screen.getByText(/Agreed terms version 1/)).toBeInTheDocument();
  expect(screen.queryByText(/agree again/)).toBeNull();
  expect(agree()).toBeNull();
});

test.each([["a cancelled event", {}, { status: "cancelled" }], ["an event that asks for no attendance", { attendance_rule: "none" }, {}]])(
  "FF-17-R009 %s offers no agreement", (_, change, event) => {
    open(change, event);
    expect(screen.queryByRole("button")).toBeNull();
  });

test.each([
  ["terms without a version", { fee_terms: { reference: "x" } }],
  ["a rider's access as text", { my_riders: { r1: { may_read_fee_terms: "true", may_sign: true } } }],
  ["a missing sign answer", { my_riders: { r1: { may_read_fee_terms: true } } }],
  ["a billing mark as text", { my_riders: { r1: { ...BOTH, needs_own_billing: "no" } } }],
  ["a withheld mark that isn't true or false", { fee_terms_withheld: "no" }],
  // The server lets only a reader of the terms agree to them, so the screen never decides for one who can't read them.
  ["a rider who may sign terms they may not read", { my_riders: { r1: { may_read_fee_terms: false, may_sign: true } } }],
])("FF-17-R009 an answer with %s is refused", (_, change) => {
  expect(validFamilyTerms({ ...received, ...change })).toBe(false);
});

const CURRENT = { scope: "whole_event", sections: [], fee_terms_version: 2 };

test("FF-17-R009 a family that reads the terms for one rider doesn't judge another rider's agreement it may not read", () => {
  const answer = { ...received, my_riders: { r1: BOTH, r2: NOBODY },
    my_agreements: { r1: CURRENT, r2: { scope: "whole_event", sections: [] } } };
  expect(validFamilyTerms(answer)).toBe(true);
  const roster = eventRiders([{ rider_id: "r1", rider_name: "Casey", state: "entered" }, { rider_id: "r2", rider_name: "Taylor", state: "entered" }]);
  render(<EventFamilyAttendance data={{ ...answer, ...familyTermsFields(answer) }} event={{ status: "open" }} roster={roster} write={write} />);
  expect(screen.getByText(/Taylor · whole event/).textContent).toBe("Taylor · whole event");
  expect(screen.queryByText(/A guardian agrees for a rider/)).toBeNull();
  expect(screen.queryByText(/agree again for Taylor/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Taylor/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Withdraw agreement for Casey" })).toBeInTheDocument();
});

test("FF-17-R009 an adult rider who hasn't taken over sees their guardian's agreement and is told how to take it over", () => {
  open({ fee_terms: null, fee_terms_withheld: true, my_riders: { r1: { ...NOBODY, needs_own_billing: true } },
    my_agreements: { r1: { scope: "whole_event", sections: [] } } });
  expect(screen.getByText(/Casey · whole event/).textContent).toBe("Casey · whole event");
  expect(screen.getByText("A guardian agrees for a rider until the rider is an adult and has taken over their own billing. Ask your barn to send you a billing responsibility. You accept it on My Bills.")).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test.each([
  ["recorded_duty", "Casey has a recorded duty at this event, so this agreement can’t be withdrawn."],
  ["assigned_duty", "Casey has assigned duties. Ask the trainer to unassign them before you withdraw this agreement."],
])("FF-17-R009 a duty the server says keeps the agreement (%s) gives no withdrawal, even one the family can't see", (why, words) => {
  open({ my_agreements: { r1: CURRENT }, my_duties: [], withdrawal_blocked: { r1: why } });
  expect(screen.getByText(words)).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test("FF-17-R009 with nothing keeping it, the agreement can be withdrawn", () => {
  open({ my_agreements: { r1: CURRENT }, withdrawal_blocked: {} });
  expect(screen.getByRole("button", { name: "Withdraw agreement for Casey" })).toBeInTheDocument();
});

test.each([["a list", ["r1"]], ["a reason that isn't words", { r1: true }]])("FF-17-R009 an answer whose withdrawal reasons are %s is refused", (_, blocked) => {
  expect(validFamilyTerms({ ...received, withdrawal_blocked: blocked })).toBe(false);
});
