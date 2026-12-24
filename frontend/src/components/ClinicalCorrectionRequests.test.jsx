// FF-06-R008-B: the owner side asks for a correction where the server says it may, with a file if it has one; staff
// answer it through R008-A's own forms, opened from the request; My Requests keeps the receipt. With the switch off
// every read is a 404 and nothing is drawn.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { api } from "../lib/api";
import { putToIntent, sha256Hex } from "../lib/uploads";
import {
  AskForCorrection, ClinicalAskProvider, ClinicalRequestReceipts, RowCorrectionRequests, StaffCorrectionRequestsProvider,
} from "./ClinicalCorrectionRequests";
import { INJURY_FIELDS, VET_FIELDS } from "./ClinicalCorrection";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn(), sha256Hex: jest.fn() }));

const injury = { id: "i1", horse_id: "h1", title: "Heel cut", description: "Small cut", status: "active", severity: "mild" };
const waiting = { id: "ccr_1", collection: "injuries", record_id: "i1", kind: "typed_wrong", status: "pending",
  words: "Waiting for the barn", reason: "It was a bruise", changes: { title: "Heel bruise" }, attachments: [] };
const notFound = () => Promise.reject({ response: { status: 404 } });

const owner = (ui, answer) => {
  api.get.mockImplementation((url) => (url === "/horses/h1/clinical-correction-requests" ? answer() : notFound()));
  return render(<ClinicalAskProvider horseId="h1">{ui}</ClinicalAskProvider>);
};

beforeEach(() => { jest.clearAllMocks(); api.post.mockResolvedValue({ data: { request: { words: "Waiting for the barn" } } }); });

test("nothing is offered while the server says no, or with the switch off", async () => {
  const { unmount } = owner(<AskForCorrection row={injury} collection="injuries" />, notFound);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("correction-ask-i1")).toBeNull();
  expect(screen.queryByTestId("correction-ask-failed")).toBeNull();   // the switch off says nothing
  unmount();
  owner(<AskForCorrection row={injury} collection="injuries" />, async () => ({ data: { can_ask: false, requests: [] } }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByTestId("correction-ask-i1")).toBeNull();
});

