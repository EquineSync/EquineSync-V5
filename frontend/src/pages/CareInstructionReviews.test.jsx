import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { InstructionReviewsPage, InstructionReviewStatus, pathLabel } from "./CareInstructionReviews";
import { withInstructionReviews, INSTRUCTION_REVIEWS_ITEM } from "../components/Sidebar";
import {
  instructionReviewsAvailable, resetInstructionReviewsAvailable, reviewsByHorse, urgentHeldHorses,
} from "../lib/instructionReviews";
import { featureHomeForPath } from "../lib/featureHomes";
import { api } from "../lib/api";

let mockUser = { id: "groom-1", role: "groom", barn_id: "barn-b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  fmtDate: (v) => String(v), fmtDateTime: (v) => String(v),
}));

const change = (version, extra = {}) => ({
  id: `cic_${version}`, version, source: "care_plan_change", paths: ["feeding.amount"], reason: "Less grain",
  urgent: false, created_by_name: "Max Manager", created_at: "2026-11-03T10:00:00Z", ...extra,
});
const item = (extra = {}) => ({
  horse_id: "h_comet", horse_name: "Comet", version: 2, urgent: false, opened_at: "2026-11-03T10:00:00Z",
  changes: [change(2), change(1, { paths: ["turnout.buddies"], reason: "Kicked Juno" })], ...extra,
});

const renderAt = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <Routes>
      <Route path="/care/instruction-reviews" element={<InstructionReviewsPage />} />
      <Route path="/care/instruction-reviews/horses/:horseId" element={<InstructionReviewStatus />} />
    </Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset();
  resetInstructionReviewsAvailable();
  mockUser = { id: "groom-1", role: "groom", barn_id: "barn-b" };
});

test("the page says reviews are not here when the server has none", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  renderAt("/care/instruction-reviews");
  expect(await screen.findByTestId("instruction-reviews-unavailable")).toBeInTheDocument();
});

test("a worker sees every change since they last reviewed and records the current version", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item()] } }).mockResolvedValueOnce({ data: { items: [] } });
  api.post.mockResolvedValue({ data: { replayed: false, review: { status: "reviewed" } } });
  renderAt("/care/instruction-reviews");
  expect(await screen.findByText("Comet")).toBeInTheDocument();
  expect(screen.getByText("2 changes since you last reviewed this horse. Version 2 is current.")).toBeInTheDocument();
  expect(screen.getByTestId("instruction-change-1")).toHaveTextContent("Turnout: buddies");
  expect(screen.getByTestId("instruction-change-1")).toHaveTextContent("Kicked Juno");
  expect(screen.getByText(/A shift handoff does not count as this review/)).toBeInTheDocument();
  expect(screen.queryByText("Who has reviewed")).not.toBeInTheDocument();   // a groom is not a barn lead
  fireEvent.click(screen.getByTestId("instruction-review-confirm-h_comet"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/instruction-reviews/horses/h_comet/review", { version: 2 }));
  await waitFor(() => expect(screen.getByTestId("instruction-reviews-message")).toHaveTextContent("version 2"));
  expect(await screen.findByTestId("instruction-reviews-empty")).toBeInTheDocument();
});

test("an urgent change says it must be reviewed before the horse's tasks are marked done", async () => {
  api.get.mockResolvedValue({ data: { items: [item({ urgent: true, changes: [change(2, { urgent: true })] })] } });
  renderAt("/care/instruction-reviews");
  expect(await screen.findByTestId("instruction-review-urgent-h_comet")).toHaveTextContent("before marking this horse's tasks done");
  expect(screen.getByText("Version 2 is current.")).toBeInTheDocument();
});

test("a version that changed again is reloaded, never recorded as read", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item()] } })
    .mockResolvedValueOnce({ data: { items: [item({ version: 3, changes: [change(3), change(2)] })] } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "instruction_version_superseded", current_version: 3 } } } });
  renderAt("/care/instruction-reviews");
  fireEvent.click(await screen.findByTestId("instruction-review-confirm-h_comet"));
  await waitFor(() => expect(screen.getByTestId("instruction-reviews-message")).toHaveTextContent("changed again"));
  expect(await screen.findByText("I have read version 3")).toBeInTheDocument();
});

