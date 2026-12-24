import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { InstructionReviewsPage, selectedWords } from "./CareInstructionReviews";
import { URGENT_ALONE, resetInstructionReviewsAvailable } from "../lib/instructionReviews";
import { api } from "../lib/api";

// FF-09-R007 (QR-063): routine changes reviewed together with Review Selected; an urgent change keeps its own button.
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "groom-1", role: "groom", barn_id: "barn-b" } }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  fmtDate: (v) => String(v), fmtDateTime: (v) => String(v),
}));

const change = (version, extra = {}) => ({
  id: `cic_${version}`, version, source: "care_plan_change", paths: ["feeding.amount"], reason: "Less grain",
  urgent: false, created_by_name: "Max Manager", created_at: "2026-11-03T10:00:00Z", ...extra,
});
const item = (horse_id, horse_name, version, extra = {}) => ({
  horse_id, horse_name, version, urgent: false, opened_at: "2026-11-03T10:00:00Z", changes: [change(version)], ...extra,
});
const COMET = item("h_comet", "Comet", 2);
const DUKE = item("h_duke", "Duke", 1);
const STAR = item("h_star", "Star", 3, { urgent: true, changes: [change(3, { urgent: true })] });

const renderPage = () => render(
  <MemoryRouter initialEntries={["/care/instruction-reviews"]}>
    <Routes><Route path="/care/instruction-reviews" element={<InstructionReviewsPage />} /></Routes>
  </MemoryRouter>,
);
const reviewSelectedButton = () => screen.getByTestId("instruction-reviews-review-selected");

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset();
  resetInstructionReviewsAvailable();
});

test("routine changes are picked and reviewed together, and an urgent one is never offered for it", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [COMET, DUKE, STAR] } }).mockResolvedValueOnce({ data: { items: [STAR] } });
  api.post.mockResolvedValue({ data: { items: [
    { horse_id: "h_comet", version: 2, status: "reviewed" }, { horse_id: "h_duke", version: 1, status: "reviewed" }] } });
  renderPage();
  expect(await screen.findByText("Comet")).toBeInTheDocument();
  expect(screen.getByTestId("instruction-reviews-together")).toHaveTextContent(
    "You can review routine changes together: select each one you have read, then Review Selected. An urgent change is reviewed on its own.");
  // Nothing is picked for the worker: the button waits for a pick.
  expect(reviewSelectedButton()).toBeDisabled();
  expect(reviewSelectedButton()).toHaveTextContent(/^Review Selected$/);
  expect(screen.queryByTestId("instruction-review-pick-h_star")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("instruction-review-h_star")).getByTestId("instruction-review-confirm-h_star")).toBeInTheDocument();
  expect(screen.getByLabelText("Select Comet")).not.toBeChecked();
  fireEvent.click(screen.getByLabelText("Select Comet"));
  fireEvent.click(screen.getByLabelText("Select Duke"));
  expect(reviewSelectedButton()).toHaveTextContent("Review Selected (2)");
  fireEvent.click(reviewSelectedButton());
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/instruction-reviews/review-selected", {
    items: [{ horse_id: "h_comet", version: 2 }, { horse_id: "h_duke", version: 1 }] }));
  expect(api.post).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.getByTestId("instruction-reviews-message")).toHaveTextContent(
    "You have reviewed the instructions for 2 horses."));
  // The list is read again: only the urgent change is left, with its own button and nothing to group.
  await waitFor(() => expect(screen.queryByText("Comet")).not.toBeInTheDocument());
  expect(screen.getByTestId("instruction-review-confirm-h_star")).toBeInTheDocument();
  expect(screen.queryByTestId("instruction-reviews-together")).not.toBeInTheDocument();
});

test("unpicking a change leaves it out of what is sent", async () => {
  api.get.mockResolvedValue({ data: { items: [COMET, DUKE] } });
  api.post.mockResolvedValue({ data: { items: [{ horse_id: "h_duke", version: 1, status: "reviewed" }] } });
  renderPage();
  fireEvent.click(await screen.findByLabelText("Select Comet"));
  fireEvent.click(screen.getByLabelText("Select Duke"));
  fireEvent.click(screen.getByLabelText("Select Comet"));
  expect(reviewSelectedButton()).toHaveTextContent("Review Selected (1)");
  fireEvent.click(reviewSelectedButton());
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/instruction-reviews/review-selected", {
    items: [{ horse_id: "h_duke", version: 1 }] }));
  await waitFor(() => expect(screen.getByTestId("instruction-reviews-message")).toHaveTextContent(
    "You have reviewed Duke's instructions, version 1."));
});