test("the owner asks with only what changed, and then reads the request instead of the button", async () => {
  let asked = false;
  owner(<AskForCorrection row={injury} collection="injuries" />,
    async () => ({ data: { can_ask: true, requests: asked ? [waiting] : [] } }));
  fireEvent.click(await screen.findByTestId("correction-ask-i1"));
  fireEvent.change(screen.getByTestId("correction-ask-field-title"), { target: { value: "Heel bruise" } });
  fireEvent.change(screen.getByTestId("correction-ask-reason"), { target: { value: "It was a bruise" } });
  asked = true;
  fireEvent.click(screen.getByTestId("correction-ask-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horses/h1/clinical-correction-requests");
  expect(body).toMatchObject({ collection: "injuries", record_id: "i1", kind: "typed_wrong", reason: "It was a bruise" });
  expect(body.changes).toEqual({ title: "Heel bruise" });   // only what changed
  expect(body.operation_id).toMatch(/^[A-Za-z0-9_-]{8,80}$/);
  expect(await screen.findByTestId("correction-asked-i1")).toHaveTextContent("Correction asked · Waiting for the barn");
  fireEvent.click(screen.getByTestId("correction-withdraw-ccr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/clinical-correction-requests/ccr_1/withdraw"));
});

test("a file goes up the message-attachment way, confirmed once, and the request names it", async () => {
  sha256Hex.mockResolvedValue("a".repeat(64));
  putToIntent.mockResolvedValue(undefined);
  api.post.mockImplementation(async (url) => {
    if (url === "/messages/attachments/upload-intent") return { data: { attachment: { id: "att_1" }, upload: { upload_method: "PUT" } } };
    return { data: { request: { words: "Waiting for the barn" } } };
  });
  owner(<AskForCorrection row={injury} collection="injuries" />, async () => ({ data: { can_ask: true, requests: [] } }));
  fireEvent.click(await screen.findByTestId("correction-ask-i1"));
  fireEvent.change(screen.getByTestId("correction-ask-kind"), { target: { value: "marking" } });
  fireEvent.change(screen.getByTestId("correction-ask-state"), { target: { value: "duplicate" } });
  fireEvent.change(screen.getByTestId("correction-ask-reason"), { target: { value: "Entered twice" } });
  const file = new File(["%PDF"], "invoice.pdf", { type: "application/pdf" });
  fireEvent.change(screen.getByTestId("correction-ask-file"), { target: { files: [file] } });
  fireEvent.click(screen.getByTestId("correction-ask-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[0]).toEqual(["/messages/attachments/upload-intent", { filename: "invoice.pdf", mime_type: "application/pdf", byte_size: 4 }]);
  expect(putToIntent).toHaveBeenCalledWith({ upload_method: "PUT" }, file);
  expect(api.post.mock.calls[1]).toEqual(["/messages/attachments/att_1/confirm", { byte_size: 4, sha256: "a".repeat(64) }]);
  expect(api.post.mock.calls[2][1]).toMatchObject({ kind: "marking", state: "duplicate", attachment_ids: ["att_1"] });
  expect(api.post.mock.calls[2][1]).not.toHaveProperty("changes");
});

test("a provider's result is asked about by the version the owner read", async () => {
  owner(<AskForCorrection row={{ id: "visit_1" }} collection="provider_visits" resultVersion={2} />,
    async () => ({ data: { can_ask: true, requests: [] } }));
  fireEvent.click(await screen.findByTestId("correction-ask-visit_1"));
  expect(screen.queryByTestId("correction-ask-kind")).toBeNull();
  fireEvent.change(screen.getByTestId("correction-ask-reason"), { target: { value: "Not given today" } });
  fireEvent.click(screen.getByTestId("correction-ask-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({ collection: "provider_visits", record_id: "visit_1", result_version: 2 });
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("kind");
});

const staff = (requests, row = { ...injury, can_correct: true }, fields = INJURY_FIELDS, kind = "injuries") => {
  api.get.mockImplementation((url) => (url === "/clinical-correction-requests" ? Promise.resolve({ data: { requests } }) : notFound()));
  return render(<StaffCorrectionRequestsProvider>
    <RowCorrectionRequests row={row} kind={kind} fields={fields} replacements={[]} onSaved={jest.fn()} />
  </StaffCorrectionRequestsProvider>);
};
const forStaff = { ...waiting, requested_by_name: "Owner O", requested_as: "guardian", can_decide: true, changed_since: false,
  can_apply: "all", attachments: [{ id: "att_1", filename: "photo.pdf" }] };

test("staff read who asked, what and why, and correct from it: the form starts from the asked values", async () => {
  staff([forStaff]);
  const item = await screen.findByTestId("correction-request-ccr_1");
  expect(item).toHaveTextContent("Correction asked by Owner O (guardian of the minor owner)");
  expect(item).toHaveTextContent("Title: Heel bruise");
  expect(item).toHaveTextContent("Their reason: It was a bruise");
  expect(screen.getByTestId("correction-request-file-att_1")).toHaveTextContent("photo.pdf");
  fireEvent.click(screen.getByTestId("correction-request-correct-ccr_1"));
  expect(screen.getByTestId("correction-field-title")).toHaveValue("Heel bruise");
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "The photo shows a bruise" } });
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0]).toEqual(["/injuries/i1/correction", {
    version: 0, changes: { title: "Heel bruise" }, reason: "The photo shows a bruise", request_id: "ccr_1" }]);
});

test("a vet record's correction from a request cites the request's own file as its evidence", async () => {
  const vet = { id: "v1", horse_id: "h1", title: "Lameness exam", date: "2026-11-02", can_correct: true };
  staff([{ ...forStaff, collection: "vet_records", record_id: "v1" }], vet, VET_FIELDS, "vet-records");
  fireEvent.click(await screen.findByTestId("correction-request-correct-ccr_1"));
  expect(screen.getByTestId("correction-evidence")).toHaveValue("/api/clinical-correction-requests/ccr_1/evidence/att_1");
});

