// FF-01-R006 (R006-1c-5): the trainer center and its three cards say what their reads did.
// The lead's R006-1c rulings (28 Nov 2026): "B: keep the page and its cards, marked "Not refreshed since <time>", as
// ruling B says for a card's rows. "Trainer center unavailable" only when there is nothing yet to show (a first load
// that fails). A 401 still clears everything, as always."
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states, with your quiet-mode exception on the owner and guardian dashboards". A trainer on
// this page is not that exception: the connections card's failed first read is said.
// The real page and its three cards (payouts, reviews, connections); the other panels are stood in for. Each read
// answers from its own list, in order; the last answer repeats.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TrainerDashboard from "./TrainerDashboard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "t1", role: "trainer", barn_id: "barn-1" } }) }));
jest.mock("../../components/TrustWorkflowPanel", () => () => null);
jest.mock("../../components/TrainerWorkflowPanel", () => () => null);
jest.mock("../../components/TurnoutDesigneesCard", () => () => null);
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const CENTER = { trainer: { id: "t1", name: "Avery Trainer" }, counts: { assigned_horses: 2 }, assigned_horses: [], riders: [],
  upcoming_lessons: [], recent_training: [], active_plans: [], timezone: "America/Denver" };
const PAYOUTS = { status: "onboarding", stripe_connect_account_id: "acct_1",
  payout_eligibility: { status: "onboarding", reasons: [], next_action: "finish_onboarding", onboarding_link_available: true } };
const AREAS = [{ key: "quality", label: "Quality of work" }];
const RATINGS = [{ value: "meeting_expectations", label: "Meeting expectations" }];
const CAPS = { enabled: true, can_write: true, can_set_supervisors: false, can_read_own: false, ratings: RATINGS, areas: AREAS,
  overall_allows_does_not_apply: true, comment: true, comment_max: 2000 };
const REVIEW = { id: "r1", version: 1, subject_user_id: "g1", subject_name: "Gail", author_user_id: "t1", author_name: "Avery",
  period_start: "2026-10-01", period_end: "2026-10-31", overall: "meeting_expectations", overall_label: "Meeting expectations",
  areas: { quality: "meeting_expectations" }, area_labels: { quality: "Meeting expectations" }, comment: "", state: "draft" };
const LINK = { id: "tcl_1", trainer_user_id: "t1", trainer_name: "Avery", client_user_id: "o1", client_name: "Olive", state: "invited",
  version: 1, side: "trainer", can_accept: false, can_decline: false, can_withdraw: true, can_end: false };
const plan = (steps = {}) => {
  const queues = {
    "/trainer/operating-center": [CENTER], "/trainer/connect/status": [PAYOUTS],
    "/staff-reviews/capabilities": [CAPS], "/staff-reviews/staff": [{ staff: [{ user_id: "g1", name: "Gail", role: "groom" }] }],
    "/staff-reviews": [{ reviews: [REVIEW], truncated: false }],
    "/trainer-authority/capabilities": [{ enabled: true }], "/trainer-authority/clients": [{ links: [LINK] }],
    "/trainer-authority/clients/candidates": [{ candidates: [] }], ...steps };
  return (url) => {
    const queue = queues[url];
    if (!queue) return Promise.reject(fail(404));
    const step = queue.length > 1 ? queue.shift() : queue[0];
    if (typeof step === "function") return step();
    return step instanceof Error ? Promise.reject(step) : Promise.resolve({ data: step });
  };
};
const show = () => render(<MemoryRouter><TrainerDashboard /></MemoryRouter>);
// The payout status the panel shows, from its own attribute (StatusPill passes its `testid` through as a plain attribute).
const payout = () => screen.queryByTestId("trainer-connect-status")?.getAttribute("data-connect-status") ?? null;

beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockResolvedValue({ data: {} });
});

