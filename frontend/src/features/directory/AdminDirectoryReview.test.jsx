// FF-27-R003, R005, R011: the platform review section, against the shapes /admin/provider-directory/* return
// (routes/provider_directory.py; core/provider_directory.py queue(), decide(), restrict(), lift(), reviews_for(),
// held_reviews(), decide_review()).
// Refusal texts are the server's own (core/provider_directory.py, core/permissions.py, core/privileged_session.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import AdminDirectoryReview from "./AdminDirectoryReview";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
let mockUser = { id: "admin-1", platform_role: "platform_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockConfig = { _expectedUser: "admin-1" };
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
// The hook keeps the callback it is given, so a test can seal the screen as a person, barn or role change does.
let mockOnLock = null;
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: (onLock) => { mockOnLock = onLock; return mockContext; } }));

const QUEUE = "/admin/provider-directory/queue";
const MINE = "/directory/reviews/mine";
const off = { response: { status: 404, data: { detail: "Not found" } } };
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" },
  data: { detail: "Step-up verification required: confirm your authenticator code" } } };
const version = (over = {}) => ({
  id: "plv_3", listing_id: "pls_1", provider_user_id: "p1", number: 3, status: "submitted", submitted_at: "2026-12-05T09:00:00+00:00",
  created_at: "2026-12-04T09:00:00+00:00", updated_at: "2026-12-04T09:00:00+00:00", decision: null,
  fields: { display_name: { value: "Avery Equine Vet", public: true }, phone: { value: "555-0100", public: false }, services: { value: ["Dentistry"], public: true } },
  ...over,
});
const listingDoc = (over = {}) => ({
  id: "pls_1", provider_user_id: "p1", category: "vet", state: "restricted", published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" },
  sort_key: "avery equine vet", withdrawn: false, revision: 7,
  restrictions: [{ state: "active", reason: "License number did not match.", notice: "Your listing names a license we could not match.", by: "admin-1",
    at: "2026-12-06T10:00:00+00:00", prior_state: "listed" }],
  ...over,
});
const held = (over = {}) => ({ id: "plr_1", listing_id: "pls_1", author_user_id: "u9", rating: 4, text: "Careful with a nervous mare.", status: "held",
  superseded_by: null, supersedes: null, created_at: "2026-12-06T10:00:00+00:00",
  note: "Held: review eligibility, moderation and publication rules are the founder's to set.", ...over });
// A held review as the queue carries it while reviews are on (core held_reviews): its listing's name, its author, and
// whether it was checked against a completed visit or a paid invoice when it was sent.
const waiting = (over = {}) => ({ id: "plr_7", listing_id: "pls_1", provider_user_id: "p1", author_user_id: "u9", rating: 5,
  text: "Came out at 2am", status: "held", basis: "completed_visit", created_at: "2026-12-07T10:00:00+00:00", decisions: [],
  listing_name: "Avery Equine Vet", author_name: "Robin Owner", checked: true, ...over });
const HELD_DECISION = "/admin/provider-directory/reviews/plr_7/decision";
const withHeld = (rows = [waiting()]) => { answers[QUEUE] = { data: { items: [version()], held_reviews: rows } }; };
const openHeld = async (id = "plr_7") => { fireEvent.click(await screen.findByTestId(`admin-directory-held-row-${id}`)); return screen.getByTestId(`admin-directory-held-detail-${id}`); };
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
let answers;
const serve = () => api.get.mockImplementation((url) => {
  const answer = answers[url];
  if (typeof answer === "function") return answer();
  return answer instanceof Error || answer?.response ? Promise.reject(answer) : Promise.resolve(answer);
});
const queueReads = () => api.get.mock.calls.filter(([url]) => url === QUEUE).length;
const show = () => render(<AdminDirectoryReview />);
const openRow = async () => { fireEvent.click(await screen.findByTestId("admin-directory-row-plv_3")); return screen.getByTestId("admin-directory-version-plv_3"); };

beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true; mockOnLock = null; mockUser = { id: "admin-1", platform_role: "platform_admin" };
  answers = { [QUEUE]: { data: { items: [version()] } }, [MINE]: { data: { items: [] } } };
  serve();
});