test("a marking request opens the marking form at the asked state, and declining needs words", async () => {
  staff([{ ...forStaff, kind: "marking", state: "duplicate", changes: undefined }]);
  expect(await screen.findByTestId("correction-request-ccr_1")).toHaveTextContent("Mark it as duplicate");
  expect(screen.queryByTestId("correction-request-correct-ccr_1")).toBeNull();
  fireEvent.click(screen.getByTestId("correction-request-mark-ccr_1"));
  expect(screen.getByTestId("marking-state")).toHaveValue("duplicate");
  fireEvent.click(screen.getByText("Cancel"));
  fireEvent.click(screen.getByTestId("correction-request-decline-ccr_1"));
  fireEvent.change(screen.getByTestId("correction-decline-explanation"), { target: { value: "It wasn't a duplicate" } });
  fireEvent.click(screen.getByTestId("correction-decline-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/clinical-correction-requests/ccr_1/decline", { explanation: "It wasn't a duplicate" }));
});

test("a request nobody here can review is listed with its words and nothing to do", async () => {
  staff([{ ...forStaff, kind: "finding", status: "unresolved", can_decide: false, words: "The vet who wrote this isn't on EquineSync" }]);
  expect(await screen.findByTestId("correction-request-words-ccr_1")).toHaveTextContent("isn't on EquineSync");
  expect(screen.queryByTestId("correction-request-decline-ccr_1")).toBeNull();
  expect(screen.queryByTestId("correction-request-mark-ccr_1")).toBeNull();
});

test("My Requests lists each correction asked for with its words, and nothing with the switch off", async () => {
  api.get.mockResolvedValueOnce({ data: { requests: [{ ...waiting, horse_name: "Comet", created_at: "2026-11-23" }] } });
  const { unmount } = render(<ClinicalRequestReceipts />);
  expect(await screen.findByTestId("clinical-receipt-ccr_1")).toHaveTextContent("An injury · Comet");
  expect(screen.getByTestId("clinical-receipt-words-ccr_1")).toHaveTextContent("Waiting for the barn");
  unmount();
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  render(<ClinicalRequestReceipts />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByTestId("clinical-receipts")).toBeNull();
});

test("on the owner's health section, each vet record and injury may be asked about, and nothing else", async () => {
  const { OwnerCareSection } = jest.requireActual("./OwnerCareDetails");
  owner(<OwnerCareSection name="health" sections={{ health: {
    medications: [{ id: "m1", name: "Bute" }],
    vet_records_recent: [{ id: "v1", title: "Lameness exam", date: "2026-11-02" }],
    injuries_active: [{ id: "i1", title: "Heel cut", status: "active" }],
  } }} />, async () => ({ data: { can_ask: true, requests: [] } }));
  expect(await screen.findByTestId("correction-ask-v1")).toBeInTheDocument();
  expect(screen.getByTestId("correction-ask-i1")).toBeInTheDocument();
  expect(screen.queryByTestId("correction-ask-m1")).toBeNull();
  fireEvent.click(screen.getByTestId("correction-ask-v1"));
  expect(screen.getByTestId("correction-ask-kind")).toHaveTextContent("The vet's finding is wrong");
});

test("a request's file opens through the api client's own route, as the server serves it", async () => {
  URL.createObjectURL = jest.fn(() => "blob:evidence");
  URL.revokeObjectURL = jest.fn();
  staff([forStaff]);
  api.get.mockImplementation((url) => (url === "/clinical-correction-requests" ? Promise.resolve({ data: { requests: [forStaff] } })
    : Promise.resolve({ data: new Blob(["%PDF"]) })));
  fireEvent.click(await screen.findByTestId("correction-request-file-att_1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/clinical-correction-requests/ccr_1/evidence/att_1", { responseType: "blob" }));
  expect(URL.createObjectURL).toHaveBeenCalled();
});

test("a request nobody can review shows its words and leaves the entry open to another request", async () => {
  const finding = { ...waiting, status: "unresolved", kind: "finding", words: "The vet who wrote this isn't on EquineSync" };
  owner(<AskForCorrection row={injury} collection="injuries" />, async () => ({ data: { can_ask: true, requests: [finding] } }));
  expect(await screen.findByTestId("correction-asked-i1")).toHaveTextContent("isn't on EquineSync");
  expect(screen.queryByTestId("correction-withdraw-ccr_1")).toBeNull();
  expect(screen.getByTestId("correction-ask-i1")).toHaveTextContent("Ask for another correction");
});

