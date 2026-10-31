import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ArenaSchedule from "./ArenaSchedule";
import BarnLocations from "./BarnLocations";
import { api } from "../lib/api";

// FF-19-R009 / FF-18-R009 finding (31 Oct): opening the page and leaving it with nothing typed asked to save,
// submit or delete a draft, because the loaded note, title and source version were tracked as unsaved edits.
// Recovery now starts only once the board and the current source are both loaded, so they are its baseline,
// and the note and sharing buttons stay disabled until then.
const calls = [];
// Stable like the real hook's, so the page loads once.
const mockCapture = () => () => true;
const mockSetError = jest.fn();
let mockError = "";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "bo", role: "barn_owner", barn_id: "b" } }) }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../components/CareEditorStatus", () => () => null);
jest.mock("../components/ArenaResourcesCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../hooks/useOperationalRecovery", () => (options) => {
  calls.push({ enabled: options.enabled, form: options.form, baseVersion: options.baseVersion });
  return { capture: mockCapture, requestConfig: undefined, busy: false, disabled: false, recovery: {}, setError: mockSetError,
           error: mockError, pending: false };
});
jest.mock("../hooks/useWorkspaceEditor", () => () => ({ busy: false, disabled: false, execute: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const PAGES = [
  ["Arena Schedule", ArenaSchedule, "/onboarding/sources/arena-share", "Our arena times", "arena-publish", "/arena-schedule-share"],
  ["Barn Location Board", BarnLocations, "/onboarding/sources/location-share", "Our board", "barn-locations-publish", "/barn-location-share"],
];
const CASES = PAGES.flatMap(([name, ...rest]) => [[name, "board first", ...rest], [name, "source first", ...rest]]);

beforeEach(() => { calls.length = 0; mockError = ""; api.get.mockReset(); });

test.each(CASES)("%s, %s: recovery starts only with the loaded note and title as its baseline",
  async (_name, order, Page, source, title, publishId, boardUrl) => {
    const release = {};
    const held = (key, data) => new Promise((resolve) => { release[key] = () => resolve({ data }); });
    api.get.mockImplementation((url) => {
      if (url === source) return held("source", { source_version: "v7", data: { note: "Ask at the office" } });
      if (url.startsWith("/feature-modules/")) return Promise.resolve({ data: { records: [] } });
      return held("board", { share: { enabled: true, title }, share_state: { state: "published" }, blocks: [], stalls: [],
                             pastures: [], stats: {}, horse_locations: [] });
    });
    render(<MemoryRouter><Page /></MemoryRouter>);
    await waitFor(() => expect(release.source && release.board).toBeTruthy());
    const [first, second] = order === "board first" ? ["board", "source"] : ["source", "board"];
    const before = calls.length;
    release[first]();
    // One of the two has arrived: recovery is off, and nothing can be typed or published yet.
    await waitFor(() => expect(calls.length).toBeGreaterThan(before));
    const note = await screen.findByPlaceholderText(/^Note:/);
    expect(calls.every((c) => c.enabled === false)).toBe(true);
    expect(note).toBeDisabled();
    expect(screen.getByTestId(publishId)).toBeDisabled();
    release[second]();
    await waitFor(() => expect(calls.some((c) => c.enabled)).toBe(true));
    const started = calls.find((c) => c.enabled);
    expect(started.form).toEqual({ note: "Ask at the office", title });
    expect(started.baseVersion).toBe("v7");
    // Nothing changes after recovery starts, so nothing reads as an unsaved edit.
    const later = calls.slice(calls.indexOf(started));
    expect(later.every((c) => JSON.stringify([c.form, c.baseVersion]) === JSON.stringify([started.form, started.baseVersion]))).toBe(true);
    await waitFor(() => expect(note).not.toBeDisabled());
    expect(screen.getByTestId(publishId)).not.toBeDisabled();
    // The page loaded once: one board read and one source read.
    expect(api.get.mock.calls.filter(([url]) => url === boardUrl)).toHaveLength(1);
    expect(api.get.mock.calls.filter(([url]) => url === source)).toHaveLength(1);
  });

test.each(PAGES)("%s: after the source failed, reviewing it loads the stored note rather than publishing a blank one",
  async (_name, Page, source, title, publishId) => {
    mockError = "The current sharing source is unavailable.";
    let sourceReads = 0;
    api.get.mockImplementation((url) => {
      if (url === source) {
        sourceReads += 1;
        return sourceReads === 1 ? Promise.reject(new Error("offline"))
          : Promise.resolve({ data: { source_version: "v8", data: { note: "Ask at the office" } } });
      }
      if (url.startsWith("/feature-modules/")) return Promise.resolve({ data: { records: [] } });
      return Promise.resolve({ data: { share: { enabled: true, title }, share_state: { state: "published" }, blocks: [], stalls: [],
                                       pastures: [], stats: {}, horse_locations: [] } });
    });
    render(<MemoryRouter><Page /></MemoryRouter>);
    const review = await screen.findByText("I reviewed the board; check current sharing settings");
    await waitFor(() => expect(sourceReads).toBe(1));
    expect(screen.getByPlaceholderText(/^Note:/)).toBeDisabled();
    fireEvent.click(review);
    await waitFor(() => expect(calls.some((c) => c.enabled)).toBe(true));
    const started = calls.find((c) => c.enabled);
    expect(started.form).toEqual({ note: "Ask at the office", title });
    expect(started.baseVersion).toBe("v8");
  });

test.each(PAGES)("%s: a second click while the review is loading starts no second read", async (_name, Page, source, title) => {
  mockError = "The current sharing source is unavailable.";
  let sourceReads = 0;
  let releaseReview;
  api.get.mockImplementation((url) => {
    if (url === source) {
      sourceReads += 1;
      if (sourceReads === 1) return Promise.reject(new Error("offline"));
      return new Promise((resolve) => { releaseReview = () => resolve({ data: { source_version: "v9", data: { note: "Stored" } } }); });
    }
    if (url.startsWith("/feature-modules/")) return Promise.resolve({ data: { records: [] } });
    return Promise.resolve({ data: { share: { enabled: true, title }, share_state: { state: "published" }, blocks: [], stalls: [],
                                     pastures: [], stats: {}, horse_locations: [] } });
  });
  render(<MemoryRouter><Page /></MemoryRouter>);
  const review = await screen.findByText("I reviewed the board; check current sharing settings");
  await waitFor(() => expect(sourceReads).toBe(1));
  fireEvent.click(review);
  fireEvent.click(review);
  await waitFor(() => expect(releaseReview).toBeDefined());
  expect(sourceReads).toBe(2);
  releaseReview();
  await waitFor(() => expect(calls.some((c) => c.enabled)).toBe(true));
  expect(calls.find((c) => c.enabled).form.note).toBe("Stored");
  expect(sourceReads).toBe(2);
});
