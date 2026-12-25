// FF-14-R007 (a): a package purchase lists the lesson each credit was used on, and any credit given back.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import PackageCreditHistory, { creditLine, removalLine, validCreditUses } from "./PackageCreditHistory";
import { barnTime } from "../lib/barnTime";

const ZONE = "America/Denver";
const used = { lesson_id: "l-1", kind: "lesson", lesson_start: "2026-12-02T16:00:00+00:00", used_at: "2026-12-02T17:30:00+00:00", returned: false, returned_at: null, returned_to: null };
const back = { lesson_id: "l-2", kind: "lesson", lesson_start: "2026-12-09T16:00:00+00:00", used_at: "2026-12-09T17:30:00+00:00", returned: true, returned_at: "2026-12-10T09:00:00+00:00", returned_to: "balance" };
const unknown = { lesson_id: "l-3", kind: "lesson", lesson_start: null, used_at: "2026-12-16T17:30:00+00:00", returned: false, returned_at: null, returned_to: null };
const purchase = (credit_uses, extra = {}) => ({ id: "p1", barn_timezone: ZONE, credit_uses, ...extra });

test("each use names its lesson on the barn's clock, and a returned credit says when and why", () => {
  expect(creditLine(used, ZONE)).toBe(`Lesson on ${barnTime(used.lesson_start, ZONE)}: 1 credit used.`);
  expect(creditLine(back, ZONE)).toBe(`Lesson on ${barnTime(back.lesson_start, ZONE)}: credit returned ${barnTime(back.returned_at, ZONE)}, when the lesson was reopened.`);
  // The lesson's own time can't be read (another barn's record, or none): the time it was marked delivered stands in.
  expect(creditLine(unknown, ZONE)).toBe(`Lesson marked delivered ${barnTime(unknown.used_at, ZONE)}: 1 credit used.`);
  expect(creditLine({ ...unknown, used_at: null }, ZONE)).toBe("A lesson: 1 credit used.");
  expect(creditLine({ ...back, returned_at: null }, ZONE)).toBe(`Lesson on ${barnTime(back.lesson_start, ZONE)}: credit returned when the lesson was reopened.`);
});

test("the history opens from its button and lists every use in the order the server sent", async () => {
  render(<PackageCreditHistory purchase={purchase([used, back, unknown])} testId="history" />);
  const button = screen.getByRole("button", { name: "Credit History" });
  expect(button).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByTestId("history")).toHaveTextContent("2 credits used, 1 returned");
  expect(screen.queryByRole("list")).toBeNull();
  await userEvent.click(button);
  expect(button).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("list")).toHaveAttribute("id", button.getAttribute("aria-controls"));
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([used, back, unknown].map((use) => creditLine(use, ZONE)));
  await userEvent.click(button);
  expect(screen.queryByRole("list")).toBeNull();
});

test.each([
  ["forfeited", "forfeited", "1 forfeited"],
  ["refund_due", "set aside for a refund", "1 set aside for a refund"],
])("a lesson reopened after the credits expired says the credit was %s, never returned", async (where, words, count) => {
  const expired = { ...back, returned_to: where };
  expect(creditLine(expired, ZONE)).toBe(`Lesson on ${barnTime(back.lesson_start, ZONE)}: reopened ${barnTime(back.returned_at, ZONE)} after the credits expired, so the credit was ${words}, not returned.`);
  expect(creditLine({ ...expired, returned_at: null }, ZONE)).toBe(`Lesson on ${barnTime(back.lesson_start, ZONE)}: reopened after the credits expired, so the credit was ${words}, not returned.`);
  render(<PackageCreditHistory purchase={purchase([used, expired])} testId="history" />);
  expect(screen.getByTestId("history")).toHaveTextContent(`1 credit used, ${count}`);
  expect(screen.getByTestId("history")).not.toHaveTextContent("returned");
  await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
  expect(screen.getAllByRole("listitem")[1]).toHaveTextContent(`so the credit was ${words}, not returned.`);
});

