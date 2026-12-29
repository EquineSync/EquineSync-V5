import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
let mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
import { OwnerChangeRequests } from "../pages/OwnerCareLedger";
import { api } from "../lib/api";

// Shapes as the server returns them: routes/horse_documents.py list_documents and core/care_owner_requests.py.
const LIST = "/horses/horse/care-requests";
const SERVICES = "/horses/horse/care-requests/services";
const DOCUMENTS = "/horses/horse/documents";
const doc = (id, over = {}) => ({ id, horse_id: "horse", barn_id: "barn", kind: "coggins_eia", kind_label: "Coggins / EIA result",
  title: `Paper ${id}`, status: "uploaded", uploaded_by_user_id: "owner", issued_at: "2026-11-01", uploaded_at: "2026-11-03T15:00:00+00:00", archived_at: null, ...over });
const failure = (status, detail = "Server error") => Object.assign(new Error(String(status)), { response: { status, data: { detail } } });
const sentBack = (over = {}) => ({ id: "cor_new", horse_id: "horse", category: "care_change", details: "See the paper", duration: "ongoing", temporary: null,
  service: null, visibility: null, price: null, attachments: [], status: "submitted", requested_by: { user_id: "owner", name: "Olive Owner" },
  created_at: "2026-11-05T10:00:00+00:00", closed: null, status_history: [], temporary_state: null, ...over });
const listed = (...items) => ({ data: { items, can_upload: true } });   // an owner's list: they can add documents
const NONE = "You have no documents to attach now.";
const MAY_ADD = "Ones you upload for this horse at this barn can be attached, unless the barn declines or revokes them.";
const REFUSED = { code: "care_request_bad_attachment", message: "Attach only this horse's documents that you uploaded." };
const NOT_ACCEPTED = "A document you chose was not accepted, so nothing was recorded. Check your documents, then send your request again.";
const TAKEN_OFF = "One or more documents you chose can't be attached any more, so they were taken off.";
let documents, services;
const reads = () => api.get.mock.calls.filter(([path]) => path === DOCUMENTS);

beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
  documents = () => listed(doc("a"), doc("b"));
  services = () => ({ data: { items: [], asking_as: "owner" } });
  api.get.mockImplementation(async (path) => {
    if (path === LIST) return { data: { items: [] } };
    if (path === SERVICES) return services();
    if (path === DOCUMENTS) return documents();
    throw failure(404, "Not Found");
  });
});

const readDone = () => waitFor(() => expect(screen.queryByText("Loading your documents…")).not.toBeInTheDocument());
async function openForm({ loaded = true } = {}) {
  render(<OwnerChangeRequests horseId="horse" />);
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  fireEvent.change(await screen.findByRole("textbox", { name: "Details" }), { target: { value: "See the paper" } });
  if (loaded) await readDone();
}
const picker = () => screen.getByRole("group", { name: "Documents to attach (optional)" });
const boxes = () => within(picker()).queryAllByRole("checkbox");
const box = (name) => within(picker()).getByRole("checkbox", { name });
const refresh = () => fireEvent.click(within(picker()).getByRole("button", { name: "Refresh Documents" }));
const send = () => fireEvent.click(screen.getByRole("button", { name: "Send request" }));
const sent = (call = 0) => api.post.mock.calls[call][1];

test("the chosen documents go with the request, and one unchosen again does not", async () => {
  await openForm();
  expect(reads()[0][1]).toEqual(expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn" }));
  fireEvent.click(box(/Paper a/)); fireEvent.click(box(/Paper b/)); fireEvent.click(box(/Paper a/));
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack({ attachments: [{ document_id: "b", title: "Paper b" }] }) } });
  send();
  expect(await screen.findByText("Documents named: Paper b")).toBeInTheDocument();
  expect(sent()).toEqual({ category: "care_change", details: "See the paper", duration: "ongoing", attachment_document_ids: ["b"], request_id: expect.any(String) });
});

