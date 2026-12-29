// FF-14-R010 (a): each use of a package credit or an agreement's allowance, named by its lesson. The source opens
// only when the server says this reader pays for it.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AllowanceUses from "./AllowanceUses";

const ZONE = "America/Chicago";
const lesson = (id, start, extra = {}) => ({ id, start_time: start, trainer_name: "Morgan Reyes", ...extra });
const show = (row) => render(<MemoryRouter><AllowanceUses row={row} zone={ZONE} /></MemoryRouter>);

const agreement = (source, uses) => ({
  id: "contract:a1", kind: "contract_allowance", unit: "private lessons", source,
  uses: uses ?? [
    { kind: "lesson", quarters: 4, returned: false, version: 2, lesson: lesson("l1", "2026-03-02T10:00:00-06:00") },
    { kind: "late_cancel", quarters: 2, returned: true, version: 2, lesson: lesson("l2", "2026-03-03T10:00:00-06:00") },
  ],
});
const purchase = (source, uses = []) => ({ id: "package:p1", kind: "package_credits", source, uses });

test("each use of an allowance names its lesson, what it was, its units and whether it was given back", () => {
  show(agreement({ kind: "agreement", name: "Weekly program", can_open: true }));
  const items = within(screen.getByTestId("allowance-uses-contract:a1")).getAllByRole("listitem");
  expect(items).toHaveLength(2);
  expect(items[0]).toHaveTextContent("Lesson · Trainer: Morgan Reyes · Counts as 1 of the allowance's private lessons · Agreement version 2");
  expect(items[0]).toHaveTextContent("Used");
  expect(items[1]).toHaveTextContent("Late cancel · Trainer: Morgan Reyes · Counts as 0.5 of the allowance's private lessons");
  expect(items[1]).toHaveTextContent("Given back");
  expect(screen.getByRole("link", { name: "Open Agreement" })).toHaveAttribute("href", "/billing/trainer-agreements");
});

test("a reader who doesn't pay reads the source's name and gets no link", () => {
  show(agreement({ kind: "agreement", name: "Weekly program", can_open: false }));
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("From Weekly program.")).toBeInTheDocument();
});

test("the buyer opens the purchase; anyone else reads its name", () => {
  const uses = [{ kind: "lesson", credits: 1, returned: false, lesson: lesson("l1", "2026-03-02T10:00:00-06:00") }];
  const { unmount } = show(purchase({ kind: "purchase", name: "Ten lessons", can_open: true, purchase_id: "p/1" }, uses));
  expect(screen.getByText(/Counts as 1 credit$/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Purchase" })).toHaveAttribute("href", "/billing/trainer-packages/p%2F1");
  unmount();
  show(purchase({ kind: "purchase", name: "Ten lessons", can_open: false }, uses));
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("From Ten lessons.")).toBeInTheDocument();
});

test("a group lesson's trainer is named as the schedule names them", () => {
  show(agreement({ kind: "agreement", name: "Weekly program", can_open: false }, [
    { kind: "lesson", quarters: 2, returned: false, version: 1, lesson: lesson("g1", "2026-03-02T10:00:00-06:00", { group: true }) }]));
  expect(screen.getByRole("listitem")).toHaveTextContent("Lesson · Group lesson · Trainer: Morgan R. · Counts as 0.5");
});

test("a use whose lesson isn't shown, no uses yet, and a list that couldn't be read each say so", () => {
  const { unmount } = show(agreement({ kind: "agreement", name: "Weekly program", can_open: false }, [
    { kind: "lesson", quarters: 4, returned: false, version: 1, lesson: null }]));
  expect(screen.getByText("A lesson that isn't shown here")).toBeInTheDocument();
  unmount();
  const second = show(agreement({ kind: "agreement", name: "Weekly program", can_open: false }, []));
  expect(screen.getByText("Nothing has been used in this period yet.")).toBeInTheDocument();
  second.unmount();
  const third = show(purchase({ kind: "purchase", name: "Ten lessons", can_open: false }));
  expect(screen.getByText("No credits have been used yet.")).toBeInTheDocument();
  third.unmount();
  show({ ...agreement({ kind: "agreement", name: "Weekly program", can_open: false }), uses: null });
  expect(screen.getByRole("status")).toHaveTextContent("The list of uses couldn't be loaded. The count above is unchanged.");
});

test("without a list from the server nothing is shown", () => {
  const { container } = show({ id: "package:p1", kind: "package_credits" });
  expect(container).toBeEmptyDOMElement();
});

test.each([[12, "3 units"], [4, "1 unit"], [2, "0.5 units"]])("%s quarters used for other riders are one line, never listed one by one", (quarters, words) => {
  show({ ...agreement({ kind: "agreement", name: "Weekly program", can_open: false }), other_riders_quarters: quarters });
  const uses = screen.getByTestId("allowance-uses-contract:a1");
  expect(within(uses).getAllByRole("listitem")).toHaveLength(2);
  expect(uses).toHaveTextContent(`${words} used for other riders on this agreement.`);
});

test("an allowance only other riders have used says so, not that nothing was used", () => {
  show({ ...agreement({ kind: "agreement", name: "Weekly program", can_open: false }, []), other_riders_quarters: 4 });
  expect(screen.queryByText("Nothing has been used in this period yet.")).toBeNull();
  expect(screen.queryByRole("listitem")).toBeNull();
  expect(screen.getByText("1 unit used for other riders on this agreement.")).toBeInTheDocument();
});

test.each([[3, "3 credits"], [1, "1 credit"]])("%s credits spent before uses were listed are one line, beside the uses listed", (n, words) => {
  show({ ...purchase({ kind: "purchase", name: "Ten lessons", can_open: false },
    [{ kind: "lesson", credits: 1, returned: false, returned_to: null, lesson: lesson("l1", "2026-03-02T10:00:00-06:00") }]), unlisted_credits: n });
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getByText(`${words} used before uses were listed.`)).toBeInTheDocument();
});