test("nothing is offered on an entry already marked, which can't be changed", async () => {
  owner(<AskForCorrection row={{ ...injury, correction_state: "duplicate" }} collection="injuries" />,
    async () => ({ data: { can_ask: true, requests: [] } }));
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("correction-ask-i1")).toBeNull();
});

test("staff read a failed request list as failed, with a retry, never as none", async () => {
  let fail = true;
  api.get.mockImplementation((url) => (url === "/clinical-correction-requests"
    ? (fail ? Promise.reject({ response: { status: 500 } }) : Promise.resolve({ data: { requests: [forStaff] } }))
    : notFound()));
  render(<StaffCorrectionRequestsProvider>
    <RowCorrectionRequests row={{ ...injury, can_correct: true }} kind="injuries" fields={INJURY_FIELDS} replacements={[]} />
  </StaffCorrectionRequestsProvider>);
  const failedRead = await screen.findByTestId("correction-requests-failed");
  fail = false;
  fireEvent.click(within(failedRead).getByText("Try again"));
  expect(await screen.findByTestId("correction-request-ccr_1")).toBeInTheDocument();
  expect(screen.queryByTestId("correction-requests-failed")).toBeNull();
});

test("the switch off says nothing on the staff screens", async () => {
  staff([]);
  api.get.mockImplementation(() => notFound());
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("correction-requests-failed")).toBeNull();
});

test("the ask form asks only what the owner changed, though the page refreshed while it was open", async () => {
  const providers = (row) => <AskForCorrection row={row} collection="injuries" />;
  const { rerender } = owner(providers(injury), async () => ({ data: { can_ask: true, requests: [] } }));
  fireEvent.click(await screen.findByTestId("correction-ask-i1"));
  rerender(<ClinicalAskProvider horseId="h1">{providers({ ...injury, severity: "severe" })}</ClinicalAskProvider>);
  fireEvent.change(screen.getByTestId("correction-ask-field-title"), { target: { value: "Heel bruise" } });
  fireEvent.change(screen.getByTestId("correction-ask-reason"), { target: { value: "A bruise" } });
  fireEvent.click(screen.getByTestId("correction-ask-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].changes).toEqual({ title: "Heel bruise" });
});

test("an open ask form stays with its own entry when the health list reorders", async () => {
  const { OwnerCareSection } = jest.requireActual("./OwnerCareDetails");
  const health = (rows) => <OwnerCareSection name="health" sections={{ health: { injuries_active: rows } }} />;
  const first = { id: "i1", title: "Heel cut", status: "active" };
  const second = { id: "i2", title: "Hock scrape", status: "active" };
  const { rerender } = owner(health([first, second]), async () => ({ data: { can_ask: true, requests: [] } }));
  fireEvent.click(await screen.findByTestId("correction-ask-i2"));
  rerender(<ClinicalAskProvider horseId="h1">{health([{ id: "i0", title: "Splint", status: "active" }, first, second])}</ClinicalAskProvider>);
  expect(screen.getByTestId("correction-ask-form-i2")).toBeInTheDocument();
  expect(screen.queryByTestId("correction-ask-form-i1")).toBeNull();
});

test("the owner's page says when its own read failed, with a retry, and says nothing with the switch off", async () => {
  let fail = true;
  owner(<AskForCorrection row={injury} collection="injuries" />,
    () => (fail ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: { can_ask: true, requests: [waiting] } })));
  const failedRead = await screen.findByTestId("correction-ask-failed");
  expect(screen.queryByTestId("correction-ask-i1")).toBeNull();
  fail = false;
  fireEvent.click(within(failedRead).getByText("Try again"));
  expect(await screen.findByTestId("correction-asked-i1")).toHaveTextContent("Waiting for the barn");
  expect(screen.queryByTestId("correction-ask-failed")).toBeNull();
});