test("with none chosen the request is what it was: it names no documents", async () => {
  await openForm();
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack() } });
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(sent()).not.toHaveProperty("attachment_document_ids");
});

test.each([["A service"], ["A change to who sees this horse's information"]])("%s takes documents too", async (kind) => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  fireEvent.click(screen.getByRole("radio", { name: kind }));
  expect(box(/Paper a/)).toBeChecked();
  for (const field of screen.queryAllByRole("textbox")) if (!field.value) fireEvent.change(field, { target: { value: "Words" } });
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack() } });
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(sent().attachment_document_ids).toEqual(["a"]);
});

// The server refuses the whole request when one document breaks its rule (core/care_owner_requests.py _clean).
test.each([
  ["someone else uploaded", { uploaded_by_user_id: "vet" }],
  ["filed at another barn, before the horse moved", { barn_id: "old-barn" }],
  ["whose upload is not finished", { status: "upload_pending" }],
  ["the barn declined", { status: "declined" }],
  ["that was removed", { archived_at: "2026-11-04T10:00:00+00:00" }],
  ["of another horse", { horse_id: "other" }],
])("a document %s is not offered", async (_, over) => {
  documents = () => listed(doc("a"), doc("x", over));
  await openForm();
  expect(boxes()).toHaveLength(1);
  expect(box(/Paper a/)).toBeInTheDocument();
});

test("five is the most: the others can't be chosen until one is unchosen", async () => {
  documents = () => listed(...["a", "b", "c", "d", "e", "f"].map((id) => doc(id)));
  await openForm();
  for (const id of ["a", "b", "c", "d"]) fireEvent.click(box(new RegExp(`Paper ${id}`)));
  expect(box(/Paper f/)).toBeEnabled();
  expect(within(picker()).queryByRole("status")).not.toBeInTheDocument();
  fireEvent.click(box(/Paper e/));
  expect(box(/Paper f/)).toBeDisabled();
  expect(box(/Paper a/)).toBeEnabled();
  expect(within(picker()).getByRole("status")).toHaveTextContent("You have chosen 5, the most one request can take.");
  fireEvent.click(box(/Paper a/));
  expect(box(/Paper f/)).toBeEnabled();
});

test("two papers with the same title are told apart by kind and date", async () => {
  documents = () => listed(doc("a", { title: "Coggins / EIA result" }), doc("b", { title: "Coggins / EIA result", issued_at: null }), doc("c", { title: "Spring papers" }),
    doc("d", { title: null, kind_label: "Vaccination certificate", issued_at: null, uploaded_at: null }));
  await openForm();
  expect(boxes().map((input) => input.closest("label").textContent.trim())).toEqual(["Coggins / EIA result, issued Nov 1, 2026", "Coggins / EIA result, added Nov 3, 2026",
    "Spring papers, Coggins / EIA result, issued Nov 1, 2026", "Vaccination certificate"]);
});

test("papers that would read the same are told apart by their file names, and only those", async () => {
  const same = { title: "Coggins / EIA result" };
  documents = () => listed(doc("a", { ...same, filename: "front.pdf" }), doc("b", { ...same, filename: "back.pdf" }), doc("c", { ...same, filename: "later.pdf", issued_at: "2026-11-02" }));
  await openForm();
  expect(boxes().map((input) => input.closest("label").textContent.trim())).toEqual(["Coggins / EIA result, issued Nov 1, 2026, front.pdf",
    "Coggins / EIA result, issued Nov 1, 2026, back.pdf", "Coggins / EIA result, issued Nov 2, 2026"]);
});

