import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ArenaSchedule from "./ArenaSchedule";
import BarnLocations from "./BarnLocations";
import { api } from "../lib/api";

// FF-19-R009 / FF-18-R009 finding (31 Oct): opening the page and leaving it with nothing typed asked to save,
// submit or delete a draft, because the loaded note, title and source version were tracked as unsaved edits.
// Recovery now starts only once they are loaded, so they are its baseline.
const calls = [];
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "bo", role: "barn_owner", barn_id: "b" } }) }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../components/CareEditorStatus", () => () => null);
jest.mock("../components/ArenaResourcesCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../hooks/useOperationalRecovery", () => (options) => {
  calls.push({ enabled: options.enabled, form: options.form, baseVersion: options.baseVersion });
  return { capture: () => () => true, requestConfig: undefined, busy: false, disabled: false, recovery: {}, setError: jest.fn() };
});
jest.mock("../hooks/useWorkspaceEditor", () => () => ({ busy: false, disabled: false, execute: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const PAGES = [
  ["Arena Schedule", ArenaSchedule, "/onboarding/sources/arena-share", "Our arena times"],
  ["Barn Location Board", BarnLocations, "/onboarding/sources/location-share", "Our board"],
];

beforeEach(() => { calls.length = 0; });

test.each(PAGES)("%s: recovery starts only with the loaded note and title as its baseline", async (_name, Page, source, title) => {
  let releaseSource;
  api.get.mockImplementation((url) => {
    if (url === source) return new Promise((resolve) => { releaseSource = () => resolve({ data: { source_version: "v7", data: { note: "Ask at the office" } } }); });
    if (url.startsWith("/feature-modules/")) return Promise.resolve({ data: { records: [] } });
    return Promise.resolve({ data: { share: { enabled: true, title }, share_state: { state: "published" }, blocks: [], stalls: [],
                                     pastures: [], stats: {}, horse_locations: [] } });
  });
  render(<MemoryRouter><Page /></MemoryRouter>);
  await waitFor(() => expect(releaseSource).toBeDefined());
  // The board is here but the current source is not: recovery is off and the note cannot be typed into.
  expect(calls.every((c) => c.enabled === false)).toBe(true);
  const note = await screen.findByPlaceholderText(/^Note:/);
  expect(note).toBeDisabled();
  releaseSource();
  await waitFor(() => expect(calls.some((c) => c.enabled)).toBe(true));
  const first = calls.find((c) => c.enabled);
  expect(first.form).toEqual({ note: "Ask at the office", title });
  expect(first.baseVersion).toBe("v7");
  // Nothing changes after recovery starts, so nothing reads as an unsaved edit.
  const later = calls.slice(calls.indexOf(first));
  expect(later.every((c) => JSON.stringify([c.form, c.baseVersion]) === JSON.stringify([first.form, first.baseVersion]))).toBe(true);
  expect(note).not.toBeDisabled();
});
