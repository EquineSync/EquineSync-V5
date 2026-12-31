// FF-26-R006, the provider's side: handing documents to named people (routes/provider_documents.py).
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const HANDOFFS = "/service-provider/document-handoffs";
const DOCUMENTS = "/service-provider/documents";
const PEOPLE = "/service-provider/messages/recipients";
const HORSES = [{ id: "h1", name: "Comet" }, { id: "h2", name: "Dart" }];
const handoff = (over = {}) => ({ id: "pdh1", horse_id: "h1", horse_name: "Comet", barn_id: "b1", purpose: "visit_results",
  purpose_note: null, document_ids: ["d1", "d4"], recipient_user_ids: ["o1"], status: "active",
  created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null, openable_documents: 2, ...over });
const doc = (id, over = {}) => ({ id, horse_id: "h1", horse_name: "Comet", barn_id: "b1", provider_user_id: "p1", provider_name: "Dr Avery",
  kind: "vet_report", title: `Report ${id}`, filename: `${id}.pdf`, mime_type: "application/pdf", byte_size: 48213, status: "uploaded",
  sha256: "9f2c".repeat(16), created_at: "2026-12-08T09:00:00+00:00", uploaded_at: "2026-12-08T09:01:00+00:00", archived_at: null, ...over });
const DOCS_H1 = [doc("d1"), doc("d2", { kind: "invoice_attachment" }), doc("d3", { status: "upload_pending", sha256: null, uploaded_at: null }), doc("d4", { title: "farrier.pdf", filename: "farrier.pdf" })];
const PEOPLE_H1 = [
  { user_id: "o1", name: "Olive Owner", role: "horse_owner", relation: "owner" },
  { user_id: "g1", name: "Gail Guardian", role: "horse_owner", relation: "guardian_of_owner" },
  { user_id: "t1", name: "Tess Trainer", role: "trainer", relation: "trainer" },
];
// With no words of its own, a status carries the body the server (or the gateway in front of it) sends with it.
const BODY = { 401: { detail: "Session ended" }, 403: { detail: "Service provider account required" }, 404: { detail: "Not found" },
  500: "Internal Server Error", 502: "<html><body><h1>502 Bad Gateway</h1></body></html>" };
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: detail === undefined ? BODY[status] : { detail } } });
// The documents answer carries the kinds, and the people answer the horse it is for (routes/provider_documents.py, provider_messaging.py).
const KINDS = ["vet_report", "farrier_report", "lab_result", "treatment_plan", "invoice_attachment", "other"];
const docsAnswer = (items) => ({ data: { items, kinds: KINDS } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

function serve({ handoffs = [handoff()], documents = () => Promise.resolve(docsAnswer(DOCS_H1)), people = PEOPLE_H1 } = {}) {
  api.get.mockImplementation((url, config) => {
    if (url === HANDOFFS) return Promise.resolve({ data: { items: handoffs, purposes: ["visit_results", "certificate", "care_instructions", "follow_up", "other"] } });
    if (url === DOCUMENTS) return documents(config?.params?.horse_id);
    if (url === PEOPLE) return Promise.resolve({ data: { horse: { ...HORSES.find((h) => h.id === config?.params?.horse_id), barn_id: "b1" }, recipients: people } });
    return Promise.reject(refused(404));
  });
}
const reads = (path) => api.get.mock.calls.filter(([url]) => url === path);
const show = (props = {}) => render(<ProviderDocumentHandoffsCard granted messagingGranted horses={HORSES} {...props} />);

beforeEach(() => { jest.clearAllMocks(); });

describe("where the plan or the switch leaves it off, nothing new shows", () => {
  // A provider keeps the handoffs already made when the account stops granting document uploads, so the list is read
  // either way (ProviderDocumentHandoffsCard.withoutCapability.test.jsx has the case with handoffs in it).
  test("without the document uploads capability the handoffs are read once and, with none, nothing shows", async () => {
    serve({ handoffs: [] });
    const { container } = show({ granted: false });
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(HANDOFFS, {}));
    await settle();
    expect(api.get).toHaveBeenCalledTimes(1);
    expect(container).toBeEmptyDOMElement();
  });

  test.each([
    ["a 404 (the switch is off)", () => Promise.reject(refused(404))],
    ["a refusal", () => Promise.reject(refused(403))],
    ["a server error", () => Promise.reject(refused(500))],
    ["a lost connection", () => Promise.reject(new Error("Network Error"))],
    ["an answer that is not a list", () => Promise.resolve({ data: {} })],
  ])("%s on the first read shows nothing", async (_, answer) => {
    api.get.mockImplementation(answer);
    const { container } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(HANDOFFS, {}));
    await settle();
    expect(container).toBeEmptyDOMElement();
    expect(reads(DOCUMENTS)).toHaveLength(0);
  });
});