test("papers whose file names match too, or have none, are numbered", async () => {
  const same = { title: "Coggins / EIA result" };
  documents = () => listed(doc("a", { ...same, filename: "image.jpg" }), doc("b", { ...same, filename: "image.jpg" }), doc("c", { ...same, issued_at: "2026-11-02" }), doc("d", { ...same, issued_at: "2026-11-02" }));
  await openForm();
  expect(boxes().map((input) => input.closest("label").textContent.trim())).toEqual(["Coggins / EIA result, issued Nov 1, 2026, image.jpg (1 of 2)",
    "Coggins / EIA result, issued Nov 1, 2026, image.jpg (2 of 2)", "Coggins / EIA result, issued Nov 2, 2026 (1 of 2)", "Coggins / EIA result, issued Nov 2, 2026 (2 of 2)"]);
});

test("who sees a document is said beside the choices", async () => {
  await openForm();
  expect(picker()).toHaveAccessibleDescription("Choose up to 5 that you uploaded. Attaching a document gives no one new access to it.");
});

test.each([
  ["no document at all", []],
  ["only one they uploaded before the horse moved barns", [doc("x", { barn_id: "old-barn" })]],
  ["only one the barn declined", [doc("x", { status: "declined" })]],
  ["only one the barn revoked", [doc("x", { status: "revoked" })]],
])("an owner with %s is told what can be attached, and can still send", async (_, items) => {
  documents = () => listed(...items);
  await openForm();
  expect(boxes()).toHaveLength(0);
  expect(picker()).toHaveTextContent(`${NONE} ${MAY_ADD}`);
  expect(picker()).not.toHaveTextContent("Choose up to 5");
  expect(picker()).not.toHaveAttribute("aria-describedby");
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test("a reader who can list the documents but can't add any, and has none, sees no picker", async () => {
  documents = () => ({ data: { items: [doc("x", { uploaded_by_user_id: "vet" })], can_upload: false } });
  await openForm();
  expect(screen.queryByText("Documents to attach (optional)")).not.toBeInTheDocument();
});

test("one who can't add any now can still attach what they uploaded", async () => {
  documents = () => ({ data: { items: [doc("a")], can_upload: false } });
  await openForm();
  expect(box(/Paper a/)).toBeEnabled();
});

test.each([403, 404])("a reader who can't list this horse's documents (%s) sees no picker", async (status) => {
  documents = () => Promise.reject(failure(status, "Horse not found"));
  await openForm();
  expect(screen.queryByText("Documents to attach (optional)")).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test.each([["an error", () => Promise.reject(failure(500))], ["an answer that is no list", () => ({ data: {} })]])("%s says the documents didn't load, and they can be read again", async (_, answer) => {
  documents = answer;
  await openForm();
  expect(within(picker()).getByRole("alert")).toHaveTextContent("Your documents could not be loaded. You can send this request without them.");
  expect(picker()).not.toHaveTextContent("You have no documents to attach now.");
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
  documents = () => listed(doc("a"));
  refresh();
  expect(await within(picker()).findByRole("checkbox", { name: /Paper a/ })).toBeInTheDocument();
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
});

test("while they load, the form says so and can be sent", async () => {
  documents = () => new Promise(() => {});
  await openForm({ loaded: false });
  expect(within(picker()).getByRole("status")).toHaveTextContent("Loading your documents…");
  expect(picker()).not.toHaveTextContent("You have no documents to attach now.");
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test("a document added after the form opened shows on Refresh Documents, and what was typed and chosen stays", async () => {
  documents = () => listed(doc("a"));
  await openForm();
  fireEvent.click(box(/Paper a/));
  let answer; documents = () => new Promise((resolve) => { answer = resolve; });
  const button = within(picker()).getByRole("button", { name: "Refresh Documents" });
  button.focus(); fireEvent.click(button);
  expect(within(picker()).getByRole("status")).toHaveTextContent("Loading your documents…");
  await act(async () => answer(listed(doc("a"), doc("new"))));
  expect(box(/Paper new/)).not.toBeChecked();
  expect(box(/Paper a/)).toBeChecked();
  expect(screen.getByRole("textbox", { name: "Details" })).toHaveValue("See the paper");
  expect(button).toHaveFocus();
});

test("when two reads overlap, the newer one's answer stays, whichever comes back last", async () => {
  await openForm();
  const answers = []; documents = () => new Promise((resolve) => answers.push(resolve));
  refresh(); refresh();
  await act(async () => answers[1](listed(doc("a"), doc("newer"))));
  await act(async () => answers[0](listed(doc("a"), doc("b"))));
  expect(box(/Paper newer/)).toBeInTheDocument();
  expect(boxes()).toHaveLength(2);
  expect(within(picker()).queryByRole("status")).not.toBeInTheDocument();
});

test("an older read that fails late says nothing over a newer one's answer", async () => {
  await openForm();
  const fails = []; documents = () => new Promise((_, reject) => fails.push(reject));
  refresh();
  documents = () => listed(doc("a"), doc("newer"));
  refresh();
  expect(await within(picker()).findByRole("checkbox", { name: /Paper newer/ })).toBeInTheDocument();
  await act(async () => fails[0](failure(500)));
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
});

test("a refresh that takes off a chosen document says so, until another is chosen", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/)); fireEvent.click(box(/Paper b/));
  documents = () => listed(doc("b"), doc("a2", { title: "Paper a" }));   // "a" was corrected: the correction is another document
  refresh();
  expect(await within(picker()).findByRole("alert")).toHaveTextContent(TAKEN_OFF);
  expect(box(/Paper a/)).not.toBeChecked();
  expect(box(/Paper b/)).toBeChecked();
  fireEvent.click(box(/Paper a/));
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
  refresh();
  await readDone();
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
});

test("a refresh that fails keeps the list and the choices, and says they are from the last read", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  documents = () => Promise.reject(failure(500));
  refresh();
  expect(await within(picker()).findByRole("alert")).toHaveTextContent("Your documents could not be refreshed. What shows here is from the last read.");
  expect(boxes()).toHaveLength(2);
  expect(box(/Paper a/)).toBeChecked();
});

test.each([
  ["is refused", () => Promise.reject(failure(404, "Horse not found"))],
  ["shows they can't add any now", () => ({ data: { items: [doc("a", { status: "declined" })], can_upload: false } })],
])("a refresh that %s after documents showed says there are none, however often, and sends none", async (_, answer) => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  documents = answer;
  for (const read of [2, 3]) {
    refresh();
    await readDone();
    expect(reads()).toHaveLength(read);
    expect(picker()).toHaveTextContent(NONE);
    expect(picker()).not.toHaveTextContent("can be attached");
    expect(boxes()).toHaveLength(0);
  }
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack() } });
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(sent()).not.toHaveProperty("attachment_document_ids");
});