// --- Switched off first.
test("the section stays away while the directory is off, for a refused reader, on a blip or a foreign answer", async () => {
  for (const answer of [
    off,
    { response: { status: 403, data: { detail: "Platform role required: platform_admin, super_admin, support_admin" } } },
    { response: { status: 500, data: {} } },
    new Error("Network Error"),
    { data: "<!doctype html>" },
    { data: { listing: null, versions: [] } },
  ]) {
    answers[QUEUE] = answer;
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(QUEUE, mockConfig));
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
  expect(api.post).not.toHaveBeenCalled();
});

test("an answer for someone who has since changed is dropped", async () => {
  let finish;
  answers[QUEUE] = () => new Promise((resolve) => { finish = resolve; });
  const { container } = show();
  mockCurrent = false;
  finish({ data: { items: [version()] } });
  await settle();
  expect(container).toBeEmptyDOMElement();
});

// --- R003: the queue and the decision.
test("lists waiting versions with what the queue carries, and each field's public or private flag", async () => {
  show();
  const row = await screen.findByTestId("admin-directory-row-plv_3");
  expect(row).toHaveTextContent("Avery Equine Vet · version 3");
  expect(row).toHaveTextContent("Provider account p1 · listing pls_1");
  expect(row).toHaveTextContent("Waiting for review since date:2026-12-05T09:00:00+00:00");
  const detail = await openRow();
  expect(detail).toHaveTextContent("Phone: 555-0100 (private: never shown in search)");
  expect(detail).toHaveTextContent("Services: Dentistry (public: shown in search once published)");
  expect(screen.getByTestId("admin-directory")).toHaveTextContent("Nobody is notified.");
});

test("an empty queue says so in words", async () => {
  answers[QUEUE] = { data: { items: [] } };
  show();
  expect(await screen.findByTestId("admin-directory-empty")).toHaveTextContent("No version is waiting for review.");
});

test.each([
  ["publish", "Published: search shows this version's public fields. Nobody is notified; the provider sees it on their listing card."],
  ["reject", "Rejected. Nothing in search changed. Nobody is notified; the provider sees your reason on their listing card."],
])("a decider can %s with a reason; the queue is read again", async (decision, words) => {
  api.post.mockResolvedValue({ data: version({ status: decision === "publish" ? "published" : "rejected" }) });
  show();
  await openRow();
  const save = screen.getByTestId("admin-directory-decision-save");
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByTestId(`admin-directory-choose-${decision}`));
  expect(save).toBeDisabled();   // a reason is required
  fill("Reason (the provider sees this)", "  Matches the license on file.  ");
  answers[QUEUE] = { data: { items: [] } };
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-directory/versions/plv_3/decision",
    { decision, reason: "Matches the license on file." }, mockConfig));
  expect(await screen.findByTestId("admin-directory-empty")).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith(words);
});

test("a step-up refusal keeps the decision and reason and says what to do", async () => {
  api.post.mockRejectedValueOnce(stepUp);
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-reject"));
  fill("Reason (the provider sees this)", "The phone number is not a business line.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(
    "Enter your authenticator code in the box that opened, then press Save again. Nothing was saved yet.");
  expect(screen.getByLabelText("Reason (the provider sees this)")).toHaveValue("The phone number is not a business line.");
  expect(queueReads()).toBe(1);
});

