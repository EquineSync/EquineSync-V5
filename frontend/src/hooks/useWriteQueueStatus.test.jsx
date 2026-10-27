// Counts of unsettled offline writes, kept current from the queue's subscription.
import { act, renderHook } from "@testing-library/react";
jest.mock("../lib/writeQueue", () => ({ subscribe: jest.fn() }));
import { subscribe } from "../lib/writeQueue";
import useWriteQueueStatus from "./useWriteQueueStatus";

test("counts waiting, failed and held writes and stops listening on unmount", () => {
  let emit; const unsubscribe = jest.fn();
  subscribe.mockImplementation((fn) => { emit = fn; fn([]); return unsubscribe; });
  const { result, unmount } = renderHook(() => useWriteQueueStatus());
  expect(result.current).toEqual({ unsent: 0, failed: 0, held: 0 });
  act(() => emit([{ state: "queued" }, { state: "syncing" }, { state: "failed" }, { state: "held" }, { state: "synced" }]));
  expect(result.current).toEqual({ unsent: 2, failed: 1, held: 1 });
  act(() => emit(null));
  expect(result.current).toEqual({ unsent: 0, failed: 0, held: 0 });
  unmount();
  expect(unsubscribe).toHaveBeenCalledTimes(1);
});
