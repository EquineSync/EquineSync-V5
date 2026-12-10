// Synthetic GET-only history tests. Editor commands and source policy are owned
// by the existing hook; its capture predicate represents current authority here.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockRead = jest.fn();
const mockExecute = jest.fn();
const mockCheck = jest.fn();
let mockOptions;
let mockEpoch;
let mockSubject;
let mockControls;
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  mockOptions = options;
  mockSubject = options.subjectId;
  return {
    read: mockRead, execute: mockExecute, check: mockCheck,
    recovery: { status: "inactive" }, ...mockControls,
    capture: () => {
      const epoch = mockEpoch;
      const subject = options.subjectId;
      return () => epoch === mockEpoch && subject === mockSubject && !mockControls.locked;
    },
  };
} }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ fmtDate: value => value }));
import { toast } from "sonner";
import CarePlanChangesPanel from "./CarePlanChangesPanel";

const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const history = (...ids) => ({ data: { changes: ids.map(id => ({
  id, sections: { feeding: { grain_feed_type: `new-${id}` } },
  previous: { feeding: { grain_feed_type: `old-${id}` } },
  fields: { feeding: ["grain_feed_type"] }, reason: `reason-${id}`,
  effective_date: "2026-10-21",
})) } });
const settle = async (request, value, fail = false) => {
  await act(async () => { if (fail) request.reject(value); else request.resolve(value); });
};
const refresh = () => fireEvent.click(screen.getByTestId("care-plan-history-retry"));

beforeEach(() => {
  jest.clearAllMocks();
  mockRead.mockReset();
  mockEpoch = 0;
  mockSubject = null;
  mockControls = { locked: false, pending: false, busy: false, disabled: false };
});
afterEach(() => {
  // Reads and their retries must never invoke save, receipt checks or notices.
  expect(mockExecute).not.toHaveBeenCalled();
  expect(mockCheck).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.error).not.toHaveBeenCalled();
});

test("pending initial GET is loading, not successful empty history", async () => {
  const request = deferred(); mockRead.mockReturnValue(request.promise);
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  expect(screen.getByRole("status")).toHaveTextContent("Loading care-plan history");
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-history-retry")).toBeDisabled();
  expect(mockRead).toHaveBeenCalledTimes(1);
  expect(mockRead).toHaveBeenCalledWith("/horse-ledger/synthetic-h1/care-plan-changes");
  await settle(request, history());
  expect(screen.getByTestId("care-plan-changes-empty")).toHaveTextContent("No care-plan changes recorded.");
});

test.each([{ ids: [] }, { ids: ["retry-row"] }])("initial failure and explicit retry distinguish successful history $ids", async ({ ids }) => {
  mockRead.mockRejectedValueOnce(new Error("synthetic unavailable")).mockResolvedValueOnce(history(...ids));
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  expect(await screen.findByRole("button", { name: "Retry history" })).toBeEnabled();
  expect(screen.getByRole("status")).toHaveTextContent("Care-plan history is unavailable");
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  expect(mockRead).toHaveBeenCalledTimes(1);
  refresh();
  if (ids.length) await screen.findByTestId("care-plan-change-retry-row");
  else await screen.findByTestId("care-plan-changes-empty");
  expect(screen.queryByTestId("care-plan-history-state")).not.toBeInTheDocument();
  expect(mockRead).toHaveBeenCalledTimes(2);
});

test("refresh failure retains qualified prior success, then retry replaces it", async () => {
  const failedRefresh = deferred(); const retry = deferred();
  mockRead.mockResolvedValueOnce(history("previous")).mockReturnValueOnce(failedRefresh.promise).mockReturnValueOnce(retry.promise);
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-change-previous");
  refresh();
  expect(screen.getByRole("status")).toHaveTextContent("Refreshing care-plan history");
  expect(screen.getByRole("status")).toHaveTextContent("may be out of date");
  expect(screen.getByTestId("care-plan-change-previous")).toBeInTheDocument();
  await settle(failedRefresh, new Error("synthetic refresh failure"), true);
  expect(screen.getByRole("status")).toHaveTextContent("Could not refresh care-plan history");
  expect(screen.getByTestId("care-plan-change-previous")).toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  refresh(); await settle(retry, history("current"));
  expect(screen.getByTestId("care-plan-change-current")).toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-change-previous")).not.toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-history-state")).not.toBeInTheDocument();
  expect(mockRead).toHaveBeenCalledTimes(3);
});