// core/provider_directory.decide: these two refusals leave the version submitted (the first is raised inside the
// publish transaction, which then writes nothing; the second before any write), so the queue read again still lists
// it. "Only a submitted version is decided." and "Version not found." mean it has left the queue: see the test of a
// queue read again that no longer holds the version, below.
test.each([
  [409, "The listing is restricted, withdrawn, or changed meanwhile; reload it."],
  [409, "The provider's account is not a current provider account."],
])("a decision refused while its version stays submitted (%i %s) reads the queue again, and keeps the answer while the version is still listed", async (status, detail) => {
  api.post.mockRejectedValueOnce({ response: { status, data: { detail } } });
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-publish"));
  fill("Reason (the provider sees this)", "Fine.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(`${detail} The queue was read again.`);
  await waitFor(() => expect(queueReads()).toBe(2));
  expect(screen.getByLabelText("Reason (the provider sees this)")).toHaveValue("Fine.");
});

test.each([
  [{ status: 403, data: { detail: "A reviewer does not decide their own listing." } }, "A reviewer does not decide their own listing."],
  [{ status: 403, data: { detail: "Platform role required: platform_admin, super_admin" } }, "Platform role required: platform_admin, super_admin"],
  [{ status: 422, data: { detail: "Record the reason for the decision." } }, "Record the reason for the decision."],
  [{ status: 422, data: { detail: [{ loc: ["body", "reason"], msg: "String should have at most 1000 characters", type: "string_too_long" }] } }, "String should have at most 1000 characters"],
  [{ status: 500, data: {} }, "The decision could not be saved."],
])("any other refused decision shows the server's words and keeps what was typed (%#)", async (response, words) => {
  api.post.mockRejectedValueOnce({ response });
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-reject"));
  fill("Reason (the provider sees this)", "Kept");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(words);
  expect(screen.getByLabelText("Reason (the provider sees this)")).toHaveValue("Kept");
});

test("a double tap decides once", async () => {
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-reject"));
  fill("Reason (the provider sees this)", "No.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: version({ status: "rejected" }) });
  await waitFor(() => expect(queueReads()).toBe(2));
});

test("a decision that meets the switch turned off says the directory is off, in place of the section", async () => {
  api.post.mockRejectedValueOnce(off);
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-reject"));
  fill("Reason (the provider sees this)", "No.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(await screen.findByTestId("admin-directory-off")).toHaveTextContent(
    "The provider directory is switched off in this environment. Nothing was saved.");
  expect(screen.queryByTestId("admin-directory-row-plv_3")).toBeNull();
  expect(screen.queryByTestId("admin-directory-listing-tools")).toBeNull();
});

test.each([[409, "Only a submitted version is decided."], [404, "Version not found."]])(
  "a refused decision (%i) keeps its words when the queue read again no longer holds the version", async (status, detail) => {
    api.post.mockRejectedValueOnce({ response: { status, data: { detail } } });
    show();
    await openRow();
    fireEvent.click(screen.getByTestId("admin-directory-choose-publish"));
    fill("Reason (the provider sees this)", "Fine.");
    answers[QUEUE] = { data: { items: [] } };
    fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
    expect(await screen.findByTestId("admin-directory-empty")).toBeInTheDocument();
    expect(queueReads()).toBe(2);
    expect(screen.queryByTestId("admin-directory-row-plv_3")).toBeNull();
    expect(screen.getByTestId("admin-directory-decision-notice")).toHaveTextContent(`${detail} The queue was read again.`);
  });

// Nothing in the application removes a listing row (core/provider_directory), so decide()'s "Listing not found." is
// not reached in use. Only its words are checked here: whether the version would still be listed is not asserted.
test("a decision refused 404 \"Listing not found.\" shows the server's sentence and reads the queue again", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Listing not found." } } });
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-publish"));
  fill("Reason (the provider sees this)", "Fine.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent("Listing not found. The queue was read again.");
  await waitFor(() => expect(queueReads()).toBe(2));
});

test("a reviewer's own listing offers no decision", async () => {
  answers[QUEUE] = { data: { items: [version({ provider_user_id: "admin-1" })] } };
  show();
  await openRow();
  expect(screen.getByTestId("admin-directory-own")).toHaveTextContent("This is your own listing. Another platform admin or a super admin decides it.");
  expect(screen.queryByTestId("admin-directory-decision")).toBeNull();
});

test("a support admin reads the queue and reviews but is offered no decision, restriction or lift (Q24-1)", async () => {
  mockUser = { id: "support-1", platform_role: "support_admin" };
  answers["/admin/provider-directory/listings/pls_1/reviews"] = { data: { items: [held()] } };
  show();
  const note = await screen.findByTestId("admin-directory-read-only");
  await waitFor(() => expect(note).toHaveTextContent(
    "You can read the queue and reviews. Only a platform admin or a super admin publishes, rejects, restricts or lifts, and never on their own listing or their own review."));
  await openRow();
  expect(screen.queryByTestId("admin-directory-decision")).toBeNull();
  fireEvent.click(screen.getByTestId("admin-directory-use-listing-plv_3"));
  expect(screen.queryByTestId("admin-directory-tool-restrict")).toBeNull();
  expect(screen.queryByTestId("admin-directory-tool-lift")).toBeNull();
  fireEvent.click(await screen.findByTestId("admin-directory-tool-reviews"));
  expect(await screen.findByTestId("admin-directory-review-plr_1")).toBeInTheDocument();
});

test("reviews are offered only after a reviews route has answered: with reviews off, no button and no mention", async () => {
  answers[MINE] = off;
  mockUser = { id: "support-1", platform_role: "support_admin" };
  show();
  const note = await screen.findByTestId("admin-directory-read-only");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(MINE, mockConfig));
  await settle();
  expect(note).toHaveTextContent("You can read the queue. Only a platform admin or a super admin publishes");
  expect(note).not.toHaveTextContent(/review/i);
  expect(screen.queryByTestId("admin-directory-held")).toBeNull();
  fireEvent.change(screen.getByLabelText("Listing id"), { target: { value: "pls_1" } });
  expect(screen.queryByTestId("admin-directory-tool-reviews")).toBeNull();
});

test.each([
  ["a blip", { response: { status: 500, data: {} } }],
  ["a foreign answer", { data: "<!doctype html>" }],
])("reviews stay away after %s on the reviews route", async (_name, answer) => {
  answers[MINE] = answer;
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(MINE, mockConfig));
  await settle();
  expect(screen.queryByTestId("admin-directory-tool-reviews")).toBeNull();
});

