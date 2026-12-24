// FF-27-R011: the writer's one written appeal of a review that wasn't published, in Your Reviews, against the shapes
// GET /directory/reviews/mine and POST /directory/reviews/{id}/appeal return (core/provider_directory.py my_reviews()
// with `appeal` and `appealable`, appeal_review()). Refusal texts are the server's own.
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderDirectory from "./ProviderDirectory";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-a" }, fmtDate: (d) => `date:${d}` }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: "horse_owner", barn_id: "barn-a" } }) }));
const mockConfig = { _expectedUser: "u1" };
const mockContext = { capture: () => () => true, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const SEARCH = "/directory/providers";
const MINE = "/directory/reviews/mine";
const APPEAL = "/directory/reviews/plr_3/appeal";
const ORDERING = { basis: "display name", explanation: "Alphabetical.", paid_placement: false };
const page = { data: { items: [{ listing_id: "pls_a", category: "vet", display_name: "Avery Equine Vet" }], ordering: ORDERING, filters: { category: null, state: null }, next: null } };
const rejected = (over = {}) => ({ id: "plr_3", listing_id: "pls_a", provider_user_id: "p1", author_user_id: "u1", rating: 2, text: "Late twice",
  status: "rejected", created_at: "2026-12-06T10:00:00+00:00", decision: { decision: "reject", reason: "Names a person", at: "2026-12-07T10:00:00+00:00" },
  appeal: null, appealable: true, ...over });
const sent = (over = {}) => ({ id: "pda_2", status: "waiting", text: "It names no one: the vet is the business.", sent_at: "2026-12-08T09:00:00+00:00", decision: null, ...over });
let answers;
const serve = () => api.get.mockImplementation((url) => {
  const answer = answers[url];
  if (typeof answer === "function") return answer();
  return answer?.response ? Promise.reject(answer) : Promise.resolve(answer);
});
const show = () => render(<MemoryRouter><ProviderDirectory /></MemoryRouter>);
const mineReads = () => api.get.mock.calls.filter(([url]) => url === MINE).length;

beforeEach(() => {
  jest.clearAllMocks();
  answers = { [SEARCH]: page, [MINE]: { data: { items: [rejected()] } } };
  serve();
});

test("a review that wasn't published offers one appeal, with the rule said before anything is sent", async () => {
  show();
  expect(await screen.findByTestId("directory-my-reviews")).toHaveTextContent("If one isn't published, the reason shows here, and you can appeal that decision once.");
  fireEvent.click(screen.getByTestId("directory-my-review-appeal-open-plr_3"));
  const form = screen.getByTestId("directory-my-review-appeal-form-plr_3");
  expect(form).toHaveTextContent("You can appeal this decision once, in writing. A platform admin who didn't make it decides your appeal.");
  expect(within(form).getByRole("button", { name: "Send Appeal" })).toBeDisabled();
});

test("sending the appeal posts its words, says who decides, and reads the writer's list again", async () => {
  api.post.mockResolvedValue({ data: sent() });
  show();
  fireEvent.click(await screen.findByTestId("directory-my-review-appeal-open-plr_3"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "  It names no one: the vet is the business.  " } });
  const before = mineReads();
  answers[MINE] = { data: { items: [rejected({ appeal: sent(), appealable: false })] } };
  fireEvent.click(screen.getByTestId("directory-my-review-appeal-form-plr_3-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(APPEAL, { text: "It names no one: the vet is the business." }, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Appeal sent. A platform admin who didn't make the first decision decides it."));
  await waitFor(() => expect(mineReads()).toBe(before + 1));
  const status = await screen.findByTestId("directory-my-review-appeal-plr_3");
  expect(status).toHaveTextContent("Waiting for a decision");
  expect(status).toHaveTextContent("A platform admin who didn't make the first decision decides your appeal. Their decision and its reason show here.");
  expect(screen.queryByTestId("directory-my-review-appeal-open-plr_3")).toBeNull();
});