test("previous empty success is qualified during refresh and after failure", async () => {
  const request = deferred();
  mockRead.mockResolvedValueOnce(history()).mockReturnValueOnce(request.promise).mockResolvedValueOnce(history());
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-changes-empty"); refresh();
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-changes-previous-empty")).toHaveTextContent("last successfully loaded history");
  await settle(request, new Error("synthetic failure"), true);
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("may be out of date");
  refresh(); await screen.findByTestId("care-plan-changes-empty");
  expect(screen.queryByTestId("care-plan-changes-previous-empty")).not.toBeInTheDocument();
});

test.each([undefined, { data: {} }, { data: { changes: null } }, { data: { changes: {} } }])("malformed success is unavailable rather than empty: %j", async response => {
  mockRead.mockResolvedValueOnce(response);
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByRole("button", { name: "Retry history" });
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  expect(mockRead).toHaveBeenCalledTimes(1);
});

test.each([false, true])("older refresh cannot overwrite newer success (older failure=%s)", async fail => {
  const older = deferred(); const newer = deferred();
  mockRead.mockResolvedValueOnce(history("initial")).mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-change-initial"); refresh();
  // Existing save/receipt callbacks can refresh while an earlier GET is pending.
  // A completed save also reports its own outcome (B12 I7); that notice is the
  // save's, not the read's, so it is checked here and cleared for the read guard.
  act(() => { void mockOptions.onSuccess({ id: "synthetic-change", owner_told: false }); });
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(toast.success).toHaveBeenCalledWith("Care plan changed");
  toast.success.mockClear();
  await settle(newer, history("newer"));
  await settle(older, fail ? new Error("late synthetic error") : history("older"), fail);
  expect(screen.getByTestId("care-plan-change-newer")).toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-change-older")).not.toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-history-state")).not.toBeInTheDocument();
});

test.each([false, true])("horse change hides prior history and ignores its late response (failure=%s)", async fail => {
  const oldRefresh = deferred(); const newHorse = deferred();
  mockRead.mockResolvedValueOnce(history("horse-one")).mockReturnValueOnce(oldRefresh.promise).mockReturnValueOnce(newHorse.promise);
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-change-horse-one"); refresh();
  // Exercise the component guard even with an unlocked adapter test double.
  view.rerender(<CarePlanChangesPanel horseId="synthetic-h2" />);
  expect(screen.queryByTestId("care-plan-change-horse-one")).not.toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  await settle(oldRefresh, fail ? new Error("old horse error") : history("old-late"), fail);
  expect(screen.queryByTestId("care-plan-change-old-late")).not.toBeInTheDocument();
  await settle(newHorse, history("horse-two"));
  expect(screen.getByTestId("care-plan-change-horse-two")).toBeInTheDocument();
});

test("owner-view change discards staff history until the new read succeeds", async () => {
  const ownerRead = deferred();
  mockRead.mockResolvedValueOnce(history("staff")).mockReturnValueOnce(ownerRead.promise);
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />);
  await screen.findByTestId("care-plan-change-staff");
  view.rerender(<CarePlanChangesPanel horseId="synthetic-h1" ownerView />);
  expect(screen.queryByTestId("care-plan-change-staff")).not.toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-change-form")).not.toBeInTheDocument();
  await settle(ownerRead, history("owner"));
  expect(screen.getByTestId("care-plan-change-owner")).toHaveTextContent("Feeding: grain feed type");
  expect(screen.getByTestId("care-plan-change-owner")).not.toHaveTextContent("new-owner");
});

