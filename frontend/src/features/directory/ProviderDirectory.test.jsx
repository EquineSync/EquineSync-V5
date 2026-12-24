// FF-27-R004, R005: the directory search page and its reviews, against the shapes GET /directory/providers,
// POST and GET /directory/providers/{id}/reviews and GET /directory/reviews/mine return (core/provider_directory.py
// search(), leave_review(), published_reviews(), my_reviews()). Refusal texts are the server's own.
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderDirectory from "./ProviderDirectory";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-a" }, fmtDate: (d) => `date:${d}` }));
const OWNER = { id: "u1", role: "horse_owner", barn_id: "barn-a" };
let mockUser = OWNER;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockConfig = { _expectedUser: "u1" };
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
// The hook keeps the callback it is given, so a test can seal the page as a person, barn or role change does.
let mockOnLock = null;
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: (onLock) => { mockOnLock = onLock; return mockContext; } }));

const SEARCH = "/directory/providers";
const MINE = "/directory/reviews/mine";
const ORDERING = {
  basis: "display name (case-folded, character-code order), then listing id",
  explanation: "Every listing that matches the filters is shown in the same alphabetical order of its display name. Nothing is boosted, and there is no paid placement.",
  paid_placement: false,
};
const item = (over = {}) => ({ listing_id: "pls_a", category: "vet", display_name: "Avery Equine Vet", ...over });
const page = (items, over = {}) => ({ data: { items, ordering: ORDERING, filters: { category: null, state: null }, next: null, ...over } });
const off = { response: { status: 404, data: { detail: "Not found" } } };
// The writer's own review as my_reviews() returns it: the last decision and its reason, never which admin made it.
const held = (over = {}) => ({ id: "plr_1", listing_id: "pls_a", provider_user_id: "p1", author_user_id: "u1", rating: 4,
  text: "Careful with a nervous mare.", status: "held", created_at: "2026-12-06T10:00:00+00:00", decision: null, ...over });
const PUBLISHED = `${SEARCH}/pls_a/reviews`;
const RULES = "You can review a provider once they've completed a visit with one of your horses, or once you've paid one of their invoices. Your review is held until a platform admin publishes it.";
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const show = () => render(<MemoryRouter><ProviderDirectory /></MemoryRouter>);
let answers;
const serve = () => api.get.mockImplementation((url, config) => {
  const answer = answers[url];
  if (typeof answer === "function") return answer(config);
  return answer instanceof Error || answer?.response ? Promise.reject(answer) : Promise.resolve(answer);
});
const searches = () => api.get.mock.calls.filter(([url]) => url === SEARCH);

beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true; mockOnLock = null; mockUser = OWNER;
  answers = { [SEARCH]: page([item()]), [MINE]: off };
  serve();
});