// --- Sealed by a person, barn or role change, then shown again afresh.
test("when the screen is sealed the section goes, and a role change shows it again, read afresh", async () => {
  const { rerender } = show();
  await screen.findByTestId("admin-directory-row-plv_3");
  act(() => mockOnLock());
  expect(screen.queryByTestId("admin-directory")).toBeNull();
  mockUser = { id: "admin-1", platform_role: "super_admin" };
  rerender(<AdminDirectoryReview />);
  expect(await screen.findByTestId("admin-directory-row-plv_3")).toBeInTheDocument();
  expect(queueReads()).toBe(2);
});

test("a person or barn change also reads afresh; the same person re-rendering does not", async () => {
  const { rerender } = show();
  await screen.findByTestId("admin-directory-row-plv_3");
  rerender(<AdminDirectoryReview />);
  await settle();
  expect(queueReads()).toBe(1);
  mockUser = { id: "admin-1", platform_role: "platform_admin", primary_barn_id: "barn-2" };
  rerender(<AdminDirectoryReview />);
  await waitFor(() => expect(queueReads()).toBe(2));
  mockUser = { id: "admin-2", platform_role: "platform_admin", primary_barn_id: "barn-2" };
  rerender(<AdminDirectoryReview />);
  await waitFor(() => expect(queueReads()).toBe(3));
});

// --- R011: restrict and lift with exactly the fields the routes take.
test("the listing tools say where a listing id comes from, true of the queue and search", async () => {
  show();
  expect(await screen.findByTestId("admin-directory-where-ids")).toHaveTextContent(
    "There is no list of every listing here. Each row in the queue above shows its listing id, but the queue holds only versions waiting for review, and a restricted listing is not in search, so no screen finds it again. To lift a restriction later you need its listing id: keep the one shown when you restrict it.");
});
test("restricting sends the reason and the notice, and shows the listing's state and restriction in words", async () => {
  api.post.mockResolvedValue({ data: listingDoc() });
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-use-listing-plv_3"));
  expect(screen.getByLabelText("Listing id")).toHaveValue("pls_1");
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  const form = screen.getByTestId("admin-directory-restrict-form");
  expect(form).toHaveTextContent("The provider sees your notice on their listing card, not your reason. Nobody is notified. The provider can appeal once, in writing, and another platform admin decides the appeal.");
  const save = screen.getByTestId("admin-directory-tool-save");
  fill("Reason (the provider doesn't see this)", "License number did not match.");
  expect(save).toBeDisabled();   // the notice is required too
  fill("Notice (the provider sees this on their listing card)", "Your listing names a license we could not match.");
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-directory/listings/pls_1/restrict",
    { reason: "License number did not match.", notice: "Your listing names a license we could not match." }, mockConfig));
  const result = await screen.findByTestId("admin-directory-listing-result");
  expect(result).toHaveTextContent("Listing pls_1 (Vet): Restricted: hidden from search");
  expect(screen.getByTestId("admin-directory-restriction-0")).toHaveTextContent(
    "In force since date:2026-12-06T10:00:00+00:00 · reason: License number did not match. · notice: Your listing names a license we could not match.");
  expect(result).not.toHaveTextContent(/appeal|founder/i);
  expect(screen.getByTestId("admin-directory-keep-id")).toHaveTextContent(
    "Keep this listing id, pls_1: no screen lists restricted listings, and you need it to lift the restriction.");
  expect(result).not.toHaveTextContent("withdrawn");
  expect(toast.success).toHaveBeenCalledWith("Restricted: the listing is out of search. Nobody is notified; the provider sees your notice on their listing card.");
});