test("a review on a profile merged away closes the card with the server's words, not a retry", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item()] } }).mockResolvedValueOnce({ data: { items: [] } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "horse_merged", message: "This profile was merged into Bolt; there is nothing to review here." } } } });
  renderAt("/care/instruction-reviews");
  fireEvent.click(await screen.findByTestId("instruction-review-confirm-h_comet"));
  await waitFor(() => expect(screen.getByTestId("instruction-reviews-message"))
    .toHaveTextContent("This profile was merged into Bolt; there is nothing to review here."));
  await waitFor(() => expect(screen.queryByTestId("instruction-review-h_comet")).not.toBeInTheDocument());
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("any other failure keeps the review on screen with the server's words", async () => {
  api.get.mockResolvedValue({ data: { items: [item()] } });
  api.post.mockRejectedValue({ response: { status: 500, data: { detail: "Server busy" } } });
  renderAt("/care/instruction-reviews");
  fireEvent.click(await screen.findByTestId("instruction-review-confirm-h_comet"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Server busy");
  expect(screen.getByTestId("instruction-review-confirm-h_comet")).not.toBeDisabled();
});

test("a slower earlier reload never shows an older list over a newer one", async () => {
  let resolveFirst;
  api.get.mockResolvedValueOnce({ data: { items: [item(), item({ horse_id: "h_duke", horse_name: "Duke" })] } })
    .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))   // reload after Comet
    .mockResolvedValueOnce({ data: { items: [] } });                                       // reload after Duke
  api.post.mockResolvedValue({ data: { replayed: false, review: { status: "reviewed" } } });
  renderAt("/care/instruction-reviews");
  fireEvent.click(await screen.findByTestId("instruction-review-confirm-h_comet"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByTestId("instruction-review-confirm-h_duke"));
  expect(await screen.findByTestId("instruction-reviews-empty")).toBeInTheDocument();
  resolveFirst({ data: { items: [item({ horse_id: "h_duke", horse_name: "Duke" })] } });   // the stale answer arrives last
  await new Promise((r) => setTimeout(r, 0));
  expect(screen.getByTestId("instruction-reviews-empty")).toBeInTheDocument();
  expect(screen.queryByTestId("instruction-review-h_duke")).not.toBeInTheDocument();
});

test("a barn lead reads who has reviewed a horse's current version", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-b" };
  api.get.mockResolvedValue({ data: {
    horse_id: "h_comet", horse_name: "Comet", current: change(2, { urgent: true }), history: [change(2), change(1)],
    needs: [{ worker_id: "groom-1", worker_name: "Gus", status: "open", urgent: true, opened_at: "x" },
            { worker_id: "groom-2", worker_name: "Ann", status: "reviewed", urgent: false, opened_at: "x", reviewed_at: "2026-11-03T11:00:00Z" },
            { worker_id: "groom-3", worker_name: "Bo", status: "unassigned", urgent: false, opened_at: "x" }] } });
  renderAt("/care/instruction-reviews/horses/h_comet");
  expect(await screen.findByTestId("instruction-review-need-groom-1")).toHaveTextContent("Gus: Waiting for review (urgent)");
  expect(screen.getByTestId("instruction-review-need-groom-2")).toHaveTextContent("Ann: Reviewed");
  expect(screen.getByTestId("instruction-review-need-groom-3")).toHaveTextContent("No longer on this horse's tasks");
  expect(api.get).toHaveBeenCalledWith("/care/instruction-reviews/horses/h_comet");
});

test("the menu shows changed instructions to barn staff only where the server says reviews are on", async () => {
  const sections = [{ label: "Daily Work", items: [{ to: "/today", label: "Today" }] }];
  expect(withInstructionReviews(sections, false, "groom")).toBe(sections);
  expect(withInstructionReviews(sections, true, "horse_owner")).toBe(sections);
  expect(withInstructionReviews(sections, true, "groom")[0].items).toContain(INSTRUCTION_REVIEWS_ITEM);
  api.get.mockResolvedValueOnce({ data: { detail: "a page, not the list" } });
  expect(await instructionReviewsAvailable()).toBe(false);   // only the list's own shape counts
  resetInstructionReviewsAvailable();
  api.get.mockResolvedValueOnce({ data: { items: [] } });
  expect(await instructionReviewsAvailable()).toBe(true);
});

test("reviews by horse and the horses held for a task", () => {
  const byHorse = reviewsByHorse([item({ urgent: true }), item({ horse_id: "h_duke", horse_name: "Duke", urgent: false })]);
  expect(byHorse.h_comet).toEqual({ version: 2, urgent: true, horseName: "Comet" });
  expect(urgentHeldHorses({ linked_horse_ids: ["h_comet", "h_duke"] }, byHorse)).toEqual(["h_comet"]);
  expect(urgentHeldHorses({ linked_horse_ids: ["h_duke"] }, byHorse)).toEqual([]);
  expect(pathLabel("feeding.amount")).toBe("Feeding: amount");
  expect(pathLabel("stall_rest")).toBe("Stall rest");
  expect(featureHomeForPath("/care/instruction-reviews/horses/h_comet")).toBe("/care/instruction-reviews");
});
