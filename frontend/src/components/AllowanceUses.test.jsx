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
  expect(items[0]).toHaveTextContent("Lesson · Trainer: Morgan Reyes · Counts as 1 · Agreement version 2");
  expect(items[0]).toHaveTextContent("Used");
  expect(items[1]).toHaveTextContent("Late cancel · Trainer: Morgan Reyes · Counts as 0.5");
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
