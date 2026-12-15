// FF-06-R008-A (lead ruling L4): with clinical corrections on, resolving an injury case is a correction: only whoever
// may make it sees Resolve, it asks why, and it names the version seen. Off, Resolve is as before.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import HealthCareLogs from "./HealthCareLogs";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn(), delete: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../components/QuickAddSheet", () => () => null);

const kase = (id, extra = {}) => ({ id, updated_at: `2026-11-20T10:00:0${id.length}Z`,
  data: { horse_name: "Comet", case_title: `Heel ${id}`, status: "open", severity: "mild" }, ...extra });

const show = (cases, enabled) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("injury-tracking")
    ? { records: cases, ...(enabled ? { corrections_enabled: true } : {}) } : { records: [] } }));
  render(<HealthCareLogs />);
  return screen.findByText(`Heel ${cases[0].id}`);
};
const cardOf = (id) => screen.getByText(`Heel ${id}`).closest("div.rounded-xl");

beforeEach(() => { jest.clearAllMocks(); api.patch.mockResolvedValue({ data: {} }); });

test("switch off: Resolve sets the status as before", async () => {
  await show([kase("a")], false);
  fireEvent.click(screen.getByRole("button", { name: "Resolve" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/feature-modules/injury-tracking/records/a", { data: { status: "resolved" } }));
});

test.each([undefined, "case-v1"])("Resolve keeps reason and seen time with record version %s", async (version) => {
  await show([kase("a", { can_correct: true, record_version: version })], true);
  fireEvent.click(screen.getByRole("button", { name: "Resolve" }));
  expect(api.patch).not.toHaveBeenCalled();
  const card = cardOf("a");
  fireEvent.change(card.querySelector("input"), { target: { value: "Sound at the jog" } });
  fireEvent.click(screen.getByRole("button", { name: "Resolve case" }));
  const args = ["/feature-modules/injury-tracking/records/a",
    { data: { status: "resolved" }, reason: "Sound at the jog", seen_updated_at: "2026-11-20T10:00:01Z" }];
  if (version) args.push({ headers: { "If-Match": version, "X-Editor-Request-ID": expect.stringMatching(/^[A-Za-z0-9_-]{6,128}$/) } });
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith(...args));
});

test("switch on: someone who may not change the case sees no Resolve, and its history shows", async () => {
  await show([kase("b", { can_correct: false, correction_state: "corrected",
    corrections: [{ kind: "corrected", corrected_at: "2026-11-21", before: { status: "open" }, after: { status: "monitoring" }, reason: "Healing", corrected_by_name: "Gus", corrected_by_role: "groom" }] })], true);
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
  expect(screen.getByTestId("correction-label-b")).toHaveTextContent("Corrected");
  fireEvent.click(screen.getByTestId("correction-history-toggle-b"));
  expect(screen.getByTestId("correction-entry-b-0")).toHaveTextContent("Status: open → monitoring");
});