// --- Switched off first.
test("the page shows nothing and asks nothing more while the directory is off", async () => {
  answers[SEARCH] = off;
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(SEARCH, { ...mockConfig, params: { limit: 50 } }));
  await settle();
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);   // no review read before the directory answers
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused, failed or foreign first answer shows nothing", async () => {
  for (const answer of [
    { response: { status: 403, data: { detail: "Facility unavailable" } } },
    { response: { status: 402, data: { detail: { code: "payment_required", message: "Add a payment method to start using EquineSync." } } } },
    { response: { status: 503, data: {} } },
    new Error("Network Error"),
    { data: "<!doctype html>" },
    { data: { listing: null, versions: [] } },
  ]) {
    answers[SEARCH] = answer;
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("with the directory on and reviews off, search shows and nothing about reviews does", async () => {
  show();
  expect(await screen.findByTestId("directory-result-pls_a")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(MINE, mockConfig));
  await settle();
  expect(screen.queryByTestId("directory-review-open-pls_a")).toBeNull();
  expect(screen.queryByTestId("directory-my-reviews")).toBeNull();
  expect(screen.queryByTestId("directory-published-pls_a")).toBeNull();
  expect(screen.getByTestId("provider-directory-page")).not.toHaveTextContent(/leave a review|your reviews|read reviews|published reviews|held|rating/i);
  expect(api.get.mock.calls.filter(([url]) => url === PUBLISHED)).toHaveLength(0);
});

test("an answer for someone who has since changed is dropped", async () => {
  let finish;
  answers[SEARCH] = () => new Promise((resolve) => { finish = resolve; });
  const { container } = show();
  mockCurrent = false;
  finish(page([item()]));
  await settle();
  expect(container).toBeEmptyDOMElement();
});

// --- R004: the server's filters, its order, its words; a field the provider kept private reads "Not shared".
test("shows the results in the server's order with its own ordering words, and fields not shared in words", async () => {
  answers[SEARCH] = page([
    item({ listing_id: "pls_a", display_name: "Avery Equine Vet", bio: "Ambulatory practice.", services: ["Dentistry", "Lameness"], service_area_states: ["KY", "TN"],
      phone: "555-0100", email: "office@avery.example", website: "https://avery.example" }),
    item({ listing_id: "pls_b", category: "farrier", display_name: "blake shoeing" }),
  ]);
  show();
  const results = await screen.findByTestId("directory-results");
  const names = within(results).getAllByRole("heading").map((node) => node.textContent);
  expect(names).toEqual(["Avery Equine Vet", "blake shoeing"]);
  expect(screen.getByTestId("directory-ordering")).toHaveTextContent(ORDERING.explanation);
  expect(screen.getByTestId("directory-result-pls_a-services")).toHaveTextContent("Dentistry, Lameness");
  expect(screen.getByTestId("directory-result-pls_a-service_area_states")).toHaveTextContent("KY, TN");
  expect(within(screen.getByTestId("directory-result-pls_a-website")).getByRole("link")).toHaveAttribute("href", "https://avery.example");
  expect(screen.getByTestId("directory-result-pls_b")).toHaveTextContent("Farrier");
  // core/provider_directory.py public_view: search carries only the public fields, so a missing one was kept private.
  for (const field of ["bio", "services", "service_area_states", "phone", "email", "website"]) {
    expect(screen.getByTestId(`directory-result-pls_b-${field}`)).toHaveTextContent("Not shared");
  }
  // FF-27-R004: the directory keeps no availability, so each result labels it unknown and says why
  for (const listing of ["pls_a", "pls_b"]) {
    expect(screen.getByTestId(`directory-result-${listing}-availability`)).toHaveTextContent("Unknown. The directory does not record when a provider is available.");
  }
  expect(screen.getByTestId("provider-directory-page")).not.toHaveTextContent(/rank|rating|star|top rated|featured|sponsored|recommended|best/i);
  expect(screen.getByTestId("directory-end")).toHaveTextContent("That is every listing that matches.");
});

test("an answer without its ordering words still says how it is ordered, never more", async () => {
  answers[SEARCH] = page([item()], { ordering: undefined });
  show();
  expect(await screen.findByTestId("directory-ordering")).toHaveTextContent(ORDERING.explanation);
});

test("filters by kind and state with the parameters the route takes", async () => {
  show();
  await screen.findByTestId("directory-result-pls_a");
  answers[SEARCH] = page([item({ listing_id: "pls_c", display_name: "Casey Farrier", category: "farrier" })]);
  fireEvent.change(screen.getByLabelText("Kind of provider"), { target: { value: "farrier" } });
  fireEvent.change(screen.getByLabelText("State (two-letter code)"), { target: { value: " ky" } });
  fireEvent.click(screen.getByTestId("directory-search"));
  await screen.findByTestId("directory-result-pls_c");
  expect(searches().at(-1)[1]).toEqual({ ...mockConfig, params: { limit: 50, category: "farrier", state: "ky" } });
  expect(screen.queryByTestId("directory-result-pls_a")).toBeNull();
});

test.each([
  [{ status: 422, data: { detail: "state is a two-letter code." } }, "state is a two-letter code."],
  [{ status: 422, data: { detail: "category is one of: vet, farrier, other" } }, "category is one of: vet, farrier, other"],
  [{ status: 422, data: { detail: [{ loc: ["query", "state"], msg: "String should have at most 4 characters", type: "string_too_long" }] } }, "String should have at most 4 characters"],
])("a refused filter shows the server's words and keeps the earlier results (%#)", async (response, words) => {
  show();
  await screen.findByTestId("directory-result-pls_a");
  answers[SEARCH] = { response };
  fireEvent.change(screen.getByLabelText("State (two-letter code)"), { target: { value: "K" } });
  fireEvent.click(screen.getByTestId("directory-search"));
  expect(await screen.findByTestId("directory-notice")).toHaveTextContent(words);
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
});

test("no results read in words, with or without filters", async () => {
  answers[SEARCH] = page([]);
  show();
  expect(await screen.findByTestId("directory-empty")).toHaveTextContent("No providers are listed yet.");
  fireEvent.change(screen.getByLabelText("Kind of provider"), { target: { value: "vet" } });
  fireEvent.click(screen.getByTestId("directory-search"));
  await waitFor(() => expect(screen.getByTestId("directory-empty")).toHaveTextContent("No listings match these filters."));
});

test("an empty page that the server says has more does not claim that nothing is listed", async () => {
  answers[SEARCH] = page([], { next: "avery equine vet|pls_a" });
  show();
  expect(await screen.findByTestId("directory-empty")).toHaveTextContent("No listing on this page can be shown. Show more to keep looking.");
  expect(screen.getByTestId("directory-more")).toBeInTheDocument();
});

test("pages on with the server's next cursor sent back as it came", async () => {
  answers[SEARCH] = page([item()], { next: "avery equine vet|pls_a" });
  show();
  await screen.findByTestId("directory-result-pls_a");
  answers[SEARCH] = page([item({ listing_id: "pls_b", display_name: "Blake" })]);
  fireEvent.click(screen.getByTestId("directory-more"));
  await screen.findByTestId("directory-result-pls_b");
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
  expect(searches().at(-1)[1]).toEqual({ ...mockConfig, params: { limit: 50, after: "avery equine vet|pls_a" } });
  expect(screen.queryByTestId("directory-more")).toBeNull();
});

test("a slow answer for earlier filters never fills the list", async () => {
  show();
  await screen.findByTestId("directory-result-pls_a");
  let slow;
  answers[SEARCH] = () => new Promise((resolve) => { slow = resolve; });
  fireEvent.change(screen.getByLabelText("Kind of provider"), { target: { value: "vet" } });
  fireEvent.click(screen.getByTestId("directory-search"));
  answers[SEARCH] = page([item({ listing_id: "pls_f", display_name: "Finley", category: "farrier" })]);
  fireEvent.change(screen.getByLabelText("Kind of provider"), { target: { value: "farrier" } });
  fireEvent.click(screen.getByTestId("directory-search"));
  await screen.findByTestId("directory-result-pls_f");
  slow(page([item({ listing_id: "pls_v", display_name: "Vet slow" })]));
  await settle();
  expect(screen.queryByTestId("directory-result-pls_v")).toBeNull();
});

test("a search that meets the switch turned off takes the page away", async () => {
  const { container } = show();
  await screen.findByTestId("directory-result-pls_a");
  answers[SEARCH] = off;
  fireEvent.click(screen.getByTestId("directory-search"));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a later search that fails says so and keeps the results; Try again searches the same filters again", async () => {
  show();
  await screen.findByTestId("directory-result-pls_a");
  fireEvent.change(screen.getByLabelText("Kind of provider"), { target: { value: "vet" } });
  answers[SEARCH] = { response: { status: 500, data: {} } };
  fireEvent.click(screen.getByTestId("directory-search"));
  const failed = await screen.findByTestId("directory-failed");
  expect(failed).toHaveTextContent("The directory could not be searched.");
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
  answers[SEARCH] = page([item({ listing_id: "pls_v", display_name: "Vale Vets" })]);
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("directory-result-pls_v")).toBeInTheDocument();
  expect(screen.queryByTestId("directory-failed")).toBeNull();
  expect(screen.queryByTestId("directory-result-pls_a")).toBeNull();
  expect(searches().at(-1)[1]).toEqual({ ...mockConfig, params: { limit: 50, category: "vet" } });   // the search that failed
});