test("a restricted listing the provider or the platform withdrew says so beside its state", async () => {
  api.post.mockResolvedValue({ data: listingDoc({ withdrawn: true }) });
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  fill("Reason (the provider doesn't see this)", "Why");
  fill("Notice (the provider sees this on their listing card)", "What they see");
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  expect(await screen.findByTestId("admin-directory-listing-result")).toHaveTextContent(
    "Listing pls_1 (Vet): Restricted: hidden from search; withdrawn by the provider or the platform");
});

test.each(["restrict", "lift"])("a %s that meets the switch turned off says the directory is off", async (action) => {
  api.post.mockRejectedValueOnce(off);
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId(`admin-directory-tool-${action}`));
  if (action === "restrict") {
    fill("Reason (the provider doesn't see this)", "Why");
    fill("Notice (the provider sees this on their listing card)", "What they see");
  } else {
    fill("Why the restriction is lifted (the provider doesn't see this)", "Why");
  }
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  expect(await screen.findByTestId("admin-directory-off")).toHaveTextContent(
    "The provider directory is switched off in this environment. Nothing was saved.");
  expect(screen.queryByTestId("admin-directory-listing-tools")).toBeNull();
  expect(queueReads()).toBe(1);
});

test("lifting sends only the reason and shows where the listing went back to", async () => {
  api.post.mockResolvedValue({ data: listingDoc({ state: "listed", restrictions: [{ ...listingDoc().restrictions[0], state: "lifted",
    lifted_at: "2026-12-07T10:00:00+00:00", lifted_by: "admin-1", lift_reason: "Matched on a second look." }] }) });
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: " pls_1 " } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-lift"));
  expect(screen.getByTestId("admin-directory-lift-form")).toHaveTextContent(
    "It returns to search only if it has a published version and the provider has not withdrawn it.");
  fill("Why the restriction is lifted (the provider doesn't see this)", "Matched on a second look.");
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/provider-directory/listings/pls_1/lift",
    { reason: "Matched on a second look." }, mockConfig));
  expect(await screen.findByTestId("admin-directory-listing-result")).toHaveTextContent("Listing pls_1 (Vet): In search");
  expect(screen.queryByTestId("admin-directory-keep-id")).toBeNull();
  expect(screen.getByTestId("admin-directory-restriction-0")).toHaveTextContent("Lifted");
  expect(screen.getByTestId("admin-directory-restriction-0")).toHaveTextContent("lifted date:2026-12-07T10:00:00+00:00: Matched on a second look.");
  expect(toast.success).toHaveBeenCalledWith("Restriction lifted. Nobody is notified.");
});

test("a step-up refusal on restrict keeps both texts and names the button to press again", async () => {
  api.post.mockRejectedValueOnce(stepUp);
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  fill("Reason (the provider doesn't see this)", "Why");
  fill("Notice (the provider sees this on their listing card)", "What they see");
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  expect(await screen.findByTestId("admin-directory-tool-notice")).toHaveTextContent("then press Restrict again. Nothing was saved yet.");
  expect(screen.getByLabelText("Reason (the provider doesn't see this)")).toHaveValue("Why");
  expect(screen.getByLabelText("Notice (the provider sees this on their listing card)")).toHaveValue("What they see");
});

test.each([
  ["restrict", "The listing is already restricted."],
  ["restrict", "The listing changed. Reload it and try again."],
  ["lift", "The listing is not restricted."],
  ["lift", "The listing's restriction record cannot be read; it needs operator attention."],
])("a %s refused with 409 (%s) shows the server's words, clears the form and reads the queue again", async (action, detail) => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId(`admin-directory-tool-${action}`));
  if (action === "restrict") {
    fill("Reason (the provider doesn't see this)", "Why");
    fill("Notice (the provider sees this on their listing card)", "What they see");
  } else {
    fill("Why the restriction is lifted (the provider doesn't see this)", "Why");
  }
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  expect(await screen.findByTestId("admin-directory-tool-notice")).toHaveTextContent(`${detail} Nothing was changed; the queue was read again.`);
  await waitFor(() => expect(queueReads()).toBe(2));
  expect(screen.queryByTestId(`admin-directory-${action}-form`)).toBeNull();
});

