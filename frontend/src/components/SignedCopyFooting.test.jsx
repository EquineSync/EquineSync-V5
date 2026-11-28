import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn() },
  fmtDate: value => `D(${value})`,
  fmtDateTime: value => `DT(${value})`,
}));
import { api } from "../lib/api";
import SignedCopyFooting, {
  CANNOT_READ, DOES_NOT_APPLY, FOOTING_NOT_RECORDED, NO_LONGER_HOLDS, NOBODY, NOT_AVAILABLE, OPENED_NOBODY, OPENED_TITLE,
  TITLE,
} from "./SignedCopyFooting";

// #1747. Founder SC-3t: "Each lesson and place is recorded with who made it, so it can be checked afterwards."
const KEPT = { id: "r1", signed_copy_status: "kept" };
const person = (name, here = true) => ({ name, here });
const who = (name, at = "2026-11-20", here = true) => ({ by: person(name, here), at, recorded: true });
const NOT_KEPT_ON_RECORD = { by: null, at: null, recorded: false };
const riderTie = (maker = who("Mia Manager", "2026-10-01")) => ({ kind: "rider_record", rider_name: "Teen Rider", ...maker });
const lesson = (made = { how: "booked", ...who("Trina") }, tie = riderTie()) => ({
  kind: "lesson", starts_at: "2026-12-01T16:00:00+00:00", rider_name: "Teen Rider", made, tie,
});
const answers = (trainers, extra = {}) => ({ applies: true, limit: 5, trainers, ...extra });
const trainer = (grounds, more = []) => ({ name: "Trina", here: true, grounds, more });

const show = async (doc = KEPT) => { await act(async () => { render(<SignedCopyFooting doc={doc} />); }); };
const openPanel = async () => { await act(async () => { fireEvent.click(screen.getByRole("button", { name: TITLE })); }); };
const answering = data => api.get.mockResolvedValue({ data });
const refusing = status => api.get.mockRejectedValue({ response: { status } });

beforeEach(() => jest.clearAllMocks());

test("nothing is drawn for a copy that is not kept, and nothing is asked until the panel is opened", async () => {
  await show({ id: "r0", signed_copy_status: "checking" });
  expect(screen.queryByRole("button", { name: TITLE })).toBeNull();
  await show();
  expect(screen.getByRole("button", { name: TITLE })).toHaveAttribute("aria-expanded", "false");
  expect(api.get).not.toHaveBeenCalled();
});

test("each lesson is shown with who made it and who made the tie, so it can be checked afterwards", async () => {
  answering(answers([trainer([lesson()])]));
  await show();
  await openPanel();
  expect(api.get).toHaveBeenCalledWith("/document-signatures/requests/r1/trainer-grounds");
  expect(screen.getByRole("button", { name: TITLE })).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("heading", { name: "Trina" })).toBeInTheDocument();
  expect(screen.getByText("Lesson on DT(2026-12-01T16:00:00+00:00) with Teen Rider")).toBeInTheDocument();
  expect(screen.getByText("Booked by Trina on D(2026-11-20).")).toBeInTheDocument();
  expect(screen.getByText('Tied to the child by the rider record "Teen Rider". Added by Mia Manager on D(2026-10-01).'))
    .toBeInTheDocument();
});

test.each([
  ["approved_request", "Approved by Mia Manager on D(2026-11-20) (a family's request)."],
  ["waiting_list", "Placed from the waiting list on D(2026-11-20). Put on the list by Mia Manager."],
  ["calendar_import", "Imported from a calendar by Mia Manager on D(2026-11-20)."],
])("the words follow how the lesson was made: %s", async (how, words) => {
  answering(answers([trainer([lesson({ how, ...who("Mia Manager") })])]));
  await show();
  await openPanel();
  expect(screen.getByText(words)).toBeInTheDocument();
});

test("a lesson with no maker on record reads not recorded, and the trainer is not named as its maker", async () => {
  answering(answers([trainer([lesson({ how: "booked", ...NOT_KEPT_ON_RECORD }, riderTie(NOT_KEPT_ON_RECORD))])]));
  await show();
  await openPanel();
  expect(screen.getByText("Booked by: not recorded.")).toBeInTheDocument();
  expect(screen.getByText('Tied to the child by the rider record "Teen Rider". Added by: not recorded.')).toBeInTheDocument();
  expect(screen.queryByText(/Booked by Trina/)).toBeNull();
});