test("filters the server refuses after a failed search take Try again away: it would only repeat them", async () => {
  show();
  await screen.findByTestId("directory-result-pls_a");
  answers[SEARCH] = { response: { status: 500, data: {} } };
  fireEvent.click(screen.getByTestId("directory-search"));
  await screen.findByTestId("directory-failed");
  fireEvent.change(screen.getByLabelText("State (two-letter code)"), { target: { value: "K" } });
  answers[SEARCH] = { response: { status: 422, data: { detail: "state is a two-letter code." } } };
  fireEvent.click(screen.getByTestId("directory-search"));
  expect(await screen.findByTestId("directory-notice")).toHaveTextContent("state is a two-letter code.");
  expect(screen.queryByTestId("directory-failed")).toBeNull();
});

test("a search that fails after a refusal drops the refusal's words and offers Try again", async () => {
  show();
  await screen.findByTestId("directory-result-pls_a");
  fireEvent.change(screen.getByLabelText("State (two-letter code)"), { target: { value: "K" } });
  answers[SEARCH] = { response: { status: 422, data: { detail: "state is a two-letter code." } } };
  fireEvent.click(screen.getByTestId("directory-search"));
  await screen.findByTestId("directory-notice");
  answers[SEARCH] = { response: { status: 500, data: {} } };
  fireEvent.click(screen.getByTestId("directory-search"));
  await screen.findByTestId("directory-failed");
  expect(screen.queryByTestId("directory-notice")).toBeNull();
});