test("a failed read says nothing on a page with no entry it could apply to", async () => {
  owner(<p>The page's own read failed</p>, () => Promise.reject({ response: { status: 503 } }));
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("correction-ask-failed")).toBeNull();
});

test("FF-31-R002 PR C: a withheld evidence file shows in words, with nothing to open, and is never cited", async () => {
  const vet = { id: "v1", horse_id: "h1", title: "Lameness exam", date: "2026-11-02", can_correct: true };
  staff([{ ...forStaff, collection: "vet_records", record_id: "v1", attachments: [{ id: "att_0", withheld: true }, { id: "att_1", filename: "photo.pdf" }] }],
    vet, VET_FIELDS, "vet-records");
  expect(await screen.findByTestId("correction-request-file-withheld-att_0")).toHaveTextContent("File withheld");
  expect(screen.queryByTestId("correction-request-file-att_0")).toBeNull();
  expect(screen.getByTestId("correction-request-file-att_1")).toHaveTextContent("photo.pdf");
  fireEvent.click(screen.getByTestId("correction-request-correct-ccr_1"));
  expect(screen.getByTestId("correction-evidence")).toHaveValue("/api/clinical-correction-requests/ccr_1/evidence/att_1");
});

// 3b: each request says how much of it this reader may apply (can_apply), judged on its horse; the row's own flag, which
// is judged from the page's horse, doesn't decide it.
const sharedVisit = { id: "v1", horse_id: "h1", horse_ids: ["h1", "h2"], title: "Floats", date: "2026-11-02", type: "dental",
  vet_name: "Dr Vale", notes: "Rasped", cost: 450, can_correct: true, can_apply: "all" };
const vetRequest = { ...forStaff, collection: "vet_records", record_id: "v1", changes: { vet_name: "Dr Vail" } };
const formFields = () => VET_FIELDS.map(([k]) => k).filter((k) => screen.queryByTestId(`correction-field-${k}`));

test("3b: a request at 'shared' is corrected with only the type, date and vet, and offers no Mark", async () => {
  staff([{ ...vetRequest, can_apply: "shared" }], sharedVisit, VET_FIELDS, "vet-records");
  const correct = await screen.findByTestId("correction-request-correct-ccr_1");
  expect(screen.queryByTestId("correction-request-mark-ccr_1")).toBeNull();
  fireEvent.click(correct);
  expect(formFields().sort()).toEqual(["date", "type", "vet_name"]);
  expect(screen.getByTestId("correction-field-vet_name")).toHaveValue("Dr Vail");
  fireEvent.change(screen.getByTestId("correction-reason"), { target: { value: "The invoice" } });
  fireEvent.click(screen.getByTestId("correction-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0]).toEqual(["/vet-records/v1/correction", expect.objectContaining({
    changes: { vet_name: "Dr Vail" }, request_id: "ccr_1" })]);
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("horse_id");
});

test("3b: a request at 'all' is corrected with every field, or marked", async () => {
  staff([vetRequest], { ...sharedVisit, can_apply: "shared" }, VET_FIELDS, "vet-records");
  expect(await screen.findByTestId("correction-request-mark-ccr_1")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("correction-request-correct-ccr_1"));
  expect(formFields()).toEqual(VET_FIELDS.map(([k]) => k));
});

test("3b: a request with no can_apply offers Decline only, whatever the row says", async () => {
  const { can_apply: _ignored, ...asked } = vetRequest;
  staff([asked], sharedVisit, VET_FIELDS, "vet-records");
  expect(await screen.findByTestId("correction-request-decline-ccr_1")).toBeInTheDocument();
  expect(screen.queryByTestId("correction-request-correct-ccr_1")).toBeNull();
  expect(screen.queryByTestId("correction-request-mark-ccr_1")).toBeNull();
});

test("3b: a marking request at 'all' is marked, never corrected", async () => {
  staff([{ ...vetRequest, kind: "marking", state: "duplicate", changes: undefined }], { ...sharedVisit, can_correct: false,
    can_apply: undefined }, VET_FIELDS, "vet-records");
  expect(await screen.findByTestId("correction-request-mark-ccr_1")).toBeInTheDocument();
  expect(screen.queryByTestId("correction-request-correct-ccr_1")).toBeNull();
});
