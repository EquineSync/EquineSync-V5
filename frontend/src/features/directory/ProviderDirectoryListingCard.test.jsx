// FF-27-R001, R003, R011: the provider's own listing card, against the shapes GET/PUT/POST
// /service-provider/directory/listing* return (core/provider_directory.py own(), save_draft(), submit(), withdraw()).
// Refusal texts are the server's own (core/provider_directory.py, core/paywall_gate.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import ProviderDirectoryListingCard, { fieldsFrom, formFrom } from "./ProviderDirectoryListingCard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;   // stable across renders, as the real hook's is
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
// The hook keeps the callback it is given, so a test can seal the card as a person, barn or role change does.
let mockOnLock = null;
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: (onLock) => { mockOnLock = onLock; return mockContext; } }));

const ROUTE = "/service-provider/directory/listing";
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const version = (over = {}) => ({
  id: "plv_1", listing_id: "pls_1", provider_user_id: "p1", number: 1,
  fields: { display_name: { value: "Avery Equine Vet", public: true }, phone: { value: "555-0100", public: false } },
  status: "draft", created_at: "2026-12-01T10:00:00+00:00", updated_at: "2026-12-01T10:00:00+00:00", submitted_at: null, decision: null,
  ...over,
});
const listing = (over = {}) => ({
  id: "pls_1", category: "vet", state: "unlisted", published_version_id: null, public_fields: null, withdrawn: false, restrictions: [], ...over,
});
const own = (listingOver, versions) => ({ data: { listing: listingOver === null ? null : listing(listingOver), versions: versions || [] } });
const show = () => render(<ProviderDirectoryListingCard />);
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true; mockOnLock = null;
  api.get.mockResolvedValue(own(null));
});