test.each(["actor", "barn", "role", "lifecycle"])("invalid %s capture hides retained data and blocks late adoption", async () => {
  const request = deferred();
  mockRead.mockResolvedValueOnce(history("private")).mockReturnValueOnce(request.promise);
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-change-private"); refresh();
  mockEpoch += 1;
  view.rerender(<CarePlanChangesPanel horseId="synthetic-h1" />);
  expect(screen.queryByTestId("care-plan-change-private")).not.toBeInTheDocument();
  await settle(request, history("late-private"));
  expect(screen.queryByTestId("care-plan-change-late-private")).not.toBeInTheDocument();
});

test("editor lock stays sealed until remount and invalidates pending history", async () => {
  const request = deferred();
  mockRead.mockResolvedValueOnce(history("private")).mockReturnValueOnce(request.promise).mockResolvedValueOnce(history("remounted"));
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />);
  await screen.findByTestId("care-plan-change-private"); refresh();
  mockControls = { ...mockControls, locked: true, disabled: true };
  view.rerender(<CarePlanChangesPanel horseId="synthetic-h2" canEdit />);
  expect(screen.queryByTestId("care-plan-change-private")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-history-retry")).toBeDisabled();
  expect(screen.getByTestId("care-plan-value")).toBeDisabled();
  act(() => mockOptions.onLock());
  await settle(request, history("late-private"));
  expect(screen.queryByTestId("care-plan-change-late-private")).not.toBeInTheDocument();
  expect(mockRead).toHaveBeenCalledTimes(2);
  view.unmount(); mockControls = { ...mockControls, locked: false, disabled: false };
  render(<CarePlanChangesPanel horseId="synthetic-h2" canEdit />);
  await screen.findByTestId("care-plan-change-remounted");
});

test("retry preserves pending-editor controls and private input", async () => {
  mockRead.mockResolvedValueOnce(history()).mockRejectedValueOnce(new Error("synthetic failure")).mockResolvedValueOnce(history("retried"));
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />);
  await screen.findByTestId("care-plan-changes-empty");
  fireEvent.change(screen.getByTestId("care-plan-value"), { target: { value: "private input" } });
  fireEvent.change(screen.getByTestId("care-plan-reason"), { target: { value: "retained reason" } });
  mockControls = { ...mockControls, pending: true, disabled: true };
  view.rerender(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />);
  refresh(); await screen.findByRole("button", { name: "Retry history" });
  refresh(); await screen.findByTestId("care-plan-change-retried");
  expect(screen.getByTestId("care-plan-value")).toHaveValue("private input");
  expect(screen.getByTestId("care-plan-reason")).toHaveValue("retained reason");
  expect(screen.getByTestId("care-plan-value")).toBeDisabled();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
});

test("unmounted pending read cannot affect a newly mounted history", async () => {
  const old = deferred();
  mockRead.mockReturnValueOnce(old.promise).mockResolvedValueOnce(history("new-mount"));
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  view.unmount(); render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-change-new-mount");
  await settle(old, history("unmounted"));
  expect(screen.queryByTestId("care-plan-change-unmounted")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-change-new-mount")).toBeInTheDocument();
});

test("missing horse never starts a history GET", async () => {
  render(<CarePlanChangesPanel />);
  expect(screen.getByRole("status")).toHaveTextContent("unavailable in this context");
  expect(screen.getByTestId("care-plan-history-retry")).toBeDisabled();
  await waitFor(() => expect(mockRead).not.toHaveBeenCalled());
});


test.each([401, 403, 404])("explicit GET rejection %s discards previously readable history", async status => {
  mockRead.mockResolvedValueOnce(history("formerly-readable")).mockRejectedValueOnce({ response: { status } });
  render(<CarePlanChangesPanel horseId="synthetic-h1" />);
  await screen.findByTestId("care-plan-change-formerly-readable"); refresh();
  await screen.findByRole("button", { name: "Retry history" });
  expect(screen.queryByTestId("care-plan-change-formerly-readable")).not.toBeInTheDocument();
  expect(screen.queryByTestId("care-plan-changes-empty")).not.toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Care-plan history is unavailable");
  expect(screen.getByRole("status")).not.toHaveTextContent("Showing the last");
});
