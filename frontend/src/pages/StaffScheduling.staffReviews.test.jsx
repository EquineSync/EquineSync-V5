// FF-01-R006 (R006-1c-5): on Staff Scheduling, the performance reviews card keeps its rows when its refresh fails,
// marked.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states".
// The cards' rules (the lead, 23 and 24 Nov 2026): a failed refresh never wipes the rows shown (they stay, "Not
// refreshed since <time>", with Try again).
// The real page and the real card; the offboarding card is stood in for.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import StaffScheduling from "./StaffScheduling";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "barn_owner" } }) }));
jest.mock("../components/StaffOffboardingCard", () => () => null);

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const CAPS = { enabled: true, can_write: true, can_set_supervisors: false, can_read_own: false,
  ratings: [{ value: "meeting_expectations", label: "Meeting expectations" }], areas: [{ key: "quality", label: "Quality of work" }],
  overall_allows_does_not_apply: true, comment: true, comment_max: 2000 };
const REVIEW = { id: "r1", version: 1, subject_user_id: "g1", subject_name: "Gail", author_user_id: "o1", author_name: "Olive",
  period_start: "2026-10-01", period_end: "2026-10-31", overall: "meeting_expectations", overall_label: "Meeting expectations",
  areas: { quality: "meeting_expectations" }, area_labels: { quality: "Meeting expectations" }, comment: "", state: "draft" };

beforeEach(() => { jest.clearAllMocks(); });

// The lead's rule in hooks/useWidgetRead.js: "a row whose decision the server has just confirmed is known to be
// decided. It is dropped at once, whatever the refresh then does." The discarded draft goes; the shared review stays.
test("the reviews card's failed refresh on Staff Scheduling keeps its rows, marked 'Not refreshed since', with Try again", async () => {
  let lists = 0;
  const shared = { ...REVIEW, id: "r2", state: "shared" };
  api.get.mockImplementation((url) => {
    if (url === "/feature-modules/staff-scheduling") return Promise.resolve({ data: { records: [] } });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [] });
    if (url === "/staff-reviews/capabilities") return Promise.resolve({ data: CAPS });
    if (url === "/staff-reviews/staff") return Promise.resolve({ data: { staff: [{ user_id: "g1", name: "Gail", role: "groom" }] } });
    if (url === "/staff-reviews") return (lists += 1) === 2 ? Promise.reject(fail(503)) : Promise.resolve({ data: { reviews: [REVIEW, shared], truncated: false } });
    return Promise.reject(fail(404));
  });
  api.post.mockResolvedValue({ data: {} });
  render(<MemoryRouter><StaffScheduling /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("staff-review-discard-r1"));
  const stale = await screen.findByTestId("staff-reviews-list-stale");
  expect(stale).toHaveTextContent("Not refreshed since");
  expect(screen.queryByTestId("staff-review-r1")).toBeNull();
  expect(within(screen.getByTestId("staff-scheduling-page")).getByTestId("staff-review-r2")).toHaveTextContent("Gail");
  expect(screen.queryByText("No reviews yet.")).toBeNull();
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
});

// The lead's ruling 1 on 1c-5 (29 Nov 2026): "Tests: on MyWork, StaffScheduling and the trainer dashboard, a failed
// first capabilities read renders no card."
test.each([[503], [401]])("on Staff Scheduling, a failed first capabilities read (%s) renders no reviews card", async (status) => {
  api.get.mockImplementation((url) => {
    if (url === "/feature-modules/staff-scheduling") return Promise.resolve({ data: { records: [] } });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [] });
    if (url === "/staff-reviews/capabilities") return Promise.reject(fail(status));
    return Promise.reject(fail(404));
  });
  render(<MemoryRouter><StaffScheduling /></MemoryRouter>);
  expect(await screen.findByTestId("staff-scheduling-page")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/capabilities"));
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  expect(screen.queryByTestId("staff-reviews")).toBeNull();
});
