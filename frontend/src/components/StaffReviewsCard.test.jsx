// FF-22-R010: employee performance reviews, rated in words, never numbers; written by the
// person's supervisor; visible to them only when the supervisor decides.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import StaffReviewsCard from "./StaffReviewsCard";

const RATINGS = [["exceeding_expectations", "Exceeding expectations"], ["meeting_expectations", "Meeting expectations"],
  ["improvement_needed", "Improvement needed"], ["does_not_apply", "Does not apply"]].map(([value, label]) => ({ value, label }));
const AREAS = [["job_knowledge", "Job knowledge and skills"], ["quality", "Quality of work"],
  ["reliability", "Reliability, attendance and punctuality"], ["horse_care_safety", "Horse care and safety"],
  ["communication", "Communication and teamwork"], ["initiative", "Initiative"], ["procedures", "Following barn procedures"]]
  .map(([key, label]) => ({ key, label }));
const CAPS = { enabled: true, can_write: false, can_set_supervisors: false, can_read_own: false, ratings: RATINGS, areas: AREAS,
  overall_allows_does_not_apply: true, comment: true, comment_max: 2000 };
const review = (extra) => ({ id: "r1", version: 1, subject_user_id: "g1", subject_name: "Gail", author_user_id: "t1",
  author_name: "Tess", period_start: "2026-10-01", period_end: "2026-10-31", overall: "meeting_expectations",
  overall_label: "Meeting expectations", areas: Object.fromEntries(AREAS.map((a) => [a.key, "meeting_expectations"])),
  area_labels: Object.fromEntries(AREAS.map((a) => [a.key, "Meeting expectations"])), comment: "", state: "draft",
  visible_to_employee: false, ...extra });
const LINES = { staff: [{ user_id: "g1", name: "Gail", role: "groom", version: 0, supervisor_user_id: null, can_change: true },
  { user_id: "m2", name: "Max", role: "barn_manager", version: 1, supervisor_user_id: "o1", can_change: false }],
  supervisors: [{ user_id: "t1", name: "Tess", role: "trainer" }, { user_id: "o1", name: "Olive", role: "barn_owner" }] };
const serve = (caps, data = {}) => (url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { ...CAPS, ...caps }
  : url.endsWith("/mine") ? { reviews: data.mine || [] } : url.endsWith("/staff") ? { staff: [{ user_id: "g1", name: "Gail", role: "groom" }] }
  : url.endsWith("/supervisors") ? LINES : { reviews: data.reviews || [], truncated: Boolean(data.truncated) } });

beforeEach(() => {
  jest.resetAllMocks();
  useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
});

test("renders nothing with the switch off or for someone with no part in reviews", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container, unmount } = render(<StaffReviewsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
  unmount();
  api.get.mockImplementation(serve({}));
  const second = render(<StaffReviewsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/capabilities"));
  expect(second.container).toBeEmptyDOMElement();
});

test("a staff member reads the reviews shown to them, in words, with no comment section or tools", async () => {
  useAuth.mockReturnValue({ user: { id: "g1", role: "groom" } });
  api.get.mockImplementation(serve({ can_read_own: true }, { mine: [review({ state: "shared", overall: "does_not_apply",
    overall_label: "Does not apply" })] }));
  render(<StaffReviewsCard />);
  const mine = await screen.findByTestId("staff-review-mine-r1");
  expect(mine).toHaveTextContent("Overall: Does not apply");
  expect(mine).toHaveTextContent("Initiative: Meeting expectations");
  expect(within(mine).queryByText(/\d+\s*(\/|out of|%)/)).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByTestId("staff-reviews-manage")).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/staff-reviews/staff");
});

