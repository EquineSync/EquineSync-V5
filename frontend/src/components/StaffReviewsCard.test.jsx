// FF-22-R010: employee performance reviews, rated in words, never numbers; written by the
// person's supervisor; visible to them only when the supervisor decides.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { toast } from "sonner";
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
  // The staff member is chosen once the list of staff you review has answered.
  await screen.findByRole("option", { name: "Gail" });
  fireEvent.change(screen.getByTestId("staff-review-subject"), { target: { value: "g1" } });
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

// FF-01-R006 (R006-1c-5): the card's reads on the cards' rules, on every surface that renders it.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states".
// The cards' rules (the lead, 23 and 24 Nov 2026): a failed refresh never wipes the rows shown (they stay, "Not
// refreshed since <time>", with Try again); a refused read (403/404) hides the card; a 401 clears what was shown and
// says "Sign in again to see this."; a failed read never replaces an ended sign-in or a refusal; a decision's own
// 401/403/404 feeds the read.
// Each read answers from its own list, in order; the last answer repeats.
const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const plan = (caps, steps = {}) => {
  const queues = {
    "/staff-reviews/capabilities": [{ ...CAPS, ...caps }], "/staff-reviews/mine": [{ reviews: [] }],
    "/staff-reviews/supervisors": [LINES], "/staff-reviews/staff": [{ staff: [{ user_id: "g1", name: "Gail", role: "groom" }] }],
    "/staff-reviews": [{ reviews: [], truncated: false }], ...steps };
  return (url) => {
    const queue = queues[url];
    const step = queue.length > 1 ? queue.shift() : queue[0];
    if (typeof step === "function") return step();
    return step instanceof Error ? Promise.reject(step) : Promise.resolve({ data: step });
  };
};
const listOf = (...rows) => ({ reviews: rows, truncated: false });