test("a late cancel's credit is named as a late cancel, never as a lesson marked delivered", async () => {
  const late = { ...used, kind: "late_cancel", used_at: "2026-12-02T15:00:00+00:00" };
  expect(creditLine(late, ZONE)).toBe(`Late cancel of the lesson on ${barnTime(late.lesson_start, ZONE)}: 1 credit used.`);
  expect(creditLine({ ...late, lesson_start: null }, ZONE)).toBe(`Late cancel ${barnTime(late.used_at, ZONE)}: 1 credit used.`);
  expect(creditLine({ ...late, lesson_start: null, used_at: null }, ZONE)).toBe("A late cancel: 1 credit used.");
  const back = { ...late, returned: true, returned_at: "2026-12-03T09:00:00+00:00", returned_to: "balance" };
  expect(creditLine(back, ZONE)).toBe(`Late cancel of the lesson on ${barnTime(late.lesson_start, ZONE)}: credit given back by the trainer ${barnTime(back.returned_at, ZONE)}.`);
  expect(creditLine({ ...back, returned_to: "forfeited" }, ZONE)).toBe(`Late cancel of the lesson on ${barnTime(late.lesson_start, ZONE)}: given back by the trainer ${barnTime(back.returned_at, ZONE)} after the credits expired, so the credit was forfeited, not returned.`);
  render(<PackageCreditHistory purchase={purchase([late, back])} testId="history" />);
  expect(screen.getByTestId("history")).toHaveTextContent("1 credit used, 1 returned");
  await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
  expect(screen.getAllByRole("listitem").map((item) => item.textContent).join(" ")).not.toMatch(/marked delivered|reopened/);
});

test("one credit used, none returned, is counted in the singular", () => {
  render(<PackageCreditHistory purchase={purchase([used])} testId="history" />);
  expect(screen.getByTestId("history")).toHaveTextContent("1 credit used");
  expect(screen.getByTestId("history")).not.toHaveTextContent("returned");
});

test("a lesson reopened and delivered again shows both entries", async () => {
  render(<PackageCreditHistory purchase={purchase([back, { ...back, used_at: "2026-12-11T17:30:00+00:00", returned: false, returned_at: null, returned_to: null }])} testId="history" />);
  await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
});

test.each([
  ["no history in the answer (the switch is off)", undefined],
  ["a purchase with no credit used", []],
])("%s shows nothing", (_, uses) => {
  const { container } = render(<PackageCreditHistory purchase={purchase(uses)} testId="history" />);
  expect(container).toBeEmptyDOMElement();
});

test.each([
  ["not a list", { l: used }],
  ["a use with no lesson", [{ ...used, lesson_id: "" }]],
  ["a start that is not text", [{ ...used, lesson_start: 5 }]],
  ["a returned flag that is not true or false", [{ ...used, returned: "no" }]],
  ["a return time on a credit not returned", [{ ...used, returned_at: "2026-12-10T09:00:00+00:00" }]],
  ["a use that is not a record", [null]],
  ["a use that doesn't say what used it", [{ ...used, kind: undefined }]],
  ["a use of a kind this screen doesn't know", [{ ...used, kind: "no_show" }]],
  ["a returned credit that doesn't say where it went", [{ ...back, returned_to: undefined }]],
  ["a returned credit sent somewhere this screen doesn't know", [{ ...back, returned_to: "elsewhere" }]],
  ["a credit not returned that says where it went", [{ ...used, returned_to: "balance" }]],
])("an answer with %s shows nothing rather than a partial history", (_, uses) => {
  expect(validCreditUses(uses)).toBe(false);
  const { container } = render(<PackageCreditHistory purchase={purchase(uses)} testId="history" />);
  expect(container).toBeEmptyDOMElement();
});