test.each([
  ["restrict", { status: 403, data: { detail: "A reviewer does not restrict their own listing." } }, "A reviewer does not restrict their own listing."],
  ["restrict", { status: 404, data: { detail: "Listing not found" } }, "Listing not found"],
  ["restrict", { status: 422, data: { detail: "A restriction records its reason and the notice the provider sees." } }, "A restriction records its reason and the notice the provider sees."],
  ["lift", { status: 403, data: { detail: "A reviewer does not lift a restriction on their own listing." } }, "A reviewer does not lift a restriction on their own listing."],
  ["lift", { status: 422, data: { detail: "Record why the restriction is lifted." } }, "Record why the restriction is lifted."],
  ["lift", { status: 500, data: {} }, "The restriction could not be lifted."],
])("any other refused %s shows the server's words and keeps what was typed (%#)", async (action, response, words) => {
  api.post.mockRejectedValueOnce({ response });
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId(`admin-directory-tool-${action}`));
  const reasonLabel = action === "restrict" ? "Reason (the provider doesn't see this)" : "Why the restriction is lifted (the provider doesn't see this)";
  fill(reasonLabel, "Kept");
  if (action === "restrict") fill("Notice (the provider sees this on their listing card)", "Also kept");
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  expect(await screen.findByTestId("admin-directory-tool-notice")).toHaveTextContent(words);
  expect(screen.getByLabelText(reasonLabel)).toHaveValue("Kept");
  expect(queueReads()).toBe(1);
});

test("a double tap restricts once", async () => {
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  fill("Reason (the provider doesn't see this)", "Why");
  fill("Notice (the provider sees this on their listing card)", "What they see");
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: listingDoc() });
  expect(await screen.findByTestId("admin-directory-listing-result")).toBeInTheDocument();
});

// --- R005: every review of one listing, with where each stands; no score.
test("reads a listing's reviews with each status in words and no score", async () => {
  answers["/admin/provider-directory/listings/pls_1/reviews"] = { data: { items: [
    held({ id: "plr_2", supersedes: "plr_1", text: null, rating: 2 }),
    held({ id: "plr_1", superseded_by: "plr_2" }),
  ] } };
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(await screen.findByTestId("admin-directory-tool-reviews"));
  const newer = await screen.findByTestId("admin-directory-review-plr_2");
  expect(api.get).toHaveBeenCalledWith("/admin/provider-directory/listings/pls_1/reviews", mockConfig);
  expect(newer).toHaveTextContent("Waiting to be published · rating 2 of 5 · author account u9 · date:2026-12-06T10:00:00+00:00");
  expect(newer).toHaveTextContent("No written comment.");
  expect(screen.getByTestId("admin-directory-review-plr_1")).toHaveTextContent("Superseded by a later review from the same author.");
  expect(screen.getByTestId("admin-directory-reviews")).toHaveTextContent("Every review of listing pls_1, newest first, with where each stands. Only a published one shows on the listing.");
  expect(screen.getByTestId("admin-directory-reviews")).not.toHaveTextContent(/average|★|score|founder/i);
});

test.each([
  [{ data: { items: [] } }, "admin-directory-reviews-empty", "No reviews of this listing."],
  [off, "admin-directory-tool-notice", "Reviews aren't switched on in this environment."],
  [{ response: { status: 403, data: { detail: "A reviewer does not read reviews of their own listing." } } }, "admin-directory-tool-notice", "A reviewer does not read reviews of their own listing."],
  [{ response: { status: 404, data: { detail: "Listing not found" } } }, "admin-directory-tool-notice", "Listing not found"],
  [{ data: "<!doctype html>" }, "admin-directory-tool-notice", "The reviews could not be read."],
])("a listing's reviews: each answer reads in words (%#)", async (answer, testid, words) => {
  answers["/admin/provider-directory/listings/pls_1/reviews"] = answer;
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(await screen.findByTestId("admin-directory-tool-reviews"));
  expect(await screen.findByTestId(testid)).toHaveTextContent(words);
  expect(screen.getByTestId("admin-directory")).toBeInTheDocument();   // a reviews answer never hides the section
});

test("a listing's reviews meeting 404 while the queue still answers: only reviews are off, and the button goes", async () => {
  answers["/admin/provider-directory/listings/pls_1/reviews"] = off;
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(await screen.findByTestId("admin-directory-tool-reviews"));
  expect(await screen.findByTestId("admin-directory-tool-notice")).toHaveTextContent("Reviews aren't switched on in this environment.");
  expect(queueReads()).toBe(2);
  expect(screen.queryByTestId("admin-directory-tool-reviews")).toBeNull();
});

