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
let documents, services;
const reads = () => api.get.mock.calls.filter(([path]) => path === DOCUMENTS);

beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
  documents = () => ({ data: { items: [doc("a"), doc("b")] } });
  services = () => ({ data: { items: [], asking_as: "owner" } });
  api.get.mockImplementation(async (path) => {
    if (path === LIST) return { data: { items: [] } };
    if (path === SERVICES) return services();
    if (path === DOCUMENTS) return documents();
    throw failure(404, "Not Found");
  });
});

async function openForm() {
  render(<OwnerChangeRequests horseId="horse" />);
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  fireEvent.change(await screen.findByRole("textbox", { name: "Details" }), { target: { value: "See the paper" } });
  await act(async () => {});
}
const picker = () => screen.getByRole("group", { name: "Documents to attach (optional)" });
const boxes = () => within(picker()).queryAllByRole("checkbox");
const box = (name) => within(picker()).getByRole("checkbox", { name });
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
  documents = () => ({ data: { items: [doc("a"), doc("x", over)] } });
  await openForm();
  expect(boxes()).toHaveLength(1);
  expect(box(/Paper a/)).toBeInTheDocument();
});

test("five is the most: the others can't be chosen until one is unchosen", async () => {
  documents = () => ({ data: { items: ["a", "b", "c", "d", "e", "f"].map((id) => doc(id)) } });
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
  documents = () => ({ data: { items: [doc("a", { title: "Coggins / EIA result" }), doc("b", { title: "Coggins / EIA result", issued_at: null }), doc("c", { title: "Spring papers" }),
    doc("d", { title: null, kind_label: "Vaccination certificate", issued_at: null, uploaded_at: null })] } });
  await openForm();
  expect(boxes().map((input) => input.closest("label").textContent.trim())).toEqual(["Coggins / EIA result, issued Nov 1, 2026", "Coggins / EIA result, added Nov 3, 2026",
    "Spring papers, Coggins / EIA result, issued Nov 1, 2026", "Vaccination certificate"]);
});

test("who sees a document is said beside the choices", async () => {
  await openForm();
  expect(picker()).toHaveAccessibleDescription("Choose up to 5 that you uploaded. Attaching a document gives no one new access to it.");
});

test("with nothing to attach the form says so and still sends", async () => {
  documents = () => ({ data: { items: [doc("x", { uploaded_by_user_id: "vet" })] } });
  await openForm();
  expect(boxes()).toHaveLength(0);
  expect(picker()).toHaveTextContent("There is nothing to attach yet. You can attach documents you uploaded for this horse.");
  expect(picker()).not.toHaveTextContent("Choose up to 5");
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test.each([403, 404])("a reader who can't list this horse's documents (%s) sees no picker", async (status) => {
  documents = () => Promise.reject(failure(status, "Horse not found"));
  await openForm();
  expect(screen.queryByText("Documents to attach (optional)")).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test.each([["an error", () => Promise.reject(failure(500))], ["an answer that is no list", () => ({ data: {} })]])("%s says the documents didn't load, and can be tried again", async (_, answer) => {
  documents = answer;
  await openForm();
  expect(within(picker()).getByRole("alert")).toHaveTextContent("Your documents could not be loaded. You can send this request without them.");
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
  documents = () => ({ data: { items: [doc("a")] } });
  fireEvent.click(within(picker()).getByRole("button", { name: "Try again" }));
  expect(await within(picker()).findByRole("checkbox", { name: /Paper a/ })).toBeInTheDocument();
  expect(within(picker()).queryByRole("alert")).not.toBeInTheDocument();
});

test("while they load, the form says so and can be sent", async () => {
  documents = () => new Promise(() => {});
  await openForm();
  expect(within(picker()).getByRole("status")).toHaveTextContent("Loading your documents…");
  expect(picker()).not.toHaveTextContent("There is nothing to attach yet.");
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
});

test("a chosen document that can't be attached any more is taken off, and the form says nothing was recorded", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/)); fireEvent.click(box(/Paper b/));
  documents = () => ({ data: { items: [doc("b")] } });   // "a" was replaced by a correction since the list was read
  api.post.mockRejectedValueOnce(failure(422, { code: "care_request_bad_attachment", message: "Attach only this horse's documents that you uploaded." }));
  send();
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent(
    "A document you chose can't be attached any more, so it was taken off. Nothing was recorded. Check your request and send it again.");
  expect(boxes()).toHaveLength(1);
  expect(box(/Paper b/)).toBeChecked();
  api.post.mockResolvedValueOnce({ data: { replayed: false, request: sentBack() } });
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(sent(1).attachment_document_ids).toEqual(["b"]);
});

test("a second send waits until the documents have been read again", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  let answer; documents = () => new Promise((resolve) => { answer = resolve; });
  api.post.mockRejectedValueOnce(failure(422, { code: "care_request_bad_attachment", message: "Attach only this horse's documents that you uploaded." }));
  send();
  await waitFor(() => expect(reads()).toHaveLength(2));
  await act(async () => {});
  expect(screen.queryByRole("button", { name: "Send request" })?.disabled ?? true).toBe(true);
  await act(async () => answer({ data: { items: [] } }));
  expect(screen.getByRole("button", { name: "Send request" })).toBeEnabled();
  expect(boxes()).toHaveLength(0);
});

test("when the documents can't be read again, none stays chosen unseen and the server's own words show", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  documents = () => Promise.reject(failure(500));
  api.post.mockRejectedValueOnce(failure(422, { code: "care_request_bad_attachment", message: "Attach only this horse's documents that you uploaded." }));
  send();
  expect(await screen.findByTestId("owner-change-request-error")).toHaveTextContent("Attach only this horse's documents that you uploaded.");
  expect(within(picker()).getByRole("alert")).toHaveTextContent("Your documents could not be loaded.");
  documents = () => ({ data: { items: [doc("a")] } });
  fireEvent.click(within(picker()).getByRole("button", { name: "Try again" }));
  expect(await within(picker()).findByRole("checkbox", { name: /Paper a/ })).not.toBeChecked();
});

test("a refusal while every chosen document can still be attached shows the server's own words and keeps the choices", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  api.post.mockRejectedValueOnce(failure(422, { code: "care_request_bad_attachment", message: "Attach only this horse's documents that you uploaded." }));
  send();
  await waitFor(() => expect(reads()).toHaveLength(2));
  await act(async () => {});
  expect(screen.getByTestId("owner-change-request-error")).toHaveTextContent("Attach only this horse's documents that you uploaded.");
  expect(box(/Paper a/)).toBeChecked();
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
  api.get.mockImplementationOnce(async () => ({ data: { state: "unknown", request: null } }));
  fireEvent.click(screen.getByRole("button", { name: "Check this request" }));
  fireEvent.click(await screen.findByRole("button", { name: "Send it again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(sent(1)).toEqual(sent(0));
  expect(sent(1).attachment_document_ids).toEqual(["b", "a"]);
});

test("closing the form and opening it again starts with nothing chosen", async () => {
  await openForm();
  fireEvent.click(box(/Paper a/));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(await screen.findByTestId("owner-change-request-open"));
  expect(await screen.findByRole("checkbox", { name: /Paper a/ })).not.toBeChecked();
});