test("a first read that fails, then is refused, says there are none and keeps the button", async () => {
  documents = () => Promise.reject(failure(500));
  await openForm();
  documents = () => Promise.reject(failure(404, "Horse not found"));
  refresh();
  await readDone();
  expect(picker()).toHaveTextContent(NONE);
  expect(within(picker()).getByRole("button", { name: "Refresh Documents" })).toBeEnabled();
});

test("after a refused send, the chosen documents that can't be attached any more are taken off, and the form says so", async () => {
  documents = () => listed(doc("a"), doc("b"), doc("c"));
  await openForm();
  for (const id of ["a", "b", "c"]) fireEvent.click(box(new RegExp(`Paper ${id}`)));
  documents = () => listed(doc("b"));   // "a" was replaced by a correction and "c" removed since the list was read
  api.post.mockRejectedValueOnce(failure(422, REFUSED));
  send();
  await waitFor(() => expect(boxes()).toHaveLength(1));
  expect(screen.getByTestId("owner-change-request-error")).toHaveTextContent(NOT_ACCEPTED);
  expect(within(picker()).getByRole("alert")).toHaveTextContent(TAKEN_OFF);
  expect(box(/Paper b/)).toBeChecked();
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack() } });
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(sent(1).attachment_document_ids).toEqual(["b"]);
});

