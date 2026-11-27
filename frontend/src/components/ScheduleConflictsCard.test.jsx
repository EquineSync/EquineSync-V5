// FF-01-R006 (R006-1b), the lead (23 Nov 2026): tasks scheduled over a conflict. A failed read never reads as "no
// conflicts"; a refused one shows nothing; each read says when it was made on the barn's clock (Kiritimati, GMT+14).
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: () => "Nov 23", fmtTime: () => "10:00" }));
import { api } from "../lib/api";
import ScheduleConflictsCard from "./ScheduleConflictsCard";

const BARN_ZONE = "Pacific/Kiritimati";
// The viewer's own zone, as lib/barnTime names it (shortGeneric, else short): what the fallback must show.
const viewerZone = () => { for (const name of ["shortGeneric", "short"]) { try { return new Intl.DateTimeFormat([], { timeZoneName: name }).formatToParts(new Date()).find((part) => part.type === "timeZoneName").value; } catch { /* the next name */ } } return ""; };
const task = { id: "t1", title: "Farrier for Comet", scheduled_at: "2026-11-23T17:00:00Z",
  schedule_conflict_details: { overlaps: [{ id: "o1" }] }, schedule_conflict_override_reason: "Only slot today",
  schedule_conflict_override_by_name: "Ada", schedule_conflict_state: "review_required" };
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => { jest.resetAllMocks(); });

test("a conflict shows with its reason, and when it was checked in barn time", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [task] } });
  render(<ScheduleConflictsCard timezone={BARN_ZONE} />);
  expect(await screen.findByTestId("schedule-conflict-t1")).toHaveTextContent("Reason: Only slot today · Ada");
  expect(api.get).toHaveBeenCalledWith("/tasks/conflicts");
  expect(screen.getByTestId("schedule-conflicts-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
});

test("none scheduled over a conflict shows nothing, and so does a refused read", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [] } });
  const first = render(<ScheduleConflictsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await settle();
  expect(first.container).toBeEmptyDOMElement();
  first.unmount();
  api.get.mockRejectedValueOnce({ response: { status: 403 } });
  const { container } = render(<ScheduleConflictsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("a failed read says so with Try again and when it was tried, never 'no conflicts'", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockResolvedValueOnce({ data: { items: [task] } });
  render(<ScheduleConflictsCard timezone={BARN_ZONE} />);
  expect(await screen.findByTestId("schedule-conflicts-read-failed"))
    .toHaveTextContent("Schedule conflicts could not be loaded. Check your connection before assuming there are none.");
  expect(screen.getByTestId("schedule-conflicts-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("schedule-conflict-t1")).toBeInTheDocument();
});

test("an answer in the wrong shape is a failed read, never a crash", async () => {
  api.get.mockResolvedValueOnce({ data: { items: "x" } });
  render(<ScheduleConflictsCard />);
  expect(await screen.findByTestId("schedule-conflicts-read-failed")).toBeInTheDocument();
});

test("without the barn's zone, the time is the viewer's own clock, with its zone named", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [task] } });
  render(<ScheduleConflictsCard />);
  await screen.findByTestId("schedule-conflict-t1");
  expect(screen.getByTestId("schedule-conflicts-checked")).toHaveTextContent(/Checked \d{1,2}[:.]\d{2}(\s?[AaPp]\.?\s?[Mm]\.?)?\s\S+/);
  expect(screen.getByTestId("schedule-conflicts-checked")).toHaveTextContent(viewerZone());
});

// CodeRabbit (#1699).
test("a row in the wrong shape is a failed read, never a crash", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [null] } });
  render(<ScheduleConflictsCard />);
  expect(await screen.findByTestId("schedule-conflicts-read-failed")).toBeInTheDocument();
});

// CodeRabbit (#1699), second pass: every field the card shows is in its own shape, else the read failed.
test.each([[{ title: {} }], [{ schedule_conflict_details: { overlaps: "x" } }], [{ schedule_conflict_override_reason: [] }],
  [{ schedule_conflict_state: {} }]])("a row whose shown field is in the wrong shape (%p) is a failed read", async (bad) => {
  api.get.mockResolvedValueOnce({ data: { items: [{ ...task, ...bad }] } });
  render(<ScheduleConflictsCard />);
  expect(await screen.findByTestId("schedule-conflicts-read-failed")).toBeInTheDocument();
});

// The lead (24 Nov 2026, 00:02Z): a 401 means the sign-in has ended. The rows are cleared, with no stale note, and one
// line says to sign in again.
test("a 401 says to sign in again, never 'could not be loaded' and never 'no conflicts'", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 401 } });
  render(<ScheduleConflictsCard timezone={BARN_ZONE} />);
  expect(await screen.findByTestId("schedule-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("schedule-conflicts-read-failed")).not.toBeInTheDocument();
  expect(screen.queryByTestId("schedule-conflicts-checked")).not.toBeInTheDocument();
});