// The lead's ruling 1 on 1c-5 (29 Nov 2026): "The capabilities read answers whether the reviews card belongs to this
// person at all. Until it answers yes, the screen has promised nothing, so a failure card would tell a groom, in a barn
// that never uses reviews, about a feature that isn't theirs." "Once capabilities have answered and the card shows, say
// each part's failure." "A failed refresh keeps what was shown, marked." "Add no retry in this PR: a remount reads
// again, as on main."
describe("the card's reads", () => {
  test.each([[503], [401]])(
    "until the capabilities have answered with a card to show, a failed first read (%s) renders nothing and reads nothing more", async (status) => {
      api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews/capabilities": [fail(status), { ...CAPS, can_write: true }] }));
      const { container } = render(<StaffReviewsCard />);
      await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/capabilities"));
      await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
      expect(container).toBeEmptyDOMElement();
      expect(api.get).toHaveBeenCalledTimes(1);
    });

  test("a refused read hides what it governs: the card for the capabilities, the list for the reviews, never 'No reviews yet.'", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews/capabilities": [fail(403)] }));
    const refused = render(<StaffReviewsCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/capabilities"));
    await new Promise((r) => setTimeout(r, 0));
    expect(refused.container).toBeEmptyDOMElement();
    refused.unmount();
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [fail(404)] }));
    render(<StaffReviewsCard />);
    expect(await screen.findByTestId("staff-review-subject")).toBeInTheDocument();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews", { params: {} }));
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByText("No reviews yet.")).toBeNull();
    expect(screen.queryByTestId("staff-reviews-list-read-failed")).toBeNull();
  });

  test("a 401 says to sign in again: for the whole card once it has shown, and for the list when its refresh is refused so", async () => {
    useAuth.mockReturnValue({ user: { id: "m1", role: "barn_manager" } });
    api.get.mockImplementation(plan({ can_set_supervisors: true }, {
      "/staff-reviews/capabilities": [{ ...CAPS, can_set_supervisors: true }, fail(401)] }));
    api.put.mockResolvedValue({ data: {} });
    const first = render(<StaffReviewsCard />);
    fireEvent.change(await screen.findByTestId("staff-review-supervisor-g1"), { target: { value: "t1" } });
    expect(await screen.findByTestId("staff-reviews-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("staff-reviews-supervisors")).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    first.unmount();
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [listOf(review()), fail(401)] }));
    api.post.mockResolvedValue({ data: {} });
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-share-r1"));
    expect(await screen.findByTestId("staff-reviews-list-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
    expect(screen.queryByText("No reviews yet.")).toBeNull();
  });

  test("the list's refresh after a decision keeps its rows on a plain failure, marked 'Not refreshed since', with Try again", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [listOf(review()), fail(503), listOf(review({ state: "shared" }))] }));
    api.post.mockResolvedValue({ data: {} });
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-share-r1"));
    const stale = await screen.findByTestId("staff-reviews-list-stale");
    expect(stale).toHaveTextContent("Not refreshed since");
    expect(screen.getByTestId("staff-review-r1")).toHaveTextContent("Gail");
    expect(screen.queryByText("No reviews yet.")).toBeNull();
    fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByTestId("staff-reviews-list-stale")).toBeNull());
    expect(screen.getByTestId("staff-review-r1")).toHaveTextContent("Shared");
  });

  test("a failed first read of each part says so, never as none: the reviews shared with you, the list, the staff and the supervisors", async () => {
    useAuth.mockReturnValue({ user: { id: "o1", role: "barn_owner" } });
    api.get.mockImplementation(plan({ can_write: true, can_read_own: true, can_set_supervisors: true }, {
      "/staff-reviews/mine": [fail(503)], "/staff-reviews": [fail(503)], "/staff-reviews/staff": [fail(503)],
      "/staff-reviews/supervisors": [fail(503)] }));
    render(<StaffReviewsCard />);
    expect(await screen.findByTestId("staff-reviews-mine-read-failed")).toHaveTextContent("Reviews shared with you could not be loaded.");
    expect(await screen.findByTestId("staff-reviews-list-read-failed")).toHaveTextContent("Reviews could not be loaded.");
    expect(await screen.findByTestId("staff-reviews-staff-read-failed")).toHaveTextContent("Staff members you review could not be loaded.");
    expect(await screen.findByTestId("staff-reviews-supervisors-read-failed")).toHaveTextContent("Supervisors could not be loaded.");
    expect(screen.queryByText("No reviews have been shared with you.")).toBeNull();
    expect(screen.queryByText("No reviews yet.")).toBeNull();
  });

  test("a supervisor change reads the card again; a failed re-read keeps the card and its lines, marked", async () => {
    useAuth.mockReturnValue({ user: { id: "m1", role: "barn_manager" } });
    api.get.mockImplementation(plan({ can_set_supervisors: true }, {
      "/staff-reviews/capabilities": [{ ...CAPS, can_set_supervisors: true }, fail(503)], "/staff-reviews/supervisors": [LINES, fail(503)] }));
    api.put.mockResolvedValue({ data: {} });
    render(<StaffReviewsCard />);
    fireEvent.change(await screen.findByTestId("staff-review-supervisor-g1"), { target: { value: "t1" } });
    expect(await screen.findByTestId("staff-reviews-stale")).toHaveTextContent("Not refreshed since");
    expect(await screen.findByTestId("staff-reviews-supervisors-stale")).toHaveTextContent("Not refreshed since");
    expect(screen.getByTestId("staff-review-supervisor-g1")).toBeInTheDocument();
    expect(screen.getByTestId("staff-review-supervisor-m2")).toBeDisabled();
  });

  test("a decision's own 401 is the sign-in line for the list at once, with no toast", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [listOf(review())] }));
    api.post.mockRejectedValue(fail(401));
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-share-r1"));
    expect(await screen.findByTestId("staff-reviews-list-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
    expect(api.get.mock.calls.filter(([url]) => url === "/staff-reviews")).toHaveLength(1);
  });

  test("a decision's own 403 removes the reviews at once and reads them again", async () => {
    let answer;
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [listOf(review(), review({ id: "r5" })),
      () => new Promise((resolve) => { answer = resolve; })] }));
    api.post.mockRejectedValue(fail(403));
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-share-r1"));
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/staff-reviews")).toHaveLength(2));
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
    expect(screen.queryByTestId("staff-review-r5")).toBeNull();
    expect(toast.error).toHaveBeenCalledWith("The change could not be saved.");
    answer({ data: listOf(review({ id: "r5" })) });
    expect(await screen.findByTestId("staff-review-r5")).toBeInTheDocument();
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
  });

  test("a decision's own 404 drops that review at once and reads again; a failed re-read keeps the others, marked", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [listOf(review(), review({ id: "r5" })), fail(503)] }));
    api.post.mockRejectedValue(fail(404));
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-discard-r1"));
    expect(await screen.findByTestId("staff-reviews-list-stale")).toHaveTextContent("Not refreshed since");
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
    expect(screen.getByTestId("staff-review-r5")).toBeInTheDocument();
  });

  test("a list cut at its limit still says so after a review is dropped from it and the re-read fails", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [{ reviews: [review(), review({ id: "r5" })], truncated: true }, fail(503)] }));
    api.post.mockRejectedValue(fail(404));
    render(<StaffReviewsCard />);
    expect(await screen.findByTestId("staff-reviews-truncated")).toHaveTextContent("Showing the most recent reviews only");
    fireEvent.click(await screen.findByTestId("staff-review-discard-r1"));
    expect(await screen.findByTestId("staff-reviews-list-stale")).toBeInTheDocument();
    // What the card makes of the rows it kept is settled before the note is read.
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
    expect(screen.getByTestId("staff-reviews-truncated")).toHaveTextContent("Showing the most recent reviews only");
  });

  test("a capabilities answer the card cannot read is a failed first read: nothing is shown, never a crash", async () => {
    api.get.mockImplementation(plan({}, { "/staff-reviews/capabilities": [{ enabled: true, can_write: true }] }));
    const { container } = render(<StaffReviewsCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/capabilities"));
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(container).toBeEmptyDOMElement();
  });

  // The delta review of 1c-5: a review made visible stays on the list, so the drop is the discard's alone. A failed
  // reload after a confirmed visibility change keeps the review, marked.
  test("a visibility change the server confirmed keeps the review listed when the reload after it fails", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [
      listOf(review({ state: "shared", version: 2, can_set_visibility: true })), fail(503)] }));
    api.post.mockResolvedValue({ data: {} });
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-visibility-r1"));
    expect(await screen.findByTestId("staff-reviews-list-stale")).toHaveTextContent("Not refreshed since");
    expect(screen.getByTestId("staff-review-r1")).toHaveTextContent("Gail");
  });

  // The lead (24 Nov 2026): "On a successful decision, drop that one row at once, whatever the refresh then does."
  test("a discard the server confirmed drops the draft at once: a failed reload does not list it again", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews": [listOf(review(), review({ id: "r5" })), fail(503)] }));
    api.post.mockResolvedValue({ data: {} });
    render(<StaffReviewsCard />);
    fireEvent.click(await screen.findByTestId("staff-review-discard-r1"));
    expect(await screen.findByTestId("staff-reviews-list-stale")).toHaveTextContent("Not refreshed since");
    expect(screen.queryByTestId("staff-review-r1")).toBeNull();
    expect(screen.getByTestId("staff-review-r5")).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith("Draft discarded.");
  });

  test("a supervisor change's own 401 is the sign-in line for the supervisors at once, with no toast", async () => {
    useAuth.mockReturnValue({ user: { id: "m1", role: "barn_manager" } });
    api.get.mockImplementation(plan({ can_set_supervisors: true }));
    api.put.mockRejectedValue(fail(401));
    render(<StaffReviewsCard />);
    fireEvent.change(await screen.findByTestId("staff-review-supervisor-g1"), { target: { value: "t1" } });
    expect(await screen.findByTestId("staff-reviews-supervisors-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("staff-review-supervisor-g1")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
  });

  test("a supervisor change's own 403 is said, hides the supervisors at once and reads them again", async () => {
    useAuth.mockReturnValue({ user: { id: "m1", role: "barn_manager" } });
    api.get.mockImplementation(plan({ can_set_supervisors: true }, { "/staff-reviews/supervisors": [LINES, () => new Promise(() => {})] }));
    api.put.mockRejectedValue(fail(403));
    render(<StaffReviewsCard />);
    fireEvent.change(await screen.findByTestId("staff-review-supervisor-g1"), { target: { value: "t1" } });
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/staff-reviews/supervisors")).toHaveLength(2));
    expect(screen.queryByTestId("staff-reviews-supervisors")).toBeNull();
    expect(toast.error).toHaveBeenCalledWith("The change could not be saved.");
  });

  test("a supervisor change reads everyone's reviews again for someone who also writes them", async () => {
    useAuth.mockReturnValue({ user: { id: "o1", role: "barn_owner" } });
    api.get.mockImplementation(plan({ can_write: true, can_set_supervisors: true }, { "/staff-reviews": [listOf(review())] }));
    api.put.mockResolvedValue({ data: {} });
    render(<StaffReviewsCard />);
    fireEvent.change(await screen.findByTestId("staff-review-supervisor-g1"), { target: { value: "t1" } });
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/staff-reviews")).toHaveLength(2));
    expect(api.get).toHaveBeenLastCalledWith("/staff-reviews", { params: {} });
  });

  test("a refused list of the staff you review hides the picker, and the reviews stay shown", async () => {
    api.get.mockImplementation(plan({ can_write: true }, { "/staff-reviews/staff": [fail(403)], "/staff-reviews": [listOf(review())] }));
    render(<StaffReviewsCard />);
    expect(await screen.findByTestId("staff-review-r1")).toBeInTheDocument();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/staff"));
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByTestId("staff-review-subject")).toBeNull();
    expect(screen.queryByTestId("staff-review-new")).toBeNull();
    expect(screen.queryByTestId("staff-reviews-staff-read-failed")).toBeNull();
  });
});