test.each([
  ["upheld", "rejected", "First decision kept", "Your review stays unpublished."],
  ["overturned", "published", "First decision changed", "Your review is published on the listing."],
])("an appeal %s shows the outcome, its reason and the day, never who decided", async (outcome, status, pill, words) => {
  answers[MINE] = { data: { items: [rejected({ status, appealable: false,
    appeal: sent({ status: outcome, decision: { outcome: outcome === "upheld" ? "uphold" : "overturn", reason: "Read again by a second admin.", at: "2026-12-09T10:00:00+00:00" } }) })] } };
  show();
  const shown = await screen.findByTestId("directory-my-review-appeal-plr_3");
  expect(shown).toHaveTextContent(pill);
  expect(shown).toHaveTextContent(words);
  expect(screen.getByTestId("directory-my-review-appeal-plr_3-reason")).toHaveTextContent("Why (decided date:2026-12-09T10:00:00+00:00): Read again by a second admin.");
  expect(shown).not.toHaveTextContent(/admin-\d|account/);
});

test("no appeal is offered where the server says the review can't be appealed, or says nothing", async () => {
  answers[MINE] = { data: { items: [
    rejected({ id: "plr_4", appealable: false }),   // left before the rule: the server says no
    rejected({ id: "plr_5", appealable: undefined, appeal: undefined }),   // a server without appeals
    rejected({ id: "plr_6", status: "held", decision: null, appealable: false }),
  ] } };
  show();
  await screen.findByTestId("directory-my-review-plr_6");
  for (const id of ["plr_4", "plr_5", "plr_6"]) expect(screen.queryByTestId(`directory-my-review-appeal-open-${id}`)).toBeNull();
});

test("a refused appeal reads the writer's list again and says so", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "You've already appealed this decision. Each review is appealed once." } } });
  show();
  fireEvent.click(await screen.findByTestId("directory-my-review-appeal-open-plr_3"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "Again." } });
  const before = mineReads();
  fireEvent.click(screen.getByTestId("directory-my-review-appeal-form-plr_3-send"));
  expect(await screen.findByTestId("directory-my-review-appeal-notice-plr_3")).toHaveTextContent(
    "You've already appealed this decision. Each review is appealed once. Your reviews were read again.");
  expect(mineReads()).toBe(before + 1);
  expect(toast.success).not.toHaveBeenCalled();
});

test("a refused appeal whose re-read fails says what is shown may be out of date", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Review not found." } } });
  show();
  fireEvent.click(await screen.findByTestId("directory-my-review-appeal-open-plr_3"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "Again." } });
  answers[MINE] = { response: { status: 503, data: {} } };
  fireEvent.click(screen.getByTestId("directory-my-review-appeal-form-plr_3-send"));
  expect(await screen.findByTestId("directory-my-review-appeal-notice-plr_3")).toHaveTextContent(
    "Review not found. Your reviews could not be read again, so what is shown may be out of date.");
});

test("a refusal that isn't a change keeps the form and what was typed", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "Write your appeal: what you'd like a platform admin to know." } } });
  show();
  fireEvent.click(await screen.findByTestId("directory-my-review-appeal-open-plr_3"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "x" } });
  fireEvent.click(screen.getByTestId("directory-my-review-appeal-form-plr_3-send"));
  expect(await screen.findByTestId("directory-my-review-appeal-form-plr_3-notice")).toHaveTextContent("Write your appeal: what you'd like a platform admin to know.");
  expect(screen.getByLabelText("Your appeal")).toHaveValue("x");
});

test("with reviews switched off meanwhile, Your Reviews goes and nothing more is sent", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Not found" } } });
  show();
  fireEvent.click(await screen.findByTestId("directory-my-review-appeal-open-plr_3"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "Again." } });
  fireEvent.click(screen.getByTestId("directory-my-review-appeal-form-plr_3-send"));
  await waitFor(() => expect(screen.queryByTestId("directory-my-reviews")).toBeNull());
  expect(screen.getByTestId("provider-directory-page")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