test("a lesson that names the child itself says so, and an agreement that names the child says so", async () => {
  answering(answers([trainer([
    lesson({ how: "booked", ...who("Trina") }, { kind: "lesson" }),
    { kind: "agreement", in_force_from: "2026-01-01", in_force_until: null, proposed: who("Trina"),
      accepted: who("Mom", "2026-11-21"), tie: { kind: "agreement" } },
  ])]));
  await show();
  await openPanel();
  expect(screen.getByText("Tied to the child by the lesson itself, which names the child. It was set when the lesson was made."))
    .toBeInTheDocument();
  expect(screen.getByText("Training agreement in force from D(2026-01-01)")).toBeInTheDocument();
  expect(screen.getByText("Proposed by Trina on D(2026-11-20). Accepted by Mom on D(2026-11-21).")).toBeInTheDocument();
  expect(screen.getByText("Tied to the child by the agreement, which names the child.")).toBeInTheDocument();
});

test("each standing place is shown with who made it", async () => {
  answering(answers([trainer([{ kind: "standing_place", weekday: 2, start: "16:00", held_from: "2026-01-05",
    made: { how: "placed", ...who("Trina") }, tie: riderTie() }])]));
  await show();
  await openPanel();
  expect(screen.getByText("Standing place: Wednesdays at 16:00, held from D(2026-01-05)")).toBeInTheDocument();
  expect(screen.getByText("Placed by Trina on D(2026-11-20).")).toBeInTheDocument();
});

test("someone who has left the barn is still named and marked, and an account that is gone has no name", async () => {
  answering(answers([trainer([
    lesson({ how: "booked", ...who("Olive Old", "2026-11-20", false) }),
    lesson({ how: "booked", by: person(null, false), at: "2026-11-19", recorded: true }),
  ])]));
  await show();
  await openPanel();
  expect(screen.getByText("Booked by Olive Old (not a current member of this barn) on D(2026-11-20).")).toBeInTheDocument();
  expect(screen.getByText("Booked by name not available (not a current member of this barn) on D(2026-11-19)."))
    .toBeInTheDocument();
});

test("a place filled from the waiting list with no one on record says so, and keeps the date it was filled", async () => {
  answering(answers([trainer([lesson({ how: "waiting_list", by: null, at: "2026-11-20", recorded: false })])]));
  await show();
  await openPanel();
  expect(screen.getByText("Placed from the waiting list on D(2026-11-20). Put on the list by: not recorded.")).toBeInTheDocument();
});

test("what was done to a lesson since it was made is shown with who did it", async () => {
  const changed = [
    { kind: "substituted", rider: "substituted", trainer: null, ...who("Max Manager", "2026-11-22") },
    { kind: "moved", from: "2026-11-25T10:00", to: "2026-12-02T10:00", ...who("Tom", "2026-11-23") },
    { kind: "reopened", ...NOT_KEPT_ON_RECORD },
  ];
  answering(answers([trainer([{ ...lesson({ how: "booked", ...who("Mia Manager") }), changed }])]));
  await show();
  await openPanel();
  expect(screen.getByText("Booked by Mia Manager on D(2026-11-20).")).toBeInTheDocument();
  expect(screen.getByText("The rider was substituted by Max Manager on D(2026-11-22).")).toBeInTheDocument();
  expect(screen.getByText("Time changed from DT(2026-11-25T10:00) to DT(2026-12-02T10:00) by Tom on D(2026-11-23)."))
    .toBeInTheDocument();
  expect(screen.getByText("Completion last undone by: not recorded.")).toBeInTheDocument();
});

test("what each substitution did to the rider and the trainer is said in words", async () => {
  answering(answers([trainer([
    { ...lesson(), changed: [{ kind: "substituted", rider: null, trainer: "substituted", ...who("Mia Manager", "2026-11-22") }] },
    { ...lesson(), changed: [{ kind: "substituted", rider: "substituted", trainer: "substituted", ...who("Mia Manager", "2026-11-23") }] },
    { ...lesson(), changed: [{ kind: "substituted", rider: "restored", trainer: "substituted", ...who("Mia Manager", "2026-11-24") }] },
  ])]));
  await show();
  await openPanel();
  expect(screen.getByText("The trainer was substituted by Mia Manager on D(2026-11-22).")).toBeInTheDocument();
  expect(screen.getByText("The rider and the trainer were substituted by Mia Manager on D(2026-11-23).")).toBeInTheDocument();
  expect(screen.getByText("The booked rider was put back and the trainer was substituted by Mia Manager on D(2026-11-24)."))
    .toBeInTheDocument();
});