test("Try again after a failed Show more asks for the same next page and adds it", async () => {
  answers[SEARCH] = page([item()], { next: "cursor-1" });
  show();
  await screen.findByTestId("directory-result-pls_a");
  answers[SEARCH] = { response: { status: 503, data: {} } };
  fireEvent.click(screen.getByTestId("directory-more"));
  const failed = await screen.findByTestId("directory-failed");
  answers[SEARCH] = page([item({ listing_id: "pls_b", display_name: "Blake Shoeing" })]);
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("directory-result-pls_b")).toBeInTheDocument();
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
  expect(searches().at(-1)[1]).toEqual({ ...mockConfig, params: { limit: 50, after: "cursor-1" } });
});

// --- Sealed by a person, barn or role change, then shown again afresh.
test("when the page is sealed it goes, and a role change shows it again, read afresh", async () => {
  answers[MINE] = { data: { items: [] } };
  const { rerender } = show();
  await screen.findByTestId("directory-my-reviews");
  act(() => mockOnLock());
  expect(screen.queryByTestId("provider-directory-page")).toBeNull();
  mockUser = { ...OWNER, role: "trainer" };
  rerender(<MemoryRouter><ProviderDirectory /></MemoryRouter>);
  expect(await screen.findByTestId("directory-my-reviews")).toBeInTheDocument();
  expect(searches()).toHaveLength(2);
  expect(api.get.mock.calls.filter(([url]) => url === MINE)).toHaveLength(2);
});

test("a platform role or primary barn change also reads afresh; the same person re-rendering does not", async () => {
  const { rerender } = show();
  await screen.findByTestId("directory-result-pls_a");
  rerender(<MemoryRouter><ProviderDirectory /></MemoryRouter>);
  await settle();
  expect(searches()).toHaveLength(1);
  mockUser = { ...OWNER, platform_role: "support_admin" };
  rerender(<MemoryRouter><ProviderDirectory /></MemoryRouter>);
  await waitFor(() => expect(searches()).toHaveLength(2));
});

