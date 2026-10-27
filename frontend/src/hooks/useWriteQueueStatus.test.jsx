// Counts of unsettled offline writes, read from the queue on the first render
// and on every change; an unreadable queue is unknown (NaN), never zero.
import { act, renderHook } from "@testing-library/react";
jest.mock("../lib/writeQueue", () => ({ load: jest.fn(), subscribe: jest.fn() }));
import { load, subscribe } from "../lib/writeQueue";
import useWriteQueueStatus, { readWriteQueueStatus } from "./useWriteQueueStatus";

const unknown = { unsent: NaN, failed: NaN, held: NaN };

beforeEach(() => { jest.clearAllMocks(); });

test("the first render already reflects the queue, before any subscription callback", () => {
  load.mockReturnValue([{ state: "failed" }, { state: "held" }]);
  const seen = [];
  subscribe.mockImplementation(() => () => {}); // never calls back
  renderHook(() => { const s = useWriteQueueStatus(); seen.push(s); return s; });
  expect(seen[0]).toEqual({ unsent: 0, failed: 1, held: 1 });
});

test("counts waiting, failed and held writes on every change and stops listening on unmount", () => {
  let emit; const unsubscribe = jest.fn();
  load.mockReturnValue([]);
  subscribe.mockImplementation((fn) => { emit = fn; return unsubscribe; });
  const { result, unmount } = renderHook(() => useWriteQueueStatus());
  expect(result.current).toEqual({ unsent: 0, failed: 0, held: 0 });
  load.mockReturnValue([{ state: "queued" }, { state: "syncing" }, { state: "failed" }, { state: "held" }, { state: "synced" }]);
  act(() => emit([]));
  expect(result.current).toEqual({ unsent: 2, failed: 1, held: 1 });
  unmount();
  expect(unsubscribe).toHaveBeenCalledTimes(1);
});

test("an unreadable queue or an unexpected shape is unknown, not zero", () => {
  load.mockImplementation(() => { throw new Error("Device storage is unavailable"); });
  expect(readWriteQueueStatus()).toEqual(unknown);
  load.mockReset(); load.mockReturnValue(null);
  expect(readWriteQueueStatus()).toEqual(unknown);
  // The subscription's own fallback ([] after a failed read) is not trusted.
  let emit; subscribe.mockImplementation((fn) => { emit = fn; return () => {}; });
  load.mockReturnValue([]);
  const { result } = renderHook(() => useWriteQueueStatus());
  load.mockImplementation(() => { throw new Error("needs recovery"); });
  act(() => emit([]));
  expect(result.current).toEqual(unknown);
});