test("the card lists handoffs with words for their status, and reads no documents until a horse is chosen", async () => {
  serve({ handoffs: [handoff(), handoff({ id: "pdh2", horse_id: "h2", horse_name: "Dart", purpose: "other", purpose_note: "Insurance form",
    document_ids: ["d9"], recipient_user_ids: ["o1", "t1"], status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00",
    openable_documents: null })] });
  show();
  const card = await screen.findByTestId("provider-document-handoffs");
  expect(card).toHaveTextContent("Nobody is notified.");
  expect(card).toHaveTextContent("If your access to a horse ends, its handoffs stay in this list so you can still withdraw them; until you do, their recipients keep them.");
  const active = within(card).getByTestId("provider-document-handoff-pdh1");
  expect(active).toHaveTextContent("Comet · Visit results");
  expect(active).toHaveTextContent("2 documents · to 1 person");
  expect(within(active).getByTestId("provider-document-handoff-status-pdh1")).toHaveTextContent("Active");
  expect(within(active).getByTestId("provider-document-handoff-withdraw-pdh1")).toBeInTheDocument();
  const gone = within(card).getByTestId("provider-document-handoff-pdh2");
  expect(gone).toHaveTextContent("Dart · Other: Insurance form");
  expect(gone).toHaveTextContent("1 document · to 2 people");
  expect(within(gone).getByTestId("provider-document-handoff-status-pdh2")).toHaveTextContent(/^Withdrawn /);
  expect(within(gone).queryByRole("button")).toBeNull();
  expect(reads(DOCUMENTS)).toHaveLength(0);
  expect(reads(PEOPLE)).toHaveLength(0);
});

test("with no handoffs the card says so", async () => {
  serve({ handoffs: [] });
  show();
  expect(await screen.findByTestId("provider-document-handoffs-none")).toHaveTextContent("No documents handed off yet.");
});