test("a supervisor writes a review with every area, and 'Does not apply' is offered overall", async () => {
  api.get.mockImplementation(serve({ can_write: true }));
  api.post.mockResolvedValue({ data: {} });
  render(<StaffReviewsCard />);
  fireEvent.change(await screen.findByTestId("staff-review-subject"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("staff-review-new"));
  const overall = screen.getByTestId("staff-review-overall");
  expect(within(overall).getByText("Does not apply")).toBeTruthy();
  fireEvent.change(screen.getByTestId("staff-review-start"), { target: { value: "2026-10-01" } });
  fireEvent.change(screen.getByTestId("staff-review-end"), { target: { value: "2026-10-31" } });
  fireEvent.change(overall, { target: { value: "does_not_apply" } });
  AREAS.forEach((a) => fireEvent.change(screen.getByTestId(`staff-review-area-${a.key}`), { target: { value: "improvement_needed" } }));
  fireEvent.click(screen.getByTestId("staff-review-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/staff-reviews", {
    subject_user_id: "g1", period_start: "2026-10-01", period_end: "2026-10-31", overall: "does_not_apply",
    areas: Object.fromEntries(AREAS.map((a) => [a.key, "improvement_needed"])), comment: "", supersedes: null }));
});

test("a shared review is hidden until the supervisor makes it visible, and is replaced rather than edited", async () => {
  api.get.mockImplementation(serve({ can_write: true }, { reviews: [
    review(), review({ id: "r2", author_user_id: "someone-else" }), review({ id: "r3", state: "shared", version: 2, can_set_visibility: true }),
    review({ id: "r4", state: "shared", author_user_id: "o1", can_set_visibility: false })] }));
  api.post.mockResolvedValue({ data: {} });
  render(<StaffReviewsCard />);
  fireEvent.click(await screen.findByTestId("staff-review-share-r1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/staff-reviews/r1/share", { version: 1 }));
  expect(screen.queryByTestId("staff-review-share-r2")).toBeNull();
  const shared = screen.getByTestId("staff-review-r3");
  expect(shared).toHaveTextContent("Hidden from Gail");
  expect(within(shared).queryByText("Edit")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("staff-review-visibility-r3")).not.toBeDisabled());  // the share finished
  fireEvent.click(screen.getByTestId("staff-review-visibility-r3"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/staff-reviews/r3/visibility", { version: 2, visible: true }));
  await waitFor(() => expect(screen.getByTestId("staff-review-replace-r3")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("staff-review-replace-r3"));
  expect(screen.getByTestId("staff-review-form")).toHaveTextContent("This review replaces a shared one");
  expect(screen.queryByTestId("staff-review-visibility-r4")).toBeNull();  // the owner's review: theirs to show
  expect(screen.queryByTestId("staff-review-replace-r4")).toBeNull();     // and theirs to replace
});

test("the author can discard a draft about someone who has left", async () => {
  api.get.mockImplementation(serve({ can_write: true }, { reviews: [review({ id: "r9", subject_user_id: "gone" })] }));
  api.post.mockResolvedValue({ data: {} });
  render(<StaffReviewsCard />);
  expect(screen.queryByTestId("staff-review-share-r9")).toBeNull();
  fireEvent.click(await screen.findByTestId("staff-review-discard-r9"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/staff-reviews/r9/discard", { version: 1 }));
});

test("barn management sets supervisors; a line they may not change is locked", async () => {
  useAuth.mockReturnValue({ user: { id: "m1", role: "barn_manager" } });
  api.get.mockImplementation(serve({ can_set_supervisors: true }));
  api.put.mockResolvedValue({ data: {} });
  render(<StaffReviewsCard />);
  fireEvent.change(await screen.findByTestId("staff-review-supervisor-g1"), { target: { value: "t1" } });
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/staff-reviews/supervisors/g1", { version: 0, supervisor_user_id: "t1" }));
  expect(screen.getByTestId("staff-review-supervisor-m2")).toBeDisabled();
  expect(screen.queryByTestId("staff-reviews-manage")).toBeNull();
});

test("a list cut at its limit says so", async () => {
  api.get.mockImplementation(serve({ can_write: true }, { reviews: [review({ state: "shared" })], truncated: true }));
  render(<StaffReviewsCard />);
  expect(await screen.findByTestId("staff-reviews-truncated")).toHaveTextContent("Showing the most recent reviews only");
});