test("a listing's reviews meeting 404 because the directory itself went off say the directory is off", async () => {
  answers["/admin/provider-directory/listings/pls_1/reviews"] = off;
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  const button = await screen.findByTestId("admin-directory-tool-reviews");
  answers[QUEUE] = off;
  fireEvent.click(button);
  expect(await screen.findByTestId("admin-directory-off")).toHaveTextContent("The provider directory is switched off in this environment.");
  expect(screen.queryByText(/Reviews aren't switched on/)).toBeNull();
});

// --- R005: held reviews from the queue, published or rejected with a reason.
test("held reviews show oldest first with their listing, rating, author and why they could be sent", async () => {
  withHeld([waiting(), waiting({ id: "plr_8", basis: "paid_invoice", text: null, rating: 2, author_name: null }), "junk", { rating: 3 }]);
  show();
  const block = await screen.findByTestId("admin-directory-held");
  expect(block).toHaveTextContent("Held Reviews");
  expect(block).toHaveTextContent("Only moderators see who wrote a review. Nobody is notified.");
  expect(screen.getByTestId("admin-directory-held-row-plr_7")).toHaveTextContent(
    "Avery Equine Vet · rating 5 of 5 · date:2026-12-07T10:00:00+00:00Written by Robin Owner (account u9), after a completed visit");
  expect(screen.getByTestId("admin-directory-held-row-plr_8")).toHaveTextContent("Written by Unknown (account u9), after a paid invoice");
  expect(block.querySelectorAll("[data-testid^='admin-directory-held-row-']")).toHaveLength(2);   // shapes it can't read are left out
  const detail = await openHeld("plr_8");
  expect(detail).toHaveTextContent("No written comment.");
});

test("no held review, or reviews switched off, read as such", async () => {
  withHeld([]);
  const { unmount } = show();
  expect(await screen.findByTestId("admin-directory-held-empty")).toHaveTextContent("No review is waiting for a decision.");
  unmount();
  answers[QUEUE] = { data: { items: [version()] } };   // reviews off: the queue carries no held reviews
  show();
  await screen.findByTestId("admin-directory-row-plv_3");
  expect(screen.queryByTestId("admin-directory-held")).toBeNull();
});

test.each([
  ["publish", "Published: the listing shows this review's rating, words and month. Nobody is notified."],
  ["reject", "Rejected: the review isn't shown. Nobody is notified; the writer sees your reason with their review."],
])("a decider %ss a held review with a reason, and the queue is read again", async (decision, words) => {
  withHeld();
  api.post.mockResolvedValue({ data: { ...waiting(), status: decision === "publish" ? "published" : "rejected" } });
  show();
  const detail = await openHeld();
  expect(detail).toHaveTextContent("Came out at 2am");
  const save = screen.getByTestId("admin-directory-held-save");
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByTestId(`admin-directory-held-${decision}`));
  expect(save).toBeDisabled();                                   // a reason is required for either
  fill("Reason (kept with the decision; the writer sees it)", "   ");
  expect(save).toBeDisabled();
  fill("Reason (kept with the decision; the writer sees it)", "  Meets the review rules  ");
  answers[QUEUE] = { data: { items: [version()], held_reviews: [] } };
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(HELD_DECISION, { decision, reason: "Meets the review rules" }, mockConfig));
  expect(await screen.findByTestId("admin-directory-held-empty")).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith(words);
  expect(queueReads()).toBe(2);
});

test("a review left before the rule offers only Reject, and says why", async () => {
  withHeld([waiting({ checked: false, basis: undefined })]);
  show();
  await openHeld();
  expect(screen.getByTestId("admin-directory-held-unchecked-plr_7")).toHaveTextContent(
    "Left before a review needed a completed visit or a paid invoice, so it can't be published. You can reject it.");
  expect(screen.queryByTestId("admin-directory-held-publish")).toBeNull();
  expect(screen.getByTestId("admin-directory-held-reject")).toBeInTheDocument();
  expect(screen.getByTestId("admin-directory-held-row-plr_7")).not.toHaveTextContent(/after a/);
});

test("a support admin reads held reviews and their authors, and is offered no decision", async () => {
  mockUser = { id: "support-1", platform_role: "support_admin" };
  withHeld();
  show();
  await openHeld();
  expect(screen.getByTestId("admin-directory-held-row-plr_7")).toHaveTextContent("Written by Robin Owner");
  expect(screen.queryByTestId("admin-directory-held-form-plr_7")).toBeNull();
});