test("choosing a horse offers only its uploaded documents and the people messaging lists, guardians left out", async () => {
  serve({ handoffs: [] });
  api.post.mockResolvedValueOnce({ data: handoff({ id: "pdh9", document_ids: ["d1", "d4"], recipient_user_ids: ["t1"], purpose: "other", purpose_note: "Shoeing notes" }) });
  show();
  const form = await screen.findByTestId("provider-document-handoff-form");
  const submit = within(form).getByTestId("provider-document-handoff-submit");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(DOCUMENTS, { params: { horse_id: "h1" } }));
  expect(api.get).toHaveBeenCalledWith(PEOPLE, { params: { horse_id: "h1" } });
  const docs = await within(form).findByTestId("provider-document-handoff-documents");
  expect(within(docs).getAllByRole("checkbox").map((box) => box.parentElement.textContent)).toEqual(["Report d1", "farrier.pdf"]);
  const people = await within(form).findByTestId("provider-document-handoff-recipients");
  expect(within(people).getAllByRole("checkbox").map((box) => box.parentElement.textContent)).toEqual(["Olive Owner (owner)", "Tess Trainer (trainer)"]);
  fireEvent.click(within(docs).getByRole("checkbox", { name: "Report d1" }));
  fireEvent.click(within(docs).getByRole("checkbox", { name: "farrier.pdf" }));
  fireEvent.click(within(people).getByRole("checkbox", { name: "Tess Trainer (trainer)" }));
  fireEvent.change(within(form).getByLabelText("What they are for"), { target: { value: "other" } });
  expect(submit).toBeDisabled();   // "Other" needs words
  fireEvent.change(within(form).getByLabelText("Say what they are for"), { target: { value: " Shoeing notes " } });
  expect(submit).toBeEnabled();
  fireEvent.click(submit);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(HANDOFFS, { horse_id: "h1", document_ids: ["d1", "d4"],
    recipient_user_ids: ["t1"], purpose: "other", purpose_note: "Shoeing notes", request_id: expect.any(String) }, {}));
  expect(await screen.findByTestId("provider-document-handoff-pdh9")).toHaveTextContent("Comet · Other: Shoeing notes");
  expect(toast.success).toHaveBeenCalledWith("Documents handed off for Comet.");
  expect(within(form).getByLabelText("Horse")).toHaveValue("");
});

test("an answer about a horse no longer chosen is not shown", async () => {
  const held = {};
  serve({ handoffs: [], documents: (horse) => new Promise((resolve) => { held[horse] = resolve; }) });
  show();
  const form = await screen.findByTestId("provider-document-handoff-form");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h2" } });
  await act(async () => { held.h2(docsAnswer([doc("d7", { horse_id: "h2", horse_name: "Dart", title: "Dart's report" })])); });
  await act(async () => { held.h1(docsAnswer(DOCS_H1)); });
  const docs = within(form).getByTestId("provider-document-handoff-documents");
  expect(within(docs).getAllByRole("checkbox").map((box) => box.parentElement.textContent)).toEqual(["Dart's report"]);
});

test("a horse with no documents to hand off, or whose documents cannot be read, says so", async () => {
  let fail = true;
  serve({ handoffs: [], documents: (horse) => (horse === "h2" ? Promise.resolve(docsAnswer([]))
    : fail ? Promise.reject(refused(502)) : Promise.resolve(docsAnswer(DOCS_H1))) });
  show();
  const form = await screen.findByTestId("provider-document-handoff-form");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h2" } });
  expect(await within(form).findByTestId("provider-document-handoff-no-documents"))
    .toHaveTextContent("You have no uploaded documents on this horse that can be handed off.");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  const failed = await within(form).findByTestId("provider-document-handoff-documents-failed");
  fail = false;
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  expect(await within(form).findByRole("checkbox", { name: "Report d1" })).toBeInTheDocument();
});

test("without the messaging capability nobody can be named, so nothing can be handed off", async () => {
  serve({ handoffs: [] });
  show({ messagingGranted: false });
  const form = await screen.findByTestId("provider-document-handoff-form");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  expect(await within(form).findByTestId("provider-document-handoff-no-messaging"))
    .toHaveTextContent("which your plan does not include now, so documents cannot be handed off here.");
  await settle();
  expect(reads(PEOPLE)).toHaveLength(0);
  expect(within(form).getByTestId("provider-document-handoff-submit")).toBeDisabled();
});