test("when the documents can no longer be listed after a refusal, the form says the chosen ones were taken off", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  documents = () => Promise.reject(failure(404, "Horse not found"));
  api.post.mockRejectedValueOnce(failure(422, REFUSED));
  send();
  await waitFor(() => expect(reads()).toHaveLength(2));
  await readDone();
  expect(within(picker()).getByRole("alert")).toHaveTextContent(TAKEN_OFF);
  expect(boxes()).toHaveLength(0);
});

test("a refusal shows at once and the form can be closed; another send waits until the documents are read again", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  let answer; documents = () => new Promise((resolve) => { answer = resolve; });
  api.post.mockRejectedValueOnce(failure(422, REFUSED));
  send();
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent(NOT_ACCEPTED);
  expect(screen.getByRole("button", { name: "Send request" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Close" })).toBeEnabled();
  await act(async () => answer(listed()));
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test("when the documents can't be read again after a refusal, the choices stay", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  documents = () => Promise.reject(failure(500));
  api.post.mockRejectedValueOnce(failure(422, REFUSED));
  send();
  expect(await within(picker()).findByRole("alert")).toHaveTextContent("Your documents could not be refreshed.");
  expect(screen.getByTestId("owner-change-request-error")).toHaveTextContent(NOT_ACCEPTED);
  expect(box(/Paper a/)).toBeChecked();
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test("a refusal while every chosen document can still be attached keeps the choices, and says none was taken off", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  api.post.mockRejectedValueOnce(failure(422, REFUSED));
  send();
  await waitFor(() => expect(reads()).toHaveLength(2));
  await readDone();
  expect(screen.getByTestId("owner-change-request-error")).toHaveTextContent(NOT_ACCEPTED);
  expect(box(/Paper a/)).toBeChecked();
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
});

test("any other refusal reads no documents again and keeps the choices", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  api.post.mockRejectedValueOnce(failure(403, "Only the horse's owner or guardian can make this request"));
  send();
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent("Only the horse's owner or guardian can make this request");
  expect(reads()).toHaveLength(1);
  expect(box(/Paper a/)).toBeChecked();
});

test("an unclear send keeps its documents: they can't be changed, and a resend names the same ones", async () => {
  await openForm();
  fireEvent.click(box(/Paper b/)); fireEvent.click(box(/Paper a/));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  send();
  fireEvent.click(await screen.findByRole("button", { name: "Check this request" }));   // the receipt read fails: 404 here
  await act(async () => {});
  for (const input of boxes()) expect(input).toBeDisabled();
  expect(within(picker()).getByRole("button", { name: "Refresh Documents" })).toBeDisabled();
  api.get.mockImplementationOnce(async () => ({ data: { state: "unknown", request: null } }));
  fireEvent.click(screen.getByRole("button", { name: "Check this request" }));
  fireEvent.click(await screen.findByRole("button", { name: "Send it again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(sent(1)).toEqual(sent(0));
  expect(sent(1).attachment_document_ids).toEqual(["b", "a"]);
});

test("while a send is unclear the form shows the documents as they were sent, whatever a late read says", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/)); fireEvent.click(box(/Paper b/));
  let answer; documents = () => new Promise((resolve) => { answer = resolve; });
  refresh();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  send();
  expect(await screen.findByRole("button", { name: "Check this request" })).toBeEnabled();
  expect(within(picker()).queryByRole("status")).not.toBeInTheDocument();
  await act(async () => answer(listed(doc("b"))));
  expect(boxes()).toHaveLength(2);
  for (const input of boxes()) expect(input).toBeChecked();
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
});

test("a document taken off while the request was out is still said once the request is refused", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/)); fireEvent.click(box(/Paper b/));
  let answer, refuse; documents = () => new Promise((resolve) => { answer = resolve; });
  refresh();
  api.post.mockImplementationOnce(() => new Promise((_, reject) => { refuse = reject; }));
  send();
  await act(async () => answer(listed(doc("b"))));
  documents = () => listed(doc("b"));
  await act(async () => refuse(failure(422, REFUSED)));
  await waitFor(() => expect(reads()).toHaveLength(3));
  await readDone();
  expect(within(picker()).getByRole("alert")).toHaveTextContent(TAKEN_OFF);
  expect(boxes()).toHaveLength(1);
  expect(box(/Paper b/)).toBeChecked();
});

