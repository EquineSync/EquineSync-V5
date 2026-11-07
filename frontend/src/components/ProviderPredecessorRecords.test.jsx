// FF-46-R009 part C (section C.3): the successor's labelled, read-only view of the predecessor's records on a horse
// whose owner accepted the handover, against what the real route returns
// (pages/__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ProviderPredecessorRecords from "./ProviderPredecessorRecords";
import routes from "../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
let mockCurrent = true;
const mockContext = { capture: () => () => mockCurrent, requestConfig: {} };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const HORSE = routes.predecessor_records.horse_id;
const handover = routes.predecessor_records.handovers[0];
const refused = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status } });
const serve = (body = routes.predecessor_records) => api.get.mockResolvedValue({ data: body });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; });

test("says none are available when off, not a provider, or the acceptance no longer reaches the horse", async () => {
  for (const failure of [refused(404), refused(403)]) {
    api.get.mockRejectedValueOnce(failure);
    const { unmount } = render(<ProviderPredecessorRecords horseId={HORSE} />);
    expect(await screen.findByTestId(`provider-predecessor-none-${HORSE}`)).toHaveTextContent("No earlier records are available");
    unmount();
  }
  serve({ ...routes.predecessor_records, handovers: [] });
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  expect(await screen.findByTestId(`provider-predecessor-none-${HORSE}`)).toBeInTheDocument();
});

test("says it's loading until the answer comes", async () => {
  api.get.mockReturnValueOnce(new Promise(() => {}));
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  expect(screen.getByTestId(`provider-predecessor-loading-${HORSE}`)).toBeInTheDocument();
});

test("a failed read says so and can be tried again, whatever the failure", async () => {
  for (const failure of [refused(500), new Error("Network Error")]) {
    api.get.mockReset();
    api.get.mockRejectedValueOnce(failure);
    const { unmount } = render(<ProviderPredecessorRecords horseId={HORSE} />);
    expect(await screen.findByTestId(`provider-predecessor-failed-${HORSE}`)).toHaveTextContent("could not be loaded");
    serve();
    fireEvent.click(screen.getByText("Try again"));
    expect(await screen.findByTestId(`provider-predecessor-records-${HORSE}`)).toBeInTheDocument();
    expect(screen.queryByTestId(`provider-predecessor-failed-${HORSE}`)).toBeNull();
    unmount();
  }
});

test("shows what the real route returns: a result, a note and a document, with no invoice among them", async () => {
  serve();
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  const visit = handover.visits.find((row) => row.result);
  expect(await screen.findByTestId(`provider-predecessor-visit-${visit.id}`)).toHaveTextContent(visit.result.notes);
  expect(screen.getByTestId(`provider-predecessor-note-${handover.visit_notes[0].id}`)).toHaveTextContent(handover.visit_notes[0].title);
  expect(screen.getByTestId(`provider-predecessor-doc-${handover.documents[0].id}`)).toHaveTextContent("Vet report");
  expect(handover.documents.map((doc) => doc.kind)).toEqual(["vet_report"]);
});

test("a document's day is the reader's own", async () => {
  const local = jest.spyOn(Date.prototype, "toLocaleDateString").mockReturnValue("Nov 4, 2026");   // a reader west of UTC, on any machine
  const doc = { id: "late", title: "Late upload", kind: "vet_report", uploaded_at: "2026-11-05T03:00:00+00:00" };
  serve({ ...routes.predecessor_records, handovers: [{ ...handover, documents: [doc] }] });
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  expect(await screen.findByTestId("provider-predecessor-doc-late")).toHaveTextContent("Nov 4, 2026");
  expect(local.mock.calls.every(([, options]) => !options?.timeZone)).toBe(true);
  local.mockRestore();
});

test("an invoice kind has no label of its own here", async () => {
  const stray = { id: "stray", title: "Stray", kind: "invoice_attachment" };
  serve({ ...routes.predecessor_records, handovers: [{ ...handover, documents: [stray] }] });
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  expect(await screen.findByTestId("provider-predecessor-doc-stray")).not.toHaveTextContent("Invoice attachment");
});

test("reads the right route and shows the label and the predecessor's visits", async () => {
  serve();
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  const section = await screen.findByTestId(`provider-predecessor-records-${HORSE}`);
  expect(api.get.mock.calls[0][0]).toBe(`/service-provider/succession/horses/${HORSE}/predecessor-records`);
  expect(section).toHaveTextContent(handover.label);
  for (const visit of handover.visits) {
    expect(screen.getByTestId(`provider-predecessor-visit-${visit.id}`)).toHaveTextContent(visit.service);
  }
});

test("shows a recorded result, a visit note, and a document, as read-only detail", async () => {
  const visit = { ...handover.visits[0], state: "unresolved", result: {
    outcome: "partial", service_performed: "Spring vaccines", remaining_work: "Second dose",
    notes: "Mild reaction, watched", performed_on: "2026-11-01", follow_up_due: "2026-12-01" } };
  const note = { id: "pr-note-1", horse_id: HORSE, category: "vet", title: "Lameness note",
    visit_date: "2026-10-30", follow_up_due: "2026-11-10", created_at: "2026-10-30T00:00:00+00:00" };
  const doc = { id: "pr-doc-1", title: "Coggins result", filename: "coggins.pdf", kind: "lab_result",
    provider_name: handover.predecessor_name, uploaded_at: "2026-10-29T12:00:00+00:00" };
  serve({ ...routes.predecessor_records, handovers: [{ ...handover, visits: [visit], visit_notes: [note], documents: [doc] }] });
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  const section = await screen.findByTestId(`provider-predecessor-records-${HORSE}`);
  expect(section).toHaveTextContent("Partly done");
  expect(section).toHaveTextContent("Spring vaccines");
  expect(section).toHaveTextContent("Still to do: Second dose");
  expect(section).toHaveTextContent("Mild reaction, watched");
  expect(screen.getByTestId("provider-predecessor-note-pr-note-1")).toHaveTextContent("Lameness note");
  const docRow = screen.getByTestId("provider-predecessor-doc-pr-doc-1");
  expect(docRow).toHaveTextContent("Coggins result");
  expect(docRow).toHaveTextContent("Lab result");
});

test("a handover with no shared records says so", async () => {
  serve({ ...routes.predecessor_records, handovers: [{ ...handover, visits: [], visit_notes: [], documents: [] }] });
  render(<ProviderPredecessorRecords horseId={HORSE} />);
  expect(await screen.findByTestId("provider-predecessor-empty-0")).toHaveTextContent("No earlier records were shared");
});

test("a reply for a reader who has since changed is dropped", async () => {
  let reply;
  api.get.mockReturnValueOnce(new Promise((resolve) => { reply = resolve; }));
  const { container } = render(<ProviderPredecessorRecords horseId={HORSE} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  mockCurrent = false;
  await act(async () => { reply({ data: routes.predecessor_records }); await settle(); });
  expect(container).not.toHaveTextContent(handover.label);
});