test("a refused handoff shows the server's words; one with no answer reads the card again", async () => {
  serve({ handoffs: [] });
  api.post.mockRejectedValueOnce(refused(409, "A recipient's account is not active.")).mockRejectedValueOnce(new Error("Network Error"));
  show();
  const form = await screen.findByTestId("provider-document-handoff-form");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Report d1" }));
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Olive Owner (owner)" }));
  fireEvent.change(within(form).getByLabelText("What they are for"), { target: { value: "certificate" } });
  fireEvent.click(within(form).getByTestId("provider-document-handoff-submit"));
  expect(await within(form).findByTestId("provider-document-handoff-error")).toHaveTextContent("A recipient's account is not active.");
  const before = reads(HANDOFFS).length;
  fireEvent.click(within(form).getByTestId("provider-document-handoff-submit"));
  await waitFor(() => expect(within(form).getByTestId("provider-document-handoff-error"))
    .toHaveTextContent("No answer came back, so your handoffs have been read again. Check whether this was saved before saving again."));
  await waitFor(() => expect(reads(HANDOFFS)).toHaveLength(before + 1));
});

// Where the minor-sender rule is off, provider messaging lists a minor like anyone else and nothing in its answer says
// they are one (useProviderRecipients.js), so the form can offer a minor. The server refuses, and what it says names
// nobody the form does not offer: a guardian cannot be chosen here.
test("a minor chosen as a recipient is refused in the server's words, which point to nobody the form does not offer", async () => {
  serve({ handoffs: [] });
  api.post.mockRejectedValueOnce(refused(422, "Documents are not handed to a minor or to a student whose age is not recorded."));
  show();
  const form = await screen.findByTestId("provider-document-handoff-form");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Report d1" }));
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Olive Owner (owner)" }));
  fireEvent.change(within(form).getByLabelText("What they are for"), { target: { value: "certificate" } });
  fireEvent.click(within(form).getByTestId("provider-document-handoff-submit"));
  const error = await within(form).findByTestId("provider-document-handoff-error");
  expect(error.textContent).toBe("Documents are not handed to a minor or to a student whose age is not recorded.");
  expect(within(form).queryByRole("checkbox", { name: /Gail Guardian/ })).toBeNull();
  expect(within(form).getByRole("checkbox", { name: "Olive Owner (owner)" })).toBeChecked();   // the choices are kept
});

test("withdrawing asks first, then shows the handoff as withdrawn", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: handoff({ status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00", openable_documents: null }) });
  show();
  fireEvent.click(await screen.findByTestId("provider-document-handoff-withdraw-pdh1"));
  const confirm = screen.getByTestId("provider-document-handoff-confirm-pdh1");
  expect(confirm).toHaveTextContent("Its recipients will no longer see it or open its documents here, and it cannot be undone.");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(within(confirm).getByTestId("provider-document-handoff-withdraw-yes-pdh1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${HANDOFFS}/pdh1/withdraw`, {}, {}));
  await waitFor(() => expect(screen.getByTestId("provider-document-handoff-status-pdh1")).toHaveTextContent(/^Withdrawn /));
  expect(screen.queryByTestId("provider-document-handoff-withdraw-pdh1")).toBeNull();
});

test("a withdraw the server refuses says why and keeps the handoff as it was", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, "This handoff changed. Reload it and try again."));
  show();
  fireEvent.click(await screen.findByTestId("provider-document-handoff-withdraw-pdh1"));
  fireEvent.click(screen.getByTestId("provider-document-handoff-withdraw-yes-pdh1"));
  expect(await screen.findByTestId("provider-document-handoff-error-pdh1")).toHaveTextContent("This handoff changed. Reload it and try again.");
  expect(screen.getByTestId("provider-document-handoff-status-pdh1")).toHaveTextContent("Active");
});

// Archiving a document (the documents card above this one) ends its recipients' reading of it: the recipient's list
// and download leave an archived document out (core/provider_document_handoffs.py: _documents). So does the horse
// leaving the barn the handoff was made in (_connected).
test("the card says what ends a recipient's reading, archiving the document included", async () => {
  serve();
  show();
  const card = await screen.findByTestId("provider-document-handoffs");
  expect(card).toHaveTextContent("They can open a document only while you keep the handoff, you have not archived the document, the horse is still at the barn it was at when you made the handoff, and they are still one of those people.");
  expect(card).not.toHaveTextContent("they stay connected to the horse");
});