test("a booked rider or trainer put back is said in words, alone or beside a substitution", async () => {
  answering(answers([trainer([
    { ...lesson(), changed: [{ kind: "substituted", rider: "restored", trainer: null, ...who("Mia Manager", "2026-11-21") }] },
    { ...lesson(), changed: [{ kind: "substituted", rider: null, trainer: "restored", ...who("Mia Manager", "2026-11-22") }] },
    { ...lesson(), changed: [{ kind: "substituted", rider: "substituted", trainer: "restored", ...who("Mia Manager", "2026-11-23") }] },
    { ...lesson(), changed: [{ kind: "substituted", rider: "restored", trainer: "restored", ...who("Mia Manager", "2026-11-24") }] },
    { ...lesson(), changed: [{ kind: "substitutions_incomplete", rider: null, trainer: "substituted", ...who("Max Manager", "2026-11-25") }] },
  ])]));
  await show();
  await openPanel();
  expect(screen.getByText("The booked rider was put back by Mia Manager on D(2026-11-21).")).toBeInTheDocument();
  expect(screen.getByText("The booked trainer was put back by Mia Manager on D(2026-11-22).")).toBeInTheDocument();
  expect(screen.getByText("The rider was substituted and the booked trainer was put back by Mia Manager on D(2026-11-23)."))
    .toBeInTheDocument();
  expect(screen.getByText("The booked rider was put back and the booked trainer was put back by Mia Manager on D(2026-11-24)."))
    .toBeInTheDocument();
  expect(screen.getByText("Not every substitution of this lesson is on record. It now has a substitute trainer. "
    + "The last substitution was made by Max Manager on D(2026-11-25).")).toBeInTheDocument();
});

test("earlier edits of a place's opening past the ones shown are counted", async () => {
  const place = (count) => ({ kind: "standing_place", weekday: 0, start: "09:00", held_from: "2026-01-05",
    made: { how: "placed", ...who("Trina") }, changed: [{ kind: "earlier_opening_edits", count }], tie: riderTie() });
  answering(answers([trainer([place(1), place(4)])]));
  await show();
  await openPanel();
  expect(screen.getByText("1 earlier edit of its opening is on record and not shown.")).toBeInTheDocument();
  expect(screen.getByText("4 earlier edits of its opening are on record and not shown.")).toBeInTheDocument();
});

test("when a substitution is missing from the record, the panel says so and says what the lesson now has", async () => {
  answering(answers([trainer([
    { ...lesson(), changed: [{ kind: "substitutions_incomplete", rider: "substituted", trainer: "substituted", ...who("Max Manager", "2026-11-25") }] },
    { ...lesson(), changed: [{ kind: "substitutions_incomplete", rider: null, trainer: null, ...who("Max Manager", "2026-11-26") }] },
  ])]));
  await show();
  await openPanel();
  expect(screen.getByText("Not every substitution of this lesson is on record. It now has a substitute rider and trainer. "
    + "The last substitution was made by Max Manager on D(2026-11-25).")).toBeInTheDocument();
  expect(screen.getByText("Not every substitution of this lesson is on record. It now has the rider and the trainer it was "
    + "booked with. The last substitution was made by Max Manager on D(2026-11-26).")).toBeInTheDocument();
});

test("earlier changes of time past the ones shown are counted, and each edit of an opening is shown", async () => {
  answering(answers([trainer([
    { ...lesson(), changed: [{ kind: "earlier_moves", count: 3 }] },
    { ...lesson(), changed: [{ kind: "earlier_moves", count: 1 }] },
    { kind: "standing_place", weekday: 0, start: "09:00", held_from: "2026-01-05", made: { how: "placed", ...who("Trina") },
      changed: [{ kind: "opening_edited", ...who("Max Manager", "2026-11-25") }], tie: riderTie() },
  ])]));
  await show();
  await openPanel();
  expect(screen.getByText("3 earlier changes of time are on record and not shown.")).toBeInTheDocument();
  expect(screen.getByText("1 earlier change of time is on record and not shown.")).toBeInTheDocument();
  expect(screen.getByText("Its opening was edited by Max Manager on D(2026-11-25).")).toBeInTheDocument();
});

test("a change the server does not name, or a substitution of neither rider nor trainer, says nothing", async () => {
  answering(answers([trainer([{ ...lesson(), changed: [
    { kind: "something-new", ...who("Max Manager") },
    { kind: "substituted", rider: null, trainer: null, ...who("Max Manager") },
  ] }])]));
  await show();
  await openPanel();
  expect(screen.queryByText(/Max Manager/)).toBeNull();
  expect(screen.queryByText(/substitute/)).toBeNull();
});