// --- R005: reviews, shown only where the reviews route answers. Each is held until a platform admin publishes it.
test("with reviews on, a review is left with the body the route takes and the author's list reads again", async () => {
  answers[MINE] = { data: { items: [] } };
  api.post.mockResolvedValue({ data: held() });
  show();
  expect(await screen.findByTestId("directory-my-reviews-empty")).toHaveTextContent("You have not left a review.");
  expect(screen.getByTestId("directory-my-reviews")).toHaveTextContent("No ratings or averages are shown in search. Each review is held until a platform admin publishes it.");
  fireEvent.click(screen.getByTestId("directory-review-open-pls_a"));
  const form = screen.getByTestId("directory-review-form-pls_a");
  expect(form).toHaveTextContent(RULES);
  expect(form).toHaveTextContent("Once published it shows your rating, your words and the month you wrote it, never your name or your horse.");
  expect(screen.getByTestId("directory-review-send-pls_a")).toBeDisabled();   // a rating is required
  fireEvent.change(within(form).getByLabelText("Rating, 1 to 5"), { target: { value: "4" } });
  fireEvent.change(within(form).getByLabelText("What you want to say (optional)"), { target: { value: "  Careful with a nervous mare.  " } });
  answers[MINE] = { data: { items: [held()] } };
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${SEARCH}/pls_a/reviews`, { rating: 4, text: "Careful with a nervous mare." }, mockConfig));
  const mine = await screen.findByTestId("directory-my-review-plr_1");
  expect(mine).toHaveTextContent("Avery Equine Vet");
  expect(mine).toHaveTextContent("Waiting to be published");
  expect(mine).toHaveTextContent("Your rating: 4 out of 5 · date:2026-12-06T10:00:00+00:00");
  expect(toast.success).toHaveBeenCalledWith("Review sent. It shows on the listing once a platform admin publishes it.");
  expect(screen.queryByTestId("directory-review-form-pls_a")).toBeNull();
  // One review per person per listing: once yours is there, the button goes and a sentence says why.
  expect(screen.queryByTestId("directory-review-open-pls_a")).toBeNull();
  expect(screen.getByTestId("directory-reviewed-pls_a")).toHaveTextContent("You've reviewed this provider.");
});

test("an empty comment is sent as none", async () => {
  answers[MINE] = { data: { items: [] } };
  api.post.mockResolvedValue({ data: held({ text: null }) });
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  fireEvent.change(screen.getByLabelText("Rating, 1 to 5"), { target: { value: "5" } });
  fireEvent.change(screen.getByLabelText("What you want to say (optional)"), { target: { value: "   " } });
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  await waitFor(() => expect(api.post.mock.calls[0][1]).toEqual({ rating: 5, text: null }));
});

test("the author's reviews show each status in words, a rejected one with its reason, and no score", async () => {
  answers[MINE] = { data: { items: [
    held({ id: "plr_3", listing_id: "pls_c", status: "rejected", decision: { decision: "reject", reason: "Names a member of staff", at: "2026-12-08T10:00:00+00:00" } }),
    held({ id: "plr_2", text: null, rating: 2, listing_id: "pls_gone", status: "published", decision: { decision: "publish", reason: "Meets the rules", at: "x" } }),
    held({ id: "plr_1", listing_id: "pls_b" }),
    // A review from before FF-27-R005 may read superseded beside held.
    held({ id: "plr_0", listing_id: "pls_b", superseded_by: "plr_1", supersedes: null }),
  ] } };
  show();
  const rejected = await screen.findByTestId("directory-my-review-plr_3");
  expect(rejected).toHaveTextContent("Not published");
  expect(screen.getByTestId("directory-my-review-reason-plr_3")).toHaveTextContent("Why it wasn't published: Names a member of staff");
  const published = screen.getByTestId("directory-my-review-plr_2");
  expect(published).toHaveTextContent("A provider listing");
  expect(published).toHaveTextContent("No written comment.");
  expect(published).toHaveTextContent("Published");
  expect(published).not.toHaveTextContent("Meets the rules");             // a publish reason is the admins' record
  expect(screen.getByTestId("directory-my-review-plr_1")).toHaveTextContent("Waiting to be published");
  expect(screen.getByTestId("directory-my-review-plr_0")).toHaveTextContent("Superseded by your later review of this listing.");
  expect(screen.getByTestId("provider-directory-page")).not.toHaveTextContent(/★|☆|average rating|score/i);
  expect(screen.getByTestId("provider-directory-page")).not.toHaveTextContent("founder");
});

test.each([
  ["a status the page doesn't know", held({ status: "appealed" }), "appealed"],   // labelOf: its own word
  ["a rejection with no reason", held({ status: "rejected", decision: { decision: "reject", reason: "  " } }), "Not published"],
])("%s still reads in words, and nothing half-shown", async (_name, row, words) => {
  answers[MINE] = { data: { items: [row] } };
  show();
  expect(await screen.findByTestId("directory-my-review-plr_1")).toHaveTextContent(words);
  expect(screen.queryByTestId("directory-my-review-reason-plr_1")).toBeNull();
});

// --- R005: a listing's published reviews, read only when asked.
test("Read Reviews shows each published review's rating, words and month, and nothing about who wrote it", async () => {
  answers[MINE] = { data: { items: [] } };
  answers[PUBLISHED] = { data: { items: [
    { rating: 5, text: "Came out at 2am", month: "2026-12" },
    { rating: 3, text: null, month: "2026-13" },            // a month that isn't one is left out
    { rating: 6, text: "Off the scale", month: "2026-11" },  // not this route's shape: left out
    { rating: 4, text: "  ", month: null },
  ] } };
  show();
  await screen.findByTestId("directory-my-reviews");
  expect(api.get.mock.calls.filter(([url]) => url === PUBLISHED)).toHaveLength(0);   // not read until asked
  fireEvent.click(screen.getByTestId("directory-published-read-pls_a"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(PUBLISHED, mockConfig));
  const list = await screen.findByText("Published Reviews");
  const shown = list.closest("[data-testid='directory-published-pls_a']");
  expect(within(shown).getByTestId("directory-published-pls_a-0")).toHaveTextContent("Rated 5 out of 5 · December 2026Came out at 2am");
  expect(within(shown).getByTestId("directory-published-pls_a-1")).toHaveTextContent("Rated 3 out of 5No written comment.");
  expect(within(shown).getByTestId("directory-published-pls_a-2")).toHaveTextContent("Rated 4 out of 5No written comment.");
  expect(within(shown).queryByTestId("directory-published-pls_a-3")).toBeNull();
  expect(shown).not.toHaveTextContent("Off the scale");
  expect(shown).not.toHaveTextContent(/u1|plr_|by /);
});

test("a listing with no published review says so", async () => {
  answers[MINE] = { data: { items: [] } };
  answers[PUBLISHED] = { data: { items: [] } };
  show();
  fireEvent.click(await screen.findByTestId("directory-published-read-pls_a"));
  expect(await screen.findByText("No published reviews yet.")).toBeInTheDocument();
});

test("published reviews that fail to load say so, and Try Again reads them again", async () => {
  answers[MINE] = { data: { items: [] } };
  answers[PUBLISHED] = { response: { status: 500, data: {} } };
  show();
  fireEvent.click(await screen.findByTestId("directory-published-read-pls_a"));
  expect(await screen.findByText("The reviews could not be loaded.")).toBeInTheDocument();
  answers[PUBLISHED] = { data: { items: [{ rating: 4, text: "Kind", month: "2026-12" }] } };
  fireEvent.click(screen.getByTestId("directory-published-read-pls_a"));
  expect(await screen.findByText("Kind")).toBeInTheDocument();
  expect(api.get.mock.calls.filter(([url]) => url === PUBLISHED)).toHaveLength(2);
});

test("a listing that search no longer shows says its reviews aren't shown either", async () => {
  answers[MINE] = { data: { items: [] } };
  answers[PUBLISHED] = { response: { status: 404, data: { detail: "Listing not found" } } };
  show();
  fireEvent.click(await screen.findByTestId("directory-published-read-pls_a"));
  expect(await screen.findByTestId("directory-published-pls_a")).toHaveTextContent("This listing isn't shown in search now, so its reviews aren't either.");
  expect(screen.getByTestId("directory-my-reviews")).toBeInTheDocument();   // the other review parts stay
});

test("published reviews meeting the reviews switch turned off take every review part away", async () => {
  answers[MINE] = { data: { items: [] } };
  answers[PUBLISHED] = off;
  show();
  fireEvent.click(await screen.findByTestId("directory-published-read-pls_a"));
  await waitFor(() => expect(screen.queryByTestId("directory-my-reviews")).toBeNull());
  expect(screen.queryByTestId("directory-published-pls_a")).toBeNull();
  expect(screen.queryByTestId("directory-review-open-pls_a")).toBeNull();
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
});

test("a double tap on Read Reviews reads once", async () => {
  answers[MINE] = { data: { items: [] } };
  let finish;
  answers[PUBLISHED] = () => new Promise((resolve) => { finish = resolve; });
  show();
  fireEvent.click(await screen.findByTestId("directory-published-read-pls_a"));
  expect(screen.getByTestId("directory-published-pls_a")).toHaveTextContent("Loading reviews...");
  expect(screen.queryByTestId("directory-published-read-pls_a")).toBeNull();
  await act(async () => finish({ data: { items: [] } }));
  expect(api.get.mock.calls.filter(([url]) => url === PUBLISHED)).toHaveLength(1);
});

test("an answer for someone who has since changed fills no published reviews", async () => {
  answers[MINE] = { data: { items: [] } };
  let finish;
  answers[PUBLISHED] = () => new Promise((resolve) => { finish = resolve; });
  show();
  fireEvent.click(await screen.findByTestId("directory-published-read-pls_a"));
  mockCurrent = false;
  await act(async () => finish({ data: { items: [{ rating: 5, text: "Stale", month: "2026-12" }] } }));
  expect(screen.queryByText("Stale")).toBeNull();
});

test.each([
  [{ status: 422, data: { detail: "rating is a whole number from 1 to 5." } }, "rating is a whole number from 1 to 5."],
  [{ status: 404, data: { detail: "Listing not found" } }, "Listing not found"],
  [{ status: 403, data: { detail: "A provider does not review their own listing." } }, "A provider does not review their own listing."],
  // FF-27-R005: core/provider_directory.py REVIEW_NOT_ELIGIBLE, REVIEW_NOT_ADULT and REVIEW_ALREADY.
  [{ status: 403, data: { detail: "You can review a provider once they've completed a visit with one of your horses, or once you've paid one of their invoices." } },
    "You can review a provider once they've completed a visit with one of your horses, or once you've paid one of their invoices."],
  [{ status: 403, data: { detail: "Only an adult account can leave a review." } }, "Only an adult account can leave a review."],
  [{ status: 409, data: { detail: "You've already reviewed this provider. Each person leaves one review of a listing." } },
    "You've already reviewed this provider. Each person leaves one review of a listing."],
  [{ status: 422, data: { detail: [{ loc: ["body", "text"], msg: "String should have at most 2000 characters", type: "string_too_long" }] } }, "String should have at most 2000 characters"],
  [{ status: 500, data: {} }, "The review could not be saved. Try again."],
])("a refused review shows the server's words and keeps what was typed (%#)", async (response, words) => {
  answers[MINE] = { data: { items: [] } };
  api.post.mockRejectedValue({ response });
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  fireEvent.change(screen.getByLabelText("Rating, 1 to 5"), { target: { value: "3" } });
  fireEvent.change(screen.getByLabelText("What you want to say (optional)"), { target: { value: "Kept" } });
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  expect(await screen.findByTestId("directory-review-notice")).toHaveTextContent(words);
  expect(screen.getByLabelText("What you want to say (optional)")).toHaveValue("Kept");
});

test("a double tap sends one review", async () => {
  answers[MINE] = { data: { items: [] } };
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  fireEvent.change(screen.getByLabelText("Rating, 1 to 5"), { target: { value: "3" } });
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: held() });
  await waitFor(() => expect(screen.queryByTestId("directory-review-form-pls_a")).toBeNull());
});

test("cancelling a review closes the form, sends nothing, and opening it again starts empty", async () => {
  answers[MINE] = { data: { items: [] } };
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  const form = screen.getByTestId("directory-review-form-pls_a");
  fireEvent.change(within(form).getByLabelText("Rating, 1 to 5"), { target: { value: "2" } });
  fireEvent.change(within(form).getByLabelText("What you want to say (optional)"), { target: { value: "Draft words" } });
  fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByTestId("directory-review-form-pls_a")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("directory-review-open-pls_a"));
  expect(screen.getByLabelText("Rating, 1 to 5")).toHaveValue("");
  expect(screen.getByLabelText("What you want to say (optional)")).toHaveValue("");
});

test("a later read of your reviews that fails keeps what was shown, says so, and Try again reads it again", async () => {
  answers[MINE] = { data: { items: [held({ id: "plr_0", listing_id: "pls_other" })] } };
  api.post.mockResolvedValue({ data: held() });
  show();
  await screen.findByTestId("directory-my-review-plr_0");
  fireEvent.click(screen.getByTestId("directory-review-open-pls_a"));
  fireEvent.change(screen.getByLabelText("Rating, 1 to 5"), { target: { value: "4" } });
  answers[MINE] = { response: { status: 500, data: {} } };
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  const failed = await screen.findByTestId("directory-my-reviews-failed");
  expect(failed).toHaveTextContent("Your reviews could not be loaded.");
  expect(screen.getByTestId("directory-my-review-plr_0")).toBeInTheDocument();
  answers[MINE] = { data: { items: [held(), held({ id: "plr_0", listing_id: "pls_other" })] } };
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("directory-my-review-plr_1")).toBeInTheDocument();
  expect(screen.queryByTestId("directory-my-reviews-failed")).toBeNull();
});

test("a later read of your reviews that meets the reviews switch turned off takes every review part away", async () => {
  answers[MINE] = { data: { items: [] } };
  api.post.mockResolvedValue({ data: held() });
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  fireEvent.change(screen.getByLabelText("Rating, 1 to 5"), { target: { value: "4" } });
  answers[MINE] = off;
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  await waitFor(() => expect(screen.queryByTestId("directory-my-reviews")).toBeNull());
  expect(screen.queryByTestId("directory-review-open-pls_a")).toBeNull();
  expect(screen.queryByTestId("directory-my-reviews-failed")).toBeNull();
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
});

test("a review that meets the reviews switch turned off takes every review part away", async () => {
  answers[MINE] = { data: { items: [] } };
  api.post.mockRejectedValue(off);
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  fireEvent.change(screen.getByLabelText("Rating, 1 to 5"), { target: { value: "3" } });
  fireEvent.click(screen.getByTestId("directory-review-send-pls_a"));
  await waitFor(() => expect(screen.queryByTestId("directory-my-reviews")).toBeNull());
  expect(screen.queryByTestId("directory-review-form-pls_a")).toBeNull();
  expect(screen.getByTestId("directory-result-pls_a")).toBeInTheDocument();
});

test("a foreign answer from the reviews route shows no review part", async () => {
  answers[MINE] = { data: "<!doctype html>" };
  show();
  await screen.findByTestId("directory-result-pls_a");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(MINE, mockConfig));
  await settle();
  expect(screen.queryByTestId("directory-my-reviews")).toBeNull();
  expect(screen.queryByTestId("directory-review-open-pls_a")).toBeNull();
});

test("nothing on the page promises that anyone is told", async () => {
  answers[MINE] = { data: { items: [held({ listing_id: "pls_other" })] } };
  answers[PUBLISHED] = { data: { items: [] } };
  show();
  fireEvent.click(await screen.findByTestId("directory-review-open-pls_a"));
  fireEvent.click(screen.getByTestId("directory-published-read-pls_a"));
  await screen.findByText("No published reviews yet.");
  expect(screen.getByTestId("provider-directory-page")).not.toHaveTextContent(/notif|we.ll let|will be told|emailed|published once/i);
});