// --- Switched off first: nothing renders and nothing is written until the route answers.
test("stays away while the switch is off, or for someone who is not a provider", async () => {
  for (const failure of [
    { response: { status: 404, data: { detail: "Not found" } } },
    { response: { status: 403, data: { detail: "Service provider account required" } } },
  ]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(ROUTE, mockConfig));
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
  expect(api.put).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a failed or foreign first answer shows nothing: it says nothing about the switch", async () => {
  for (const answer of [
    () => Promise.reject({ response: { status: 500, data: {} } }),
    () => Promise.reject(new Error("Network Error")),
    () => Promise.resolve({ data: "<!doctype html>" }),
    () => Promise.resolve({ data: { items: [] } }),
    () => Promise.resolve({ data: { listing: [], versions: [] } }),
  ]) {
    api.get.mockImplementationOnce(answer);
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("an answer for someone who has since changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  const { container } = show();
  mockCurrent = false;
  answer(own(null));
  await settle();
  expect(container).toBeEmptyDOMElement();
});

// --- R001: a provider with no listing starts one; only the allowlisted fields, each with its own public flag.
test("with no listing yet it says so and saves the fields the route takes, empty ones left out", async () => {
  api.put.mockResolvedValue({ data: version() });
  show();
  expect(await screen.findByTestId("provider-directory-none")).toHaveTextContent("You have no listing.");
  expect(screen.getByTestId("provider-directory-listing-state")).toHaveTextContent("No listing");
  expect(screen.getByTestId("provider-directory-save")).toBeDisabled();       // the display name is required
  expect(screen.getByTestId("provider-directory-submit")).toBeDisabled();     // nothing saved to send
  fill("Display name", " Avery Equine Vet ");
  fill("Services, one per line", "Dentistry\n\n Lameness exams ");
  fill("Service area: two-letter state codes, separated by commas", "ky, TN");
  fireEvent.click(screen.getByLabelText("Show services in search"));
  fill("Phone", "555-0100");
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith(`${ROUTE}/draft`, { fields: {
    display_name: { value: "Avery Equine Vet", public: true },
    services: { value: ["Dentistry", "Lameness exams"], public: true },
    service_area_states: { value: ["ky", "TN"], public: false },
    phone: { value: "555-0100", public: false },
  } }, mockConfig));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(toast.success).toHaveBeenCalledWith("Draft saved. It is not sent for review until you send it.");
});

test("the display name is always public; the form round-trips a stored version", () => {
  const stored = { display_name: { value: "A", public: true }, bio: { value: "B", public: false }, services: { value: ["x", "y"], public: true },
    service_area_states: { value: ["KY", "TN"], public: true } };
  expect(fieldsFrom(formFrom(stored))).toEqual(stored);
  expect(fieldsFrom(formFrom({ display_name: { value: "A", public: false } })).display_name.public).toBe(true);
});

// --- R003: draft, submitted version, feedback and published version are shown apart.
test("shows the published version, the waiting version, the reviewer's feedback and the private draft separately", async () => {
  api.get.mockResolvedValue(own({ state: "listed", published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet", services: ["Dentistry"] } }, [
    version({ id: "plv_4", number: 4, status: "draft", fields: { display_name: { value: "Avery Vet Draft", public: true } } }),
    version({ id: "plv_3", number: 3, status: "submitted", submitted_at: "2026-12-05T09:00:00+00:00",
      fields: { display_name: { value: "Avery Vet Waiting", public: true }, email: { value: "a@example.com", public: false } } }),
    version({ id: "plv_2", number: 2, status: "rejected", decision: { at: "2026-12-03T09:00:00+00:00", decision: "reject", reason: "The phone number is not a business line." } }),
    version({ id: "plv_1", number: 1, status: "published", decision: { at: "2026-12-02T09:00:00+00:00", decision: "publish", reason: "Matches the license on file." } }),
  ]));
  show();
  const published = await screen.findByTestId("provider-directory-published");
  expect(published).toHaveTextContent("Published version (version 1)");
  expect(published).toHaveTextContent("What search shows: the fields you marked public, and nothing else.");
  expect(screen.getByTestId("provider-directory-published-fields")).toHaveTextContent("Display name: Avery Equine Vet");
  expect(screen.getByTestId("provider-directory-published-fields")).toHaveTextContent("Services: Dentistry");
  expect(published).not.toHaveTextContent("Avery Vet Draft");
  const waiting = screen.getByTestId("provider-directory-submitted");
  expect(waiting).toHaveTextContent("Sent for review (version 3)");
  expect(waiting).toHaveTextContent("Waiting for review");
  expect(waiting).toHaveTextContent("Waiting since date:2026-12-05T09:00:00+00:00. A version sent for review can't be changed.");
  expect(screen.getByTestId("provider-directory-submitted-fields")).toHaveTextContent("Email: a@example.com (private)");
  const feedback = screen.getByTestId("provider-directory-feedback");
  expect(feedback).toHaveTextContent("Reviewer's feedback (version 2)");
  expect(feedback).toHaveTextContent("Not published");
  expect(feedback).toHaveTextContent("The phone number is not a business line.");
  expect(screen.getByLabelText("Display name")).toHaveValue("Avery Vet Draft");   // the form is the draft
  expect(screen.getByTestId("provider-directory-submit")).toBeDisabled();         // one version is waiting already
  expect(screen.getByTestId("provider-directory-one-waiting")).toBeInTheDocument();
});

test("with no draft the form starts from the newest version, and sending needs a saved draft", async () => {
  api.get.mockResolvedValue(own({ state: "listed", published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" } }, [
    version({ status: "published", decision: { at: "2026-12-02T09:00:00+00:00", decision: "publish", reason: "Fine." } }),
  ]));
  show();
  expect(await screen.findByLabelText("Display name")).toHaveValue("Avery Equine Vet");
  expect(screen.getByLabelText("Phone")).toHaveValue("555-0100");
  expect(screen.getByLabelText("Show phone in search")).not.toBeChecked();
  expect(screen.getByTestId("provider-directory-submit")).toBeDisabled();
  expect(screen.getByTestId("provider-directory-no-draft")).toHaveTextContent("There is no draft to send. Save a draft first.");
});

test.each([
  ["unlisted", "Not in search", "Not shown in search. It is shown once a platform reviewer publishes a version you send."],
  ["listed", "In search", "Shown in search to signed-in EquineSync users, with only the fields you marked public in the published version."],
  ["withdrawn", "Withdrawn from search", "Withdrawn, so it is not shown in search. Send a version for review to opt in again; it is shown again once a reviewer publishes it."],
  ["restricted", "Restricted: hidden from search", "A platform reviewer restricted this listing, so it is not shown in search."],
])("the listing's state %s reads in words", async (state, label, words) => {
  api.get.mockResolvedValue(own({ state, withdrawn: state === "withdrawn" }, []));
  show();
  expect(await screen.findByTestId("provider-directory-listing-state")).toHaveTextContent(label);
  expect(screen.getByTestId("provider-directory-state-words")).toHaveTextContent(words);
});

test.each([
  ["draft", "Private draft"], ["submitted", "Waiting for review"], ["published", "Published"],
  ["rejected", "Not published"], ["superseded", "Replaced by a later version"], ["withdrawn", "Withdrawn"],
])("a %s version reads in words", async (status, words) => {
  api.get.mockResolvedValue(own({}, [version({ id: "plv_9", status })]));
  show();
  expect(await screen.findByTestId("provider-directory-version-plv_9")).toHaveTextContent(words);
});

// --- Withdrawn, then sent again: the state stays "withdrawn" until a publish (core submit() clears only the flag).
const PUBLISHED = { published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" } };
test("withdrawn, and a version sent since: says both, never asks to send again beside the waiting one", async () => {
  api.get.mockResolvedValue(own({ state: "withdrawn", withdrawn: false, ...PUBLISHED }, [
    version({ id: "plv_3", number: 3, status: "submitted", submitted_at: "2026-12-07T09:00:00+00:00" }),
    version({ id: "plv_2", number: 2, status: "withdrawn" }),
    version({ status: "published" }),
  ]));
  show();
  const words = await screen.findByTestId("provider-directory-state-words");
  expect(words).toHaveTextContent(
    "Withdrawn, so it is not shown in search. You opted in again by sending a version for review: it is shown again once a reviewer publishes it.");
  expect(screen.getByTestId("provider-directory-listing")).not.toHaveTextContent("Send a version for review to opt in again");
  expect(screen.getByTestId("provider-directory-submitted")).toHaveTextContent("Sent for review (version 3)");
  expect(screen.getByTestId("provider-directory-published")).toHaveTextContent("Not shown in search now: the listing is withdrawn.");
});

test("withdrawn, and the version sent since was not published: says it opted in again and needs a published version", async () => {
  api.get.mockResolvedValue(own({ state: "withdrawn", withdrawn: false, ...PUBLISHED }, [
    version({ id: "plv_3", number: 3, status: "rejected", decision: { at: "2026-12-08T09:00:00+00:00", decision: "reject", reason: "Phone missing." } }),
    version({ status: "published" }),
  ]));
  show();
  expect(await screen.findByTestId("provider-directory-state-words")).toHaveTextContent(
    "Withdrawn, so it is not shown in search. You opted in again by sending a version for review; it is shown again once a reviewer publishes a version you send.");
});

test("just withdrawn from search: the published version is hidden, and Send for review says why it can't be pressed", async () => {
  api.get.mockResolvedValue(own({ state: "withdrawn", withdrawn: true, ...PUBLISHED }, [
    version({ id: "plv_2", number: 2, status: "withdrawn" }),
    version({ status: "published" }),
  ]));
  show();
  expect(await screen.findByTestId("provider-directory-published")).toHaveTextContent("Not shown in search now: the listing is withdrawn.");
  expect(screen.getByTestId("provider-directory-submit")).toBeDisabled();
  expect(screen.getByTestId("provider-directory-no-draft")).toHaveTextContent(
    "There is no draft to send: withdrawing marks any draft withdrawn. Save a draft, then send it for review to opt in again.");
  expect(screen.queryByTestId("provider-directory-withdraw")).toBeNull();   // already withdrawn
});

test("when the card is sealed by a person, barn or role change, it goes", async () => {
  api.get.mockResolvedValue(own({ state: "listed", ...PUBLISHED }, [version({ status: "published" })]));
  show();
  await screen.findByTestId("provider-directory-listing");
  act(() => mockOnLock());
  expect(screen.queryByTestId("provider-directory-listing")).toBeNull();
});

// --- R011: a restriction shows its notice to the provider, in words. A server that sends no `appeal` offers none (appeals: ProviderDirectoryListingCard.appeals.test.jsx).
test("a restriction shows the reviewer's notice and whether it is in force or lifted", async () => {
  api.get.mockResolvedValue(own({ state: "restricted", withdrawn: true, published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" }, restrictions: [
    { state: "lifted", notice: "Your website was unreachable.", at: "2026-11-01T10:00:00+00:00", lifted_at: "2026-11-03T10:00:00+00:00" },
    { state: "active", notice: "Your listing names a license we could not match.", at: "2026-12-04T10:00:00+00:00", lifted_at: null },
  ] }, [version({ status: "published" })]));
  show();
  const active = await screen.findByTestId("provider-directory-restriction-1");
  expect(active).toHaveTextContent("In force");
  expect(active).toHaveTextContent("Notice from the reviewer: Your listing names a license we could not match.");
  const lifted = screen.getByTestId("provider-directory-restriction-0");
  expect(lifted).toHaveTextContent("Lifted");
  expect(lifted).toHaveTextContent("Lifted date:2026-11-03T10:00:00+00:00");
  expect(screen.getByTestId("provider-directory-published")).toHaveTextContent("Not shown in search while the listing is restricted.");
  expect(screen.getByTestId("provider-directory-withdrawn-flag")).toHaveTextContent("This listing is withdrawn.");
  expect(screen.getByTestId("provider-directory-listing")).not.toHaveTextContent(/appeal/i);
  expect(screen.queryByTestId("provider-directory-withdraw")).toBeNull();   // already withdrawn
});

// --- Refusals in the server's words; a failed update never replaces the published version.
test.each([
  [{ status: 422, data: { detail: "email is an email address." } }, "email is an email address."],
  [{ status: 422, data: { detail: "A listing shows its display name: set display_name public." } }, "A listing shows its display name: set display_name public."],
  [{ status: 422, data: { detail: [{ loc: ["body", "fields"], msg: "Input should be a valid dictionary", type: "dict_type" }] } }, "Input should be a valid dictionary"],
  [{ status: 402, data: { detail: { code: "payment_required", message: "Add a payment method to start using EquineSync." } } }, "Add a payment method to start using EquineSync."],
  [{ status: 403, data: { detail: "Service provider account required" } }, "Service provider account required"],
  [{ status: 500, data: {} }, "The draft could not be saved. Try again."],
])("a refused save shows the server's words, keeps what was typed and leaves the published version (%#)", async (response, words) => {
  api.get.mockResolvedValue(own({ state: "listed", published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" } }, [version({ status: "published" })]));
  api.put.mockRejectedValue({ response });
  show();
  await screen.findByTestId("provider-directory-published");
  fill("Display name", "Avery Equine Vet and Dentistry");
  fill("Email", "not-an-address");
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(words);
  expect(screen.getByTestId("provider-directory-notice")).not.toHaveTextContent("status code");
  expect(screen.getByLabelText("Email")).toHaveValue("not-an-address");
  expect(screen.getByTestId("provider-directory-published-fields")).toHaveTextContent("Display name: Avery Equine Vet");
  expect(screen.getByTestId("provider-directory-published-fields")).not.toHaveTextContent("Dentistry");
  expect(api.get).toHaveBeenCalledTimes(1);   // only a 409 reads again
});

test("a save that met a submit reads the listing again, says so and keeps the typing", async () => {
  api.get.mockResolvedValue(own({}, [version()]));
  api.put.mockRejectedValue({ response: { status: 409, data: { detail: "The draft was submitted meanwhile; reload it." } } });
  show();
  await screen.findByTestId("provider-directory-draft-form");
  fill("Phone", "555-0199");
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(
    "The draft was submitted meanwhile; reload it. Your listing was read again; this is where it stands now.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("Phone")).toHaveValue("555-0199");
});

test("a double tap saves once", async () => {
  let finish;
  api.put.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  await screen.findByTestId("provider-directory-draft-form");
  fill("Display name", "Avery Equine Vet");
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  expect(api.put).toHaveBeenCalledTimes(1);
  finish({ data: version() });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a write that meets the switch turned off takes the card away", async () => {
  api.put.mockRejectedValue({ response: { status: 404, data: { detail: "Not found" } } });
  const { container } = show();
  await screen.findByTestId("provider-directory-draft-form");
  fill("Display name", "Avery Equine Vet");
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a reload that fails after a good load says so, and keeps the card", async () => {
  api.put.mockResolvedValue({ data: version() });
  show();
  await screen.findByTestId("provider-directory-draft-form");
  fill("Display name", "Avery Equine Vet");
  api.get.mockRejectedValueOnce({ response: { status: 500, data: {} } });
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  expect(await screen.findByTestId("provider-directory-listing-failed")).toHaveTextContent("Your listing could not be loaded.");
  expect(screen.getByTestId("provider-directory-draft-form")).toBeInTheDocument();
});

// --- Submit.
test("sending the saved draft posts to submit and reloads; unsaved changes must be saved first", async () => {
  api.get.mockResolvedValue(own({}, [version()]));
  api.post.mockResolvedValue({ data: version({ status: "submitted" }) });
  show();
  const send = await screen.findByTestId("provider-directory-submit");
  expect(send).toBeEnabled();
  fill("Phone", "555-0199");
  expect(send).toBeDisabled();
  expect(screen.getByTestId("provider-directory-unsaved")).toHaveTextContent("Save your changes before sending the draft for review.");
  fill("Phone", "555-0100");
  expect(send).toBeEnabled();
  fireEvent.click(send);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${ROUTE}/submit`, {}, mockConfig));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(toast.success).toHaveBeenCalledWith("Sent for review. The reviewer's decision will show on this card.");
});

test.each(["There is no draft to submit.", "A version is already waiting for review.", "The draft changed. Reload it and try again."])(
  "a refused send shows the server's words (%s) and reads the listing again", async (detail) => {
    api.get.mockResolvedValue(own({}, [version()]));
    api.post.mockRejectedValue({ response: { status: 409, data: { detail } } });
    show();
    fireEvent.click(await screen.findByTestId("provider-directory-submit"));
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(detail);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  });

// --- Withdraw.
test("withdrawing asks first, says what it does, then posts once and reloads", async () => {
  api.get.mockResolvedValue(own({ state: "listed", published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" } }, [version({ status: "published" })]));
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-withdraw"));
  expect(api.post).not.toHaveBeenCalled();
  const box = screen.getByTestId("provider-directory-withdraw-confirm-box");
  expect(box).toHaveTextContent("This takes your listing out of search now and withdraws any draft or version waiting for review");
  expect(box).toHaveTextContent("It stays out of search until you send a version for review and a reviewer publishes it.");
  fireEvent.click(screen.getByTestId("provider-directory-withdraw-confirm"));
  fireEvent.click(screen.getByTestId("provider-directory-withdraw-confirm"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${ROUTE}/withdraw`, {}, mockConfig);
  finish({ data: { listing: listing({ state: "withdrawn", withdrawn: true }), versions: [] } });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(toast.success).toHaveBeenCalledWith("Your listing is withdrawn from search.");
});

test("Keep it closes the question, sends nothing, and offers Withdraw from search again", async () => {
  api.get.mockResolvedValue(own({ state: "listed", ...PUBLISHED }, [version({ status: "published" })]));
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-withdraw"));
  const box = screen.getByTestId("provider-directory-withdraw-confirm-box");
  fireEvent.click(within(box).getByRole("button", { name: "Keep it" }));
  expect(screen.queryByTestId("provider-directory-withdraw-confirm-box")).toBeNull();
  expect(screen.getByTestId("provider-directory-withdraw")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("withdrawing a listing that is not in search never claims to take it out of search", async () => {
  api.get.mockResolvedValue(own({ state: "unlisted" }, [version()]));
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-withdraw"));
  const words = screen.getByTestId("provider-directory-withdraw-words");
  expect(words).toHaveTextContent(
    "Your listing is not shown in search now, so nothing changes there. This withdraws any draft or version waiting for review (they are kept, marked withdrawn), and the listing is shown in search only after you send a version for review and a reviewer publishes it.");
  expect(words).not.toHaveTextContent("out of search now");
});

test.each(["The listing is already withdrawn.", "There is no listing to withdraw.", "The listing changed. Reload it and try again."])(
  "a refused withdrawal shows the server's words (%s) and reads the listing again", async (detail) => {
    api.get.mockResolvedValue(own({ state: "listed" }, []));
    api.post.mockRejectedValue({ response: { status: 409, data: { detail } } });
    show();
    fireEvent.click(await screen.findByTestId("provider-directory-withdraw"));
    fireEvent.click(screen.getByTestId("provider-directory-withdraw-confirm"));
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(detail);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  });

test("nothing on the card promises that anyone is told, or ranks anything", async () => {
  api.get.mockResolvedValue(own({ state: "listed", published_version_id: "plv_1", public_fields: { display_name: "Avery Equine Vet" } }, [version({ status: "published" })]));
  show();
  const card = await screen.findByTestId("provider-directory-listing");
  expect(card).not.toHaveTextContent(/notif|we.ll let you know|email you|rank|rating|boost/i);
  expect(within(card).getByTestId("provider-directory-state-words")).toBeInTheDocument();
});