test("when no trainer can open it, the panel says so in words", async () => {
  answering(answers([]));
  await show();
  await openPanel();
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
  expect(NOBODY).toBe("No trainer has a lesson, standing place or training agreement on record that lets them open this signed copy now.");
});

test.each(["not_kept", "adult", "lease"])("where the child's grounds do not decide it, it says why: %s", async (why) => {
  answering({ applies: false, why });
  await show();
  await openPanel();
  expect(screen.getByText(DOES_NOT_APPLY[why])).toBeInTheDocument();
  expect(screen.queryByText(NOBODY)).toBeNull();
});

test("when there are more of a kind than are shown, it says so", async () => {
  answering(answers([trainer([lesson()], ["lesson"])]));
  await show();
  await openPanel();
  expect(screen.getByText("More lessons are on record than the 5 shown.")).toBeInTheDocument();
});

test("a refusal and a failed read each say their own line, and neither lists anyone", async () => {
  refusing(404);
  await show();
  await openPanel();
  expect(screen.getByRole("alert")).toHaveTextContent(NOT_AVAILABLE);
  expect(screen.queryByText(NOBODY)).toBeNull();
  refusing(500);
  await openPanel();                                   // closes
  await openPanel();                                   // opens and reads again
  expect(screen.getByRole("alert")).toHaveTextContent(CANNOT_READ);
});

