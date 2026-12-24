// FF-27-R011: appeals in the platform review section, against the shapes the routes return
// (routes/provider_directory.py review_queue's `appeals` and appeal_decision; core/provider_directory.py
// waiting_appeals() and decide_appeal()). Refusal texts are the server's own.
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import AdminDirectoryReview from "./AdminDirectoryReview";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
let mockUser = { id: "admin-2", platform_role: "platform_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockConfig = { _expectedUser: "admin-2" };
const mockContext = { capture: () => () => true, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const QUEUE = "/admin/provider-directory/queue";
const MINE = "/directory/reviews/mine";
const DECISION = (id) => `/admin/provider-directory/appeals/${id}/decision`;
const off = { response: { status: 404, data: { detail: "Not found" } } };
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" },
  data: { detail: "Step-up verification required: confirm your authenticator code" } } };
// Appeals as the queue carries them (core waiting_appeals): what was appealed, its first decision, and the appeal.
const restrictionAppeal = (over = {}) => ({ id: "pda_1", kind: "restriction", listing_id: "pls_1", appellant_user_id: "p1",
  text: "My licence was renewed on 1 December.", sent_at: "2026-12-08T09:00:00+00:00", status: "waiting",
  listing_name: "Avery Equine Vet", appellant_name: "Avery Vet",
  first: { at: "2026-12-06T10:00:00+00:00", reason: "License number did not match.", notice: "Your listing names a license we could not match." },
  ...over });
const reviewAppeal = (over = {}) => ({ id: "pda_2", kind: "review", listing_id: "pls_1", appellant_user_id: "u9",
  text: "The visit did happen; the invoice is in my account.", sent_at: "2026-12-09T09:00:00+00:00", status: "waiting",
  listing_name: "Avery Equine Vet", appellant_name: "Robin Owner", first: { at: "2026-12-07T10:00:00+00:00", reason: "Names a person" },
  review: { rating: 2, text: "Late twice", month: "2026-12" }, ...over });
let answers;
const serve = () => api.get.mockImplementation((url) => {
  const answer = answers[url];
  if (typeof answer === "function") return answer();
  return answer?.response ? Promise.reject(answer) : Promise.resolve(answer);
});
const withAppeals = (rows) => { answers[QUEUE] = { data: { items: [], appeals: rows } }; };
const queueReads = () => api.get.mock.calls.filter(([url]) => url === QUEUE).length;
const show = () => render(<AdminDirectoryReview />);
const openAppeal = async (id) => { fireEvent.click(await screen.findByTestId(`admin-directory-appeal-row-${id}`)); return screen.getByTestId(`admin-directory-appeal-detail-${id}`); };
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks(); mockUser = { id: "admin-2", platform_role: "platform_admin" };
  answers = { [QUEUE]: { data: { items: [], appeals: [restrictionAppeal(), reviewAppeal()] } }, [MINE]: { data: { items: [] } } };
  serve();
});

test("appeals come with the queue: each shows what was appealed, its first decision and the appeal", async () => {
  show();
  const block = await screen.findByTestId("admin-directory-appeals");
  expect(within(block).getByRole("heading", { name: "Appeals" })).toBeInTheDocument();
  expect(screen.getByTestId("admin-directory-appeal-row-pda_1")).toHaveTextContent(
    "Avery Equine Vet · appeal of a restriction · sent date:2026-12-08T09:00:00+00:00Sent by Avery Vet (account p1) · listing pls_1");
  const restriction = await openAppeal("pda_1");
  expect(within(restriction).getByTestId("admin-directory-appeal-first-pda_1")).toHaveTextContent(
    "Restricted date:2026-12-06T10:00:00+00:00. Reason: License number did not match.Notice the provider saw: Your listing names a license we could not match.");
  expect(restriction).toHaveTextContent("The appeal:My licence was renewed on 1 December.");
  const review = await openAppeal("pda_2");
  expect(screen.getByTestId("admin-directory-appeal-row-pda_2")).toHaveTextContent("appeal of a review that wasn't published");
  expect(within(review).getByTestId("admin-directory-appeal-first-pda_2")).toHaveTextContent(
    "The review: rating 2 of 5 · December 2026Late twiceNot published date:2026-12-07T10:00:00+00:00. Reason: Names a person");
  expect(review).toHaveTextContent("The appeal:The visit did happen; the invoice is in my account.");
});