test("a failed first load says Trainer center unavailable; once it answers, a failed refresh keeps the page and its cards, marked, with Try again", async () => {
  api.get.mockImplementation(plan({ "/trainer/operating-center": [fail(503), CENTER, fail(503), CENTER] }));
  show();
  expect(await screen.findByText("Trainer center unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("trainer-connect-status")).toBeNull();
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  await waitFor(() => expect(payout()).toBe("onboarding"));
  expect(await screen.findByTestId("staff-review-r1")).toHaveTextContent("Gail");
  expect(await screen.findByTestId("trainer-connection-tcl_1")).toHaveTextContent("Olive");
  expect(screen.queryByTestId("trainer-center-stale")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  const stale = await screen.findByTestId("trainer-center-stale");
  expect(stale).toHaveTextContent("Not refreshed since");
  expect(screen.queryByText("Trainer center unavailable")).toBeNull();
  expect(screen.getByTestId("trainer-stat-horses")).toHaveTextContent("2");
  expect(payout()).toBe("onboarding");
  expect(screen.getByTestId("staff-review-r1")).toBeInTheDocument();
  expect(screen.getByTestId("trainer-connection-tcl_1")).toBeInTheDocument();
  fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByTestId("trainer-center-stale")).toBeNull());
  expect(screen.getByTestId("trainer-stat-horses")).toHaveTextContent("2");
});

test("a 401 on a refresh clears the center and its cards and says to sign in again", async () => {
  api.get.mockImplementation(plan({ "/trainer/operating-center": [CENTER, fail(401)] }));
  show();
  expect(await screen.findByTestId("staff-review-r1")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  expect(await screen.findByTestId("trainer-center-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("trainer-center-stale")).toBeNull();
  expect(screen.queryByText("Trainer center unavailable")).toBeNull();
  expect(screen.queryByTestId("trainer-stat-horses")).toBeNull();
  expect(screen.queryByTestId("trainer-connect-status")).toBeNull();
  expect(screen.queryByTestId("staff-review-r1")).toBeNull();
  expect(screen.queryByTestId("trainer-connection-tcl_1")).toBeNull();
});

test("a plain failure after a 401 leaves the sign-in line, never Trainer center unavailable", async () => {
  api.get.mockImplementation(plan({ "/trainer/operating-center": [CENTER, fail(401), fail(503)] }));
  show();
  expect(await screen.findByTestId("staff-review-r1")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  expect(await screen.findByTestId("trainer-center-read-signed-out")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/trainer/operating-center")).toHaveLength(3));
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  expect(screen.getByTestId("trainer-center-read-signed-out")).toBeInTheDocument();
  expect(screen.queryByText("Trainer center unavailable")).toBeNull();
});

// The lead's ruling 2 on 1c-5 (29 Nov 2026): "A 403 or 404 on a refresh is the server's answer, not a failed read. Clear
// the page and cards and show "Trainer center unavailable" with the server's detail. The refusal wins in both orders"
// ... "If a refusal has no detail or only a bare "Not Found", use the page's own line. Test: a good read, then a
// refresh refused with 403, clears the rows and shows the detail; a later failed read does not bring the old rows back."
const refused = (status, detail) => Object.assign(fail(status), { response: { status, data: { detail } } });
const PAGE_LINE = "We couldn't load your dashboard. Refresh the page, or try again in a moment.";

test("a refused refresh (403) clears the center and shows the server's words; a later failed read keeps them and brings nothing back", async () => {
  api.get.mockImplementation(plan({ "/trainer/operating-center": [CENTER,
    refused(403, "Trainer operating center is for trainer accounts"), fail(503)] }));
  show();
  expect(await screen.findByTestId("staff-review-r1")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  expect(await screen.findByText("Trainer center unavailable")).toBeInTheDocument();
  expect(screen.getByText("Trainer operating center is for trainer accounts")).toBeInTheDocument();
  expect(screen.queryByTestId("trainer-center-stale")).toBeNull();
  expect(screen.queryByTestId("staff-review-r1")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-dashboard-refresh"));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/trainer/operating-center")).toHaveLength(3));
  await waitFor(() => expect(screen.getByTestId("trainer-dashboard-refresh")).not.toBeDisabled());
  expect(screen.getByText("Trainer operating center is for trainer accounts")).toBeInTheDocument();
  expect(screen.queryByText(PAGE_LINE)).toBeNull();
  expect(screen.queryByTestId("trainer-center-stale")).toBeNull();
  expect(screen.queryByTestId("trainer-stat-horses")).toBeNull();
  expect(screen.queryByTestId("staff-review-r1")).toBeNull();
});

test.each([["a bare Not Found", "Not Found"], ["no words", ""], ["words that are not text", { message: "x" }]])(
  "a refusal with %s shows the page's own sentence", async (_name, detail) => {
    api.get.mockImplementation(plan({ "/trainer/operating-center": [refused(404, detail)] }));
    show();
    expect(await screen.findByText("Trainer center unavailable")).toBeInTheDocument();
    expect(screen.getByText(PAGE_LINE)).toBeInTheDocument();
    expect(screen.queryByText("Not Found")).toBeNull();
  });

// The lead's ruling 1 on 1c-5 (29 Nov 2026): "Tests: on MyWork, StaffScheduling and the trainer dashboard, a failed
// first capabilities read renders no card."
test.each([[503], [401]])("on the trainer center, a failed first capabilities read (%s) renders no reviews card", async (status) => {
  api.get.mockImplementation(plan({ "/staff-reviews/capabilities": [fail(status)] }));
  show();
  expect(await screen.findByTestId("trainer-connection-tcl_1")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-reviews/capabilities"));
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  expect(screen.queryByTestId("staff-reviews")).toBeNull();
});

test("each card's own failure shows on the trainer center: payouts said in place, and the reviews' and connections' failed refreshes kept, marked", async () => {
  api.get.mockImplementation(plan({ "/trainer/connect/status": [fail(503)],
    "/staff-reviews": [{ reviews: [REVIEW], truncated: false }, fail(503)], "/trainer-authority/clients": [{ links: [LINK] }, fail(503)] }));
  show();
  expect(await screen.findByTestId("trainer-connect-status-read-failed")).toHaveTextContent("Could not load payout status.");
  fireEvent.click(await screen.findByTestId("staff-review-share-r1"));
  expect(await screen.findByTestId("staff-reviews-list-stale")).toHaveTextContent("Not refreshed since");
  expect(screen.getByTestId("staff-review-r1")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("trainer-connection-withdraw-tcl_1")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("trainer-connection-withdraw-tcl_1"));
  expect(await screen.findByTestId("trainer-connections-stale")).toHaveTextContent("Not refreshed since");
  expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Olive");
  expect(toast.error).not.toHaveBeenCalled();
});

test("for the trainer, the connections card's failed first read is said, not hidden", async () => {
  api.get.mockImplementation(plan({ "/trainer-authority/capabilities": [fail(503)] }));
  show();
  expect(await screen.findByTestId("trainer-connections-read-failed")).toHaveTextContent("Trainer connections could not be loaded.");
  expect(await screen.findByTestId("staff-review-r1")).toBeInTheDocument();
});
