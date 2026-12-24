// G-059 (FF-01-R003): Today tells each task's time on the barn's clock, from Today's own read, and a task from an earlier
// barn day names its date, as "Assigned to you" does (lib/barnTime barnTaskTime), so it never reads as today's.
import React from "react";
import { render, screen } from "@testing-library/react";
const mockFiles = { ready: true, busy: false, files: [], preserve: () => {}, reference: () => {} };
const mockRecovery = { flush: () => Promise.resolve(), complete: () => Promise.resolve() };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "worker", role: "groom", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../../hooks/useCareEditor", () => () => ({ locked: false, busy: false, pending: false, capture: () => () => true, recovery: mockRecovery }));
jest.mock("../../hooks/usePrivateAttachments", () => () => mockFiles);
jest.mock("../CareEditorStatus", () => () => null);
import TodayGroup from "./TodayGroup";

const task = (id, scheduledAt) => ({ id, category: "custom", title: `Task ${id}`, status: "overdue", scheduled_at: scheduledAt,
  linked_horse_ids: [] });
const BARN_DAY = { timezone: "America/Denver", localDate: "2026-11-23" };
const group = (items, read) => render(<TodayGroup groupKey="due_now" items={items} horses={{}} onComplete={jest.fn()}
  onSkip={jest.fn()} onSelectToggle={jest.fn()} selectedSet={new Set()} bulkMode={false} syncStateForTask={() => null}
  {...read} />);

test("a task from an earlier barn day names its date, and today's shows its time alone, both on the barn's clock", () => {
  group([task("old", "2026-11-21T22:00:00Z"), task("now", "2026-11-23T17:00:00Z")], BARN_DAY);
  expect(screen.getByTestId("task-row-old")).toHaveTextContent(/Nov 21/);
  expect(screen.getByTestId("task-row-old")).toHaveTextContent(/3:00\sPM/);
  expect(screen.getByTestId("task-row-now")).toHaveTextContent(/10:00\sAM/);
  expect(screen.getByTestId("task-row-now")).toHaveTextContent(/MT|MST|GMT-7/);
  expect(screen.getByTestId("task-row-now")).not.toHaveTextContent(/Nov/);
});

test("a task late in the barn's evening is that barn day, whatever the viewer's own clock says", () => {
  // 05:30 UTC on 24 Nov is 10:30 PM on 23 Nov in Denver: today at the barn.
  group([task("late", "2026-11-24T05:30:00Z")], BARN_DAY);
  expect(screen.getByTestId("task-row-late")).toHaveTextContent(/10:30\sPM/);
  expect(screen.getByTestId("task-row-late")).not.toHaveTextContent(/Nov/);
});