test("a request sent before the documents first showed names none, and shows no picker while it is unclear", async () => {
  documents = () => new Promise(() => {});
  await openForm({ loaded: false });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  send();
  expect(await screen.findByRole("button", { name: "Check this request" })).toBeEnabled();
  expect(sent()).not.toHaveProperty("attachment_document_ids");
  expect(screen.queryByText("Documents to attach (optional)")).not.toBeInTheDocument();
});

test("a request that is unclear again after a resend is checked again before another", async () => {
  await openForm();
  const read = api.get.getMockImplementation();
  api.get.mockImplementation(async (path) => (path.includes("/receipts/") ? { data: { state: "unknown" } } : read(path)));
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error"));
  send();
  fireEvent.click(await screen.findByRole("button", { name: "Check this request" }));
  fireEvent.click(await screen.findByRole("button", { name: "Send it again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "Check this request" })).toBeEnabled());
  expect(screen.queryByRole("button", { name: "Send it again" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Close" })).not.toBeInTheDocument();
  expect(sent(1)).toEqual(sent(0));
});

test("nothing says the request can go without documents while a send is unclear", async () => {
  documents = () => Promise.reject(failure(500));
  await openForm();
  expect(picker()).toHaveTextContent("You can send this request without them.");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  send();
  expect(await screen.findByRole("button", { name: "Check this request" })).toBeEnabled();
  expect(picker()).not.toHaveTextContent("You can send this request without them.");
});

test("a reader who sees no picker sees none while a send is unclear either", async () => {
  documents = () => Promise.reject(failure(404, "Horse not found"));
  await openForm();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  send();
  expect(await screen.findByRole("button", { name: "Check this request" })).toBeEnabled();
  expect(screen.queryByText("Documents to attach (optional)")).not.toBeInTheDocument();
});

test("an unclear request can't be closed while it is being checked again", async () => {
  await openForm();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  send();
  const check = await screen.findByRole("button", { name: "Check this request" });
  const read = api.get.getMockImplementation(); let answer;
  api.get.mockImplementation((path) => (path.includes("/receipts/") ? new Promise((resolve) => { answer = resolve; }) : read(path)));
  fireEvent.click(check);
  await act(async () => answer({ data: { state: "unknown" } }));
  expect(screen.getByRole("button", { name: "Close" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Check this request" }));
  expect(screen.getByRole("button", { name: "Close" })).toBeDisabled();
  await act(async () => answer({ data: { state: "unknown" } }));
});

test("closing the form and opening it again starts with nothing chosen", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  expect(await screen.findByRole("checkbox", { name: /Paper a/ })).not.toBeChecked();
});

test("a lessee who may list the documents can attach the ones they uploaded", async () => {
  mockActor = { id: "lessee-1", role: "trainer", barn_id: "barn" };
  services = () => ({ data: { items: [], asking_as: "lessee" } });
  documents = () => ({ data: { items: [doc("a"), doc("mine", { uploaded_by_user_id: "lessee-1" })], can_upload: false } });
  await openForm();
  expect(boxes()).toHaveLength(1);
  fireEvent.click(box(/Paper mine/));
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack({ requested_as: "lessee" }) } });
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(sent().attachment_document_ids).toEqual(["mine"]);
});