test("a purchase whose only credits were spent before uses were listed doesn't say none were used", () => {
  show({ ...purchase({ kind: "purchase", name: "Ten lessons", can_open: false }), unlisted_credits: 2 });
  expect(screen.getByText("2 credits used before uses were listed.")).toBeInTheDocument();
  expect(screen.queryByText("No credits have been used yet.")).not.toBeInTheDocument();
});

test.each([[0], [-2], ["2"], [null]])("an unlisted total of %s shows no line", (value) => {
  show({ ...purchase({ kind: "purchase", name: "Ten lessons", can_open: false }), unlisted_credits: value });
  expect(screen.queryByText(/before uses were listed/)).not.toBeInTheDocument();
  expect(screen.getByText("No credits have been used yet.")).toBeInTheDocument();
});

test("credits used for other riders on a package are one line", () => {
  show({ ...purchase({ kind: "purchase", name: "Ten lessons", can_open: false }), other_riders_credits: 2 });
  expect(screen.queryByText("No credits have been used yet.")).toBeNull();
  expect(screen.getByText("2 credits used for other riders on this package.")).toBeInTheDocument();
});

test.each([[0], [-4], ["4"], [null], [Infinity]])("a total of %s for other riders shows no line", (value) => {
  show({ ...agreement({ kind: "agreement", name: "Weekly program", can_open: false }, []), other_riders_quarters: value });
  expect(screen.getByTestId("allowance-uses-contract:a1")).not.toHaveTextContent("other riders");
  expect(screen.getByText("Nothing has been used in this period yet.")).toBeInTheDocument();
});

test.each([
  ["forfeited", "Forfeited: the lesson was reopened after the credits expired"],
  ["refund_due", "Set aside for a refund: the lesson was reopened after the credits expired"],
  ["balance", "Given back"],
])("a credit given back to %s says where it went", (where, words) => {
  show(purchase({ kind: "purchase", name: "Ten lessons", can_open: false },
    [{ kind: "lesson", credits: 1, returned: true, returned_to: where, lesson: lesson("l1", "2026-03-02T10:00:00-06:00") }]));
  expect(screen.getByRole("listitem")).toHaveTextContent(words);
  if (where !== "balance") expect(screen.getByRole("listitem")).not.toHaveTextContent("Given back");
});

// FF-14-R010 (b): the server marks a use the reader may ask the trainer about (can_ask) and their question's state.
test("a use the reader may ask about offers Ask Trainer, and one asked about says its state instead", () => {
  show(purchase({ kind: "purchase", name: "Ten lessons", can_open: false }, [
    { kind: "lesson", credits: 1, returned: false, returned_to: null, can_ask: true, lesson: lesson("l1", "2026-03-02T10:00:00-06:00") },
    { kind: "lesson", credits: 1, returned: false, returned_to: null, question: "open", lesson: lesson("l2", "2026-03-03T10:00:00-06:00") },
  ]));
  const items = within(screen.getByTestId("allowance-uses-package:p1")).getAllByRole("listitem");
  expect(within(items[0]).getByRole("button", { name: "Ask Trainer" })).toBeVisible();
  expect(within(items[1]).getByText("Question open")).toBeVisible();
  expect(within(items[1]).queryByRole("button", { name: "Ask Trainer" })).toBeNull();
});