test("a decision that needs step-up says so, keeps what was typed, and reads nothing again", async () => {
  withHeld();
  api.post.mockRejectedValue(stepUp);
  show();
  await openHeld();
  fireEvent.click(screen.getByTestId("admin-directory-held-publish"));
  fill("Reason (kept with the decision; the writer sees it)", "Fine");
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  expect(await screen.findByTestId("admin-directory-held-notice")).toHaveTextContent(
    "Enter your authenticator code in the box that opened, then press Save again. Nothing was saved yet.");
  expect(screen.getByLabelText("Reason (kept with the decision; the writer sees it)")).toHaveValue("Fine");
  expect(queueReads()).toBe(1);
});

test.each([
  ["decided", { status: 409, data: { detail: "Only a held review is decided." } }, "Only a held review is decided. The queue was read again."],
  ["unchecked", { status: 409, data: { detail: "This review was left before a review needed a completed visit or a paid invoice, so it can't be published." } },
    "This review was left before a review needed a completed visit or a paid invoice, so it can't be published. The queue was read again."],
  ["gone", { status: 404, data: { detail: "Review not found." } }, "Review not found. The queue was read again."],
])("%s: a decision on a review that changed reads the queue again and says so", async (_label, response, words) => {
  withHeld();
  api.post.mockRejectedValue({ response });
  show();
  await openHeld();
  fireEvent.click(screen.getByTestId("admin-directory-held-reject"));
  fill("Reason (kept with the decision; the writer sees it)", "No");
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  expect(await screen.findByTestId("admin-directory-held-notice")).toHaveTextContent(words);
  expect(queueReads()).toBe(2);
});

test.each([
  ["A reviewer does not decide reviews of their own listing."],
  ["A reviewer does not decide their own review."],
  ["Platform role required: platform_admin, super_admin"],
])("a refused decision shows the server's words: %s", async (detail) => {
  withHeld();
  api.post.mockRejectedValue({ response: { status: 403, data: { detail } } });
  show();
  await openHeld();
  fireEvent.click(screen.getByTestId("admin-directory-held-reject"));
  fill("Reason (kept with the decision; the writer sees it)", "No");
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  expect(await screen.findByTestId("admin-directory-held-notice")).toHaveTextContent(detail);
  expect(queueReads()).toBe(1);
});

test("a decision meeting the reviews switch turned off takes held reviews away and says so", async () => {
  withHeld();
  api.post.mockRejectedValue(off);
  show();
  await openHeld();
  fireEvent.click(screen.getByTestId("admin-directory-held-reject"));
  fill("Reason (kept with the decision; the writer sees it)", "No");
  answers[QUEUE] = { data: { items: [version()] } };
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  await waitFor(() => expect(screen.queryByTestId("admin-directory-held")).toBeNull());
  expect(toast.error).toHaveBeenCalledWith("Reviews aren't switched on in this environment. Nothing was saved.");
  expect(screen.getByTestId("admin-directory-row-plv_3")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-directory-off")).toBeNull();
});

test("a decision meeting the directory switched off says the directory is off", async () => {
  withHeld();
  api.post.mockRejectedValue(off);
  show();
  await openHeld();
  fireEvent.click(screen.getByTestId("admin-directory-held-reject"));
  fill("Reason (kept with the decision; the writer sees it)", "No");
  answers[QUEUE] = off;
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  expect(await screen.findByTestId("admin-directory-off")).toHaveTextContent("The provider directory is switched off in this environment.");
  expect(toast.error).not.toHaveBeenCalled();
});

test("a double tap saves one held-review decision", async () => {
  withHeld();
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  await openHeld();
  fireEvent.click(screen.getByTestId("admin-directory-held-publish"));
  fill("Reason (kept with the decision; the writer sees it)", "Fine");
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  fireEvent.click(screen.getByTestId("admin-directory-held-save"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("admin-directory-held-save")).toHaveTextContent("Saving...");
  await act(async () => finish({ data: waiting({ status: "published" }) }));
});

test("a later queue read that fails says so and keeps the section", async () => {
  api.post.mockResolvedValue({ data: version({ status: "rejected" }) });
  show();
  await openRow();
  fireEvent.click(screen.getByTestId("admin-directory-choose-reject"));
  fill("Reason (the provider sees this)", "No.");
  answers[QUEUE] = { response: { status: 500, data: {} } };
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  expect(await screen.findByTestId("admin-directory-failed")).toHaveTextContent("The queue could not be loaded.");
});