test("an ended sign-in clears the panel and says the one line every screen says", async () => {
  refusing(401);
  await show();
  await openPanel();
  expect(screen.getByTestId("signed-copy-footing-r1-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByRole("button", { name: TITLE })).toBeNull();
});

test("a fresh read of the list closes the panel, so what it showed for the old row is gone", async () => {
  answering(answers([trainer([lesson()])]));
  const view = render(<SignedCopyFooting doc={KEPT} />);
  await openPanel();
  expect(screen.getByRole("heading", { name: "Trina" })).toBeInTheDocument();
  await act(async () => { view.rerender(<SignedCopyFooting doc={{ ...KEPT }} />); });
  expect(screen.queryByRole("heading", { name: "Trina" })).toBeNull();
  expect(screen.getByRole("button", { name: TITLE })).toHaveAttribute("aria-expanded", "false");
});

test("while it reads again, the last answer is not shown beside it", async () => {
  answering(answers([trainer([lesson()])]));
  await show();
  await openPanel();
  await openPanel();                                   // closes
  let finish;
  api.get.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  await openPanel();                                   // opens; the read has not answered yet
  expect(screen.getByRole("status")).toHaveTextContent("Reading…");
  expect(screen.queryByRole("heading", { name: "Trina" })).toBeNull();
  await act(async () => { finish({ data: answers([]) }); });
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
});

test("a read that answers after a newer one began is not shown", async () => {
  let first;
  api.get.mockReturnValueOnce(new Promise((resolve) => { first = resolve; }));
  await show();
  await openPanel();                                   // the first read: not answered yet
  await openPanel();                                   // closes
  api.get.mockResolvedValueOnce({ data: answers([]) });
  await openPanel();                                   // the second read answers
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
  await act(async () => { first({ data: answers([trainer([lesson()])]) }); });
  expect(screen.queryByRole("heading", { name: "Trina" })).toBeNull();
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
  expect(screen.queryByRole("status")).toBeNull();      // and "Reading…" is not left behind
});

test("a read still running when the row is read afresh is not shown for the new row", async () => {
  let late;
  api.get.mockReturnValueOnce(new Promise((resolve) => { late = resolve; }));
  const view = render(<SignedCopyFooting doc={KEPT} />);
  await openPanel();                                   // reads; not answered yet
  await act(async () => { view.rerender(<SignedCopyFooting doc={{ ...KEPT }} />); });
  api.get.mockResolvedValueOnce({ data: answers([]) });
  await openPanel();                                   // the new row's read
  await act(async () => { late({ data: answers([trainer([lesson()])]) }); });
  expect(screen.queryByRole("heading", { name: "Trina" })).toBeNull();
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
});

test("a read that ends the sign-in after the row was read afresh does not end the new row's panel", async () => {
  let late;
  api.get.mockReturnValueOnce(new Promise((resolve, reject) => { late = reject; }));
  const view = render(<SignedCopyFooting doc={KEPT} />);
  await openPanel();                                   // reads; not answered yet
  await act(async () => { view.rerender(<SignedCopyFooting doc={{ ...KEPT }} />); });
  await act(async () => { late({ response: { status: 401 } }); });
  expect(screen.queryByTestId("signed-copy-footing-r1-read-signed-out")).toBeNull();
  expect(screen.getByRole("button", { name: TITLE })).toBeInTheDocument();
});

test("an older read that fails after a newer one answered changes nothing", async () => {
  let fail;
  api.get.mockReturnValueOnce(new Promise((resolve, reject) => { fail = reject; }));
  await show();
  await openPanel();
  await openPanel();                                   // closes
  api.get.mockResolvedValueOnce({ data: answers([]) });
  await openPanel();
  await act(async () => { fail({ response: { status: 500 } }); });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
});

test("closing and opening the panel reads again, so what it shows is what is true now", async () => {
  answering(answers([trainer([lesson()])]));
  await show();
  await openPanel();
  expect(screen.getByRole("heading", { name: "Trina" })).toBeInTheDocument();
  answering(answers([]));
  await openPanel();                                   // closes
  expect(screen.queryByRole("heading", { name: "Trina" })).toBeNull();
  await openPanel();                                   // opens and reads again
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByText(NOBODY)).toBeInTheDocument();
});

// ---------- #1747 PR 2: who has opened the signed copy, and on what footing ----------

const anOpen = (fields = {}) => ({
  by: person("Trina"), at: "2026-11-25T10:00:00+00:00", recorded: true, part: "document",
  footing: { ground: "lesson", found: true, starts_at: "2026-12-01T16:00:00+00:00",
    tie: { kind: "rider_record", rider_name: "Teen Rider" } },
  holds: true, ...fields,
});
const openedBy = () => screen.getByRole("region", { name: OPENED_TITLE });

test("every open by a trainer is listed as the server gives it, newest first: who, when, which part, the footing", async () => {
  answering(answers([trainer([lesson()])], { opened: [
    anOpen({ part: "certificate", at: "2026-11-26T09:00:00+00:00" }),
    anOpen(),
  ] }));
  await show();
  await openPanel();
  const items = Array.from(openedBy().querySelectorAll("li")).map((li) => li.textContent);
  expect(items).toEqual([
    "Trina opened the signing certificate on DT(2026-11-26T09:00:00+00:00). "
      + "On a lesson on DT(2026-12-01T16:00:00+00:00). Tied to the child by the rider record \"Teen Rider\".",
    "Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). "
      + "On a lesson on DT(2026-12-01T16:00:00+00:00). Tied to the child by the rider record \"Teen Rider\".",
  ]);
  expect(screen.queryByText(NO_LONGER_HOLDS)).toBeNull();
});

test("a footing that no longer holds says so in words", async () => {
  answering(answers([], { opened: [anOpen({ holds: false })] }));
  await show();
  await openPanel();
  expect(openedBy()).toHaveTextContent(NO_LONGER_HOLDS);
  expect(screen.getByText(NOBODY)).toBeInTheDocument();          // no trainer can open it now
});

test("an open from before footings were recorded reads footing not recorded, and says nothing of holding", async () => {
  answering(answers([], { opened: [anOpen({ footing: null, holds: null })] }));
  await show();
  await openPanel();
  expect(openedBy()).toHaveTextContent(`Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). ${FOOTING_NOT_RECORDED}`);
  expect(screen.queryByText(NO_LONGER_HOLDS)).toBeNull();
});

test("when no trainer has opened it, the part says so", async () => {
  answering(answers([trainer([lesson()])], { opened: [] }));
  await show();
  await openPanel();
  expect(openedBy()).toHaveTextContent(OPENED_NOBODY);
  expect(OPENED_NOBODY).toBe("No trainer has opened this signed copy.");
});

test("a standing place, an agreement, and a record no longer on file are each said in words", async () => {
  answering(answers([], { opened: [
    anOpen({ footing: { ground: "standing_place", found: true, weekday: 1, start: "16:00",
      tie: { kind: "rider_record", rider_name: "Teen Rider" } } }),
    anOpen({ footing: { ground: "agreement", found: true, in_force_from: "2026-02-01", tie: { kind: "agreement" } } }),
    anOpen({ footing: { ground: "lesson", found: false, starts_at: null, tie: { kind: "lesson" } }, holds: false }),
    anOpen({ footing: { ground: "standing_place", found: false, weekday: null, start: null,
      tie: { kind: "rider_record", rider_name: null } }, holds: false }),
  ] }));
  await show();
  await openPanel();
  const items = Array.from(openedBy().querySelectorAll("li")).map((li) => li.textContent);
  expect(items[0]).toContain("On a standing place: Tuesdays at 16:00. Tied to the child by the rider record \"Teen Rider\".");
  expect(items[1]).toContain("On a training agreement in force from D(2026-02-01). Tied to the child by the agreement, which names the child.");
  expect(items[2]).toContain("On a lesson that is no longer on record. Tied to the child by the lesson itself, which names the child.");
  expect(items[2]).toContain(NO_LONGER_HOLDS);
  expect(items[3]).toContain("On a standing place that is no longer on record. Tied to the child by a rider record.");
});

test("an opener who is no longer a member, or whose account is gone, is still listed and marked", async () => {
  answering(answers([], { opened: [anOpen({ by: person("Trina", false), holds: false }), anOpen({ by: person(null, false) })] }));
  await show();
  await openPanel();
  const items = Array.from(openedBy().querySelectorAll("li")).map((li) => li.textContent);
  expect(items[0]).toMatch(/^Trina \(not a current member of this barn\) opened the signed agreement/);
  expect(items[1]).toMatch(/^A trainer whose name is not available \(not a current member of this barn\) opened the signed agreement/);
});

test("an open on the horse or on the rider's client link is said in words, with no tie to a child", async () => {
  answering(answers([], { opened: [
    anOpen({ footing: { ground: "horse", found: true, horse_name: "Star", by: "roster" } }),
    anOpen({ footing: { ground: "horse", found: true, horse_name: "Star", by: "assignment" } }),
    anOpen({ footing: { ground: "client_link", found: true } }),
    anOpen({ footing: { ground: "client_link", found: false }, holds: false }),
  ] }));
  await show();
  await openPanel();
  const items = Array.from(openedBy().querySelectorAll("li")).map((li) => li.textContent);
  expect(items[0]).toBe("Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). "
    + "On the horse \"Star\", on the trainer's roster.");
  expect(items[1]).toContain("On the horse \"Star\", as its assigned trainer.");
  expect(items[2]).toBe("Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). "
    + "On a client link with the rider.");
  expect(items[3]).toContain("On a client link that is no longer on record.");
  expect(items.join(" ")).not.toMatch(/Tied to the child/);
});

test("on an adult's agreement the list of who can open it does not apply, and who opened it is still shown", async () => {
  answering({ applies: false, why: "adult", opened: [anOpen({ footing: { ground: "client_link", found: true } })] });
  await show();
  await openPanel();
  expect(screen.getByText(DOES_NOT_APPLY.adult)).toBeInTheDocument();
  expect(openedBy()).toHaveTextContent("Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). On a client link with the rider.");
});

test("with no opens in the answer there is no Opened by part", async () => {
  answering(answers([trainer([lesson()])]));
  await show();
  await openPanel();
  expect(screen.queryByRole("region", { name: OPENED_TITLE })).toBeNull();
});

test("a horse footing with no known way it held, and a tie of no known kind, say only what is known", async () => {
  answering(answers([], { opened: [
    anOpen({ footing: { ground: "horse", found: true, horse_name: "Star", by: null } }),
    anOpen({ footing: { ground: "lesson", found: true, starts_at: "2026-12-01T16:00:00+00:00", tie: {} } }),
  ] }));
  await show();
  await openPanel();
  const items = Array.from(openedBy().querySelectorAll("li")).map((li) => li.textContent);
  expect(items[0]).toBe("Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). On the horse \"Star\".");
  expect(items[1]).toBe("Trina opened the signed agreement on DT(2026-11-25T10:00:00+00:00). "
    + "On a lesson on DT(2026-12-01T16:00:00+00:00).");
});

test("an open of an earlier signed copy of this agreement is marked, with that copy's date where there is one", async () => {
  answering(answers([], { opened: [
    anOpen({ earlier_copy: null }),
    anOpen({ earlier_copy: { kept_at: "2026-11-20T09:00:00+00:00" } }),
    anOpen({ earlier_copy: { kept_at: null } }),
  ] }));
  await show();
  await openPanel();
  const items = Array.from(openedBy().querySelectorAll("li")).map((li) => li.textContent);
  expect(items[0]).not.toMatch(/earlier signed copy/);
  expect(items[1]).toContain("An earlier signed copy of this agreement, kept on D(2026-11-20T09:00:00+00:00).");
  expect(items[2]).toContain("An earlier signed copy of this agreement.");
});