test("without a barn time zone the viewer's clock is used, and still named", () => {
  render(<PackageCreditHistory purchase={purchase([used], { barn_timezone: undefined })} testId="history" />);
  expect(creditLine(used, undefined)).toBe(`Lesson on ${barnTime(used.lesson_start, undefined)}: 1 credit used.`);
  return userEvent.click(screen.getByRole("button", { name: "Credit History" })).then(() =>
    expect(screen.getByRole("listitem")).toHaveTextContent(`Lesson on ${barnTime(used.lesson_start, undefined)}: 1 credit used.`));
});

test("credits used before uses were listed are counted, first in the list, so the history adds up", async () => {
  render(<PackageCreditHistory purchase={purchase([used, back, unknown], { unlisted_credits: 3 })} testId="history" />);
  expect(screen.getByTestId("history")).toHaveTextContent("5 credits used, 1 returned");
  await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual(
    ["3 credits used before uses were listed.", ...[used, back, unknown].map((use) => creditLine(use, ZONE))]);
});

test("one credit used before uses were listed is counted in the singular", async () => {
  render(<PackageCreditHistory purchase={purchase([back], { unlisted_credits: 1 })} testId="history" />);
  expect(screen.getByTestId("history")).toHaveTextContent("1 credit used, 1 returned");
  await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
  expect(screen.getAllByRole("listitem")[0]).toHaveTextContent(/^1 credit used before uses were listed\.$/);
});

test.each([
  ["a history the server could not make add up", null, undefined],
  ["a count of zero", [used], 0],
  ["a negative count", [used], -1],
  ["a count that is not a whole number", [used], 1.5],
  ["a count sent as text", [used], "2"],
])("an answer with %s shows nothing rather than a history that disagrees with the purchase", (_, uses, unlisted) => {
  const { container } = render(<PackageCreditHistory purchase={purchase(uses, { unlisted_credits: unlisted })} testId="history" />);
  expect(container).toBeEmptyDOMElement();
});

describe("FF-14-R007 (b) removed credits", () => {
  const removal = { credits: 2, reason: "Missed lesson on 5 December", at: "2026-12-05T18:00:00+00:00", remaining_before: 9, remaining_after: 7 };

  test("a removal names the count, when, and the reason the buyer reads", () => {
    expect(removalLine(removal, ZONE)).toBe(`2 credits removed by the trainer ${barnTime(removal.at, ZONE)}: Missed lesson on 5 December`);
    expect(removalLine({ ...removal, credits: 1 }, ZONE)).toMatch(/^1 credit removed by the trainer /);
  });

  test("uses and removals show in one list in time order, and the summary counts the removed", async () => {
    render(<PackageCreditHistory purchase={purchase([used, back], { credit_removals: [removal] })} testId="history" />);
    expect(screen.getByTestId("history")).toHaveTextContent("1 credit used, 1 returned, 2 removed");
    await userEvent.click(screen.getByRole("button", { name: "Credit History" }));
    expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual(
      [creditLine(used, ZONE), removalLine(removal, ZONE), creditLine(back, ZONE)]);
  });

  test("a purchase with only a removal still has its history", async () => {
    render(<PackageCreditHistory purchase={purchase([], { credit_removals: [removal] })} testId="history" />);
    expect(screen.getByTestId("history")).toHaveTextContent("0 credits used, 2 removed");
  });

  test.each([
    ["not a list", "removed"],
    ["no reason", [{ ...removal, reason: " " }]],
    ["no count", [{ ...removal, credits: 0 }]],
    ["no time", [{ ...removal, at: null }]],
    ["a balance that isn't a whole number", [{ ...removal, remaining_after: 6.5 }]],
  ])("removals the screen can't read (%s) hide the whole history", (_name, credit_removals) => {
    render(<PackageCreditHistory purchase={purchase([used], { credit_removals })} testId="history" />);
    expect(screen.queryByTestId("history")).toBeNull();
  });
});