test("with one routine change there is nothing to review together", async () => {
  api.get.mockResolvedValue({ data: { items: [COMET, STAR] } });
  renderPage();
  expect(await screen.findByText("Comet")).toBeInTheDocument();
  expect(screen.queryByTestId("instruction-reviews-together")).not.toBeInTheDocument();
  expect(screen.queryByTestId("instruction-review-pick-h_comet")).not.toBeInTheDocument();
  expect(screen.getByTestId("instruction-review-confirm-h_comet")).toBeInTheDocument();
});

test("a server without the grouped review says so, and keeps the picks for a retry", async () => {
  api.get.mockResolvedValue({ data: { items: [COMET, DUKE] } });
  api.post.mockRejectedValueOnce({ response: { status: 404 } });
  renderPage();
  fireEvent.click(await screen.findByLabelText("Select Comet"));
  fireEvent.click(reviewSelectedButton());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Reviewing changes together is not available here yet. Review each one on its own.");
  expect(screen.getByLabelText("Select Comet")).toBeChecked();
  expect(reviewSelectedButton()).toBeEnabled();
});

test("each change the server refused is said in its own words, after the ones it reviewed", () => {
  const chosen = [COMET, DUKE, item("h_juno", "Juno", 4), item("h_moss", "Moss", 1), item("h_x", null, 2)];
  expect(selectedWords([
    { horse_id: "h_comet", version: 2, status: "replayed" },
    { horse_id: "h_duke", version: 1, status: "refused", detail: { code: URGENT_ALONE } },
    { horse_id: "h_juno", version: 4, status: "refused", detail: { code: "instruction_version_superseded", current_version: 5 } },
    { horse_id: "h_moss", version: 1, status: "refused", detail: { code: "instruction_review_not_needed" } },
    { horse_id: "h_x", version: 2, status: "refused", detail: "Horse not found" },
  ], chosen)).toBe([
    "You have reviewed Comet's instructions, version 2.",
    "Duke has an urgent change. Review it on its own.",
    "Juno's instructions changed again. Review the newest version.",
    "There is no review waiting for you on Moss now.",
    "This horse: Horse not found",
  ].join(" "));
});

test("a pick names the version on its card: once that horse's instructions change again, it is not sent", async () => {
  const MOSS = item("h_moss", "Moss", 1);
  api.get.mockResolvedValueOnce({ data: { items: [COMET, DUKE, MOSS] } })
    .mockResolvedValueOnce({ data: { items: [{ ...COMET, version: 3, changes: [change(3), change(2)] }, MOSS] } });
  api.post.mockResolvedValue({ data: { replayed: false, review: { status: "reviewed" } } });
  renderPage();
  fireEvent.click(await screen.findByLabelText("Select Comet"));
  expect(reviewSelectedButton()).toHaveTextContent("Review Selected (1)");
  // Duke reviewed on its own; the list read again has Comet at a newer version.
  fireEvent.click(screen.getByTestId("instruction-review-confirm-h_duke"));
  await waitFor(() => expect(screen.queryByText("Duke")).not.toBeInTheDocument());
  expect(screen.getByLabelText("Select Comet")).not.toBeChecked();
  expect(reviewSelectedButton()).toBeDisabled();
  expect(reviewSelectedButton()).toHaveTextContent(/^Review Selected$/);
});

test("after a group review every pick is cleared, so a change it refused is not still ticked", async () => {
  const MOSS = item("h_moss", "Moss", 1);
  api.get.mockResolvedValueOnce({ data: { items: [COMET, DUKE] } }).mockResolvedValueOnce({ data: { items: [DUKE, MOSS] } });
  api.post.mockResolvedValueOnce({ data: { items: [
    { horse_id: "h_comet", version: 2, status: "reviewed" },
    { horse_id: "h_duke", version: 1, status: "refused", detail: { message: "Your review could not be saved. Try again." } }] } });
  renderPage();
  fireEvent.click(await screen.findByLabelText("Select Comet"));
  fireEvent.click(screen.getByLabelText("Select Duke"));
  fireEvent.click(reviewSelectedButton());
  await waitFor(() => expect(screen.getByTestId("instruction-reviews-message")).toHaveTextContent(
    "You have reviewed Comet's instructions, version 2. Duke: Your review could not be saved. Try again."));
  // Read again: Duke, which was refused, is still there at the same version, with a new change for Moss.
  expect(await screen.findByText("Moss")).toBeInTheDocument();
  expect(screen.getByLabelText("Select Duke")).not.toBeChecked();
  expect(reviewSelectedButton()).toBeDisabled();
});