test("a server without appeals shows no Appeals block", async () => {
  answers[QUEUE] = { data: { items: [] } };
  show();
  expect(await screen.findByTestId("admin-directory-empty")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-directory-appeals")).toBeNull();
});

test("with no appeal waiting the block says so", async () => {
  withAppeals([]);
  show();
  expect(await screen.findByTestId("admin-directory-appeals-empty")).toHaveTextContent("No appeal is waiting for a decision.");
});

test("rows of a kind this screen doesn't know, or with no id, are left out", async () => {
  withAppeals([{ id: "pda_9", kind: "listing_version", text: "x" }, { kind: "restriction", text: "no id" }, restrictionAppeal(), null]);
  show();
  await screen.findByTestId("admin-directory-appeal-pda_1");
  expect(screen.getByTestId("admin-directory-appeals").querySelectorAll("[data-testid^='admin-directory-appeal-row-']")).toHaveLength(1);
});

test.each([
  ["restriction", "pda_1", ["Keep Restriction", "Lift Restriction"], "provider"],
  ["review", "pda_2", ["Keep Unpublished", "Publish Review"], "writer"],
])("%s: the outcomes are named for what was appealed, and the reason says who sees it", async (kind, id, labels, who) => {
  show();
  const detail = await openAppeal(id);
  const form = within(detail).getByTestId(`admin-directory-appeal-form-${id}`);
  expect(within(form).getAllByRole("button").map((button) => button.textContent)).toEqual([...labels, "Save"]);
  expect(within(form).getByLabelText(`Reason (kept with the decision; the ${who} sees it)`)).toBeInTheDocument();
});

test("lifting a restriction on appeal sends the outcome and the reason, says what happened, and reads the queue again", async () => {
  api.post.mockResolvedValue({ data: { ...restrictionAppeal(), status: "overturned" } });
  show();
  await openAppeal("pda_1");
  const save = screen.getByTestId("admin-directory-appeal-save");
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Lift Restriction" }));
  expect(save).toBeDisabled();   // a reason is needed too
  fill("Reason (kept with the decision; the provider sees it)", "  The renewal is on file.  ");
  const before = queueReads();
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(DECISION("pda_1"), { outcome: "overturn", reason: "The renewal is on file." }, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(
    "Lifted: the listing is back to its state before the restriction. Nobody is notified; the provider sees your reason on their listing card."));
  await waitFor(() => expect(queueReads()).toBe(before + 1));
});

test("keeping a review unpublished on appeal says so", async () => {
  api.post.mockResolvedValue({ data: { ...reviewAppeal(), status: "upheld" } });
  show();
  await openAppeal("pda_2");
  fireEvent.click(screen.getByRole("button", { name: "Keep Unpublished" }));
  fill("Reason (kept with the decision; the writer sees it)", "It still names a person.");
  fireEvent.click(screen.getByTestId("admin-directory-appeal-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(DECISION("pda_2"), { outcome: "uphold", reason: "It still names a person." }, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(
    "Kept: the review stays unpublished. Nobody is notified; the writer sees your reason with their review."));
});

test("a support admin reads appeals but is offered no decision", async () => {
  mockUser = { id: "support-1", platform_role: "support_admin" };
  show();
  const note = await screen.findByTestId("admin-directory-read-only");
  await waitFor(() => expect(note).toHaveTextContent(
    "You can read the queue and reviews and appeals. Only a platform admin or a super admin publishes, rejects, restricts, lifts or decides an appeal, and never on their own listing or their own review."));
  const detail = await openAppeal("pda_1");
  expect(detail).toHaveTextContent("My licence was renewed on 1 December.");
  expect(within(detail).queryByTestId("admin-directory-appeal-form-pda_1")).toBeNull();
});

test("a decision that needs a step-up keeps what was typed and says so", async () => {
  api.post.mockRejectedValueOnce(stepUp);
  show();
  await openAppeal("pda_1");
  fireEvent.click(screen.getByRole("button", { name: "Keep Restriction" }));
  fill("Reason (kept with the decision; the provider sees it)", "The record still shows the licence lapsed.");
  fireEvent.click(screen.getByTestId("admin-directory-appeal-save"));
  expect(await screen.findByTestId("admin-directory-appeal-notice")).toHaveTextContent(
    "Enter your authenticator code in the box that opened, then press Save again. Nothing was saved yet.");
  expect(screen.getByLabelText("Reason (kept with the decision; the provider sees it)")).toHaveValue("The record still shows the licence lapsed.");
  expect(screen.getByTestId("admin-directory-appeal-save")).toBeEnabled();
  expect(toast.success).not.toHaveBeenCalled();
});

test("a decision refused because the restriction was lifted meanwhile reads the queue again and says so", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "The restriction was lifted meanwhile, so the appeal has nothing left to decide." } } });
  show();
  await openAppeal("pda_1");
  fireEvent.click(screen.getByRole("button", { name: "Lift Restriction" }));
  fill("Reason (kept with the decision; the provider sees it)", "Renewed.");
  withAppeals([reviewAppeal()]);   // the queue no longer lists it
  fireEvent.click(screen.getByTestId("admin-directory-appeal-save"));
  expect(await screen.findByTestId("admin-directory-appeal-notice")).toHaveTextContent(
    "The restriction was lifted meanwhile, so the appeal has nothing left to decide. The queue was read again.");
  await waitFor(() => expect(screen.queryByTestId("admin-directory-appeal-pda_1")).toBeNull());
  expect(toast.success).not.toHaveBeenCalled();
});

test("with reviews switched off, a review appeal's decision says so and nothing is saved", async () => {
  api.post.mockRejectedValueOnce(off);
  show();
  await openAppeal("pda_2");
  fireEvent.click(screen.getByRole("button", { name: "Publish Review" }));
  fill("Reason (kept with the decision; the writer sees it)", "No person is named.");
  withAppeals([restrictionAppeal()]);   // the directory is on; the queue now carries no review appeals
  fireEvent.click(screen.getByTestId("admin-directory-appeal-save"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Reviews aren't switched on in this environment. Nothing was saved."));
  expect(screen.queryByTestId("admin-directory-off")).toBeNull();
  expect(await screen.findByTestId("admin-directory-appeal-pda_1")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-directory-appeal-pda_2")).toBeNull();
});

test("restricting and lifting say what an appeal can do", async () => {
  answers[QUEUE] = { data: { items: [], appeals: [] } };
  show();
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  expect(screen.getByTestId("admin-directory-restrict-form")).toHaveTextContent(
    "The provider can appeal once, in writing, and another platform admin decides the appeal.");
  fireEvent.click(screen.getByTestId("admin-directory-tool-lift"));
  expect(screen.getByTestId("admin-directory-lift-form")).toHaveTextContent(
    "An appeal of the restriction that is still waiting has nothing left to decide.");
});
