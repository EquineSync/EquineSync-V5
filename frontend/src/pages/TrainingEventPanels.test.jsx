import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CancelPanel, ReadinessPanel, RideTimesPanel, parseRideTimes } from "./TrainingEventPanels";
import { clearPrivateEventWork } from "./TrainingEvents";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => String(v) }));

const event = { id: "tev_1", version: 3, status: "open", entries: [{ id: "tee_1", version: 4, rider_name: "Ada", horse_name: "Bramble" }] };

beforeEach(() => { jest.clearAllMocks(); clearPrivateEventWork(); });

test("a stale preview is replaced by the current one the server returns", async () => {
  const first = { preview_version: "v1", families: 1, show_office_to_contact: 0, affected: [{ entry_id: "tee_1", rider_name: "Ada", state: "entered" }], downstream: {} };
  const current = { ...first, preview_version: "v2", families: 2,
    affected: [...first.affected, { entry_id: "tee_9", rider_name: "Late Rider", state: "interested" }] };
  api.get.mockResolvedValue({ data: first });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "preview_changed", message: "The event or its entries changed.", current } } } });
  render(<CancelPanel event={event} onChanged={jest.fn()} />);
  fireEvent.click(screen.getByText("Cancel event"));
  fireEvent.change(await screen.findByLabelText("Reason"), { target: { value: "Rain" } });
  fireEvent.click(screen.getByText("Cancel and withdraw these entries"));
  expect(await screen.findByText(/Late Rider/)).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("The event or its entries changed.");
});

test("readiness lets staff accept only reviewable documents, with the entry version", async () => {
  api.get.mockResolvedValue({ data: { can_review: true, requirements: [{ key: "coggins" }], entries: [{ entry_id: "tee_1", ready: false, requirements: [
    { key: "coggins", purpose: "Show office", state: "needs_review", document: { id: "doc_1" } },
    { key: "cvi", purpose: "Travel", state: "expired_for_event", document: { id: "doc_2" } }] }] } });
  api.post.mockResolvedValue({ data: { can_review: true, requirements: [{ key: "coggins" }], entries: [{ entry_id: "tee_1", ready: false, requirements: [
    { key: "coggins", purpose: "Show office", state: "accepted", document: { id: "doc_1" } }] }] } });
  const onChanged = jest.fn();
  render(<ReadinessPanel event={event} staff onChanged={onChanged} />);
  expect(await screen.findByText(/Travel: Expires before the event/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Accept Travel/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Accept Show office for Ada" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/entries/tee_1/documents/coggins/accept",
    expect.objectContaining({ version: 4, document_id: "doc_1" })]);
  expect(await screen.findByText(/Show office: Accepted/)).toBeInTheDocument();
  expect(onChanged).toHaveBeenCalledTimes(1);  // the entry's version changed: the page re-reads the event
});

test("families see accepted or outstanding and no accept button", async () => {
  api.get.mockResolvedValue({ data: { can_review: false, requirements: [{ key: "coggins" }], entries: [{ entry_id: "tee_1", ready: false, requirements: [
    { key: "coggins", purpose: "Show office", state: "outstanding" }] }] } });
  render(<ReadinessPanel event={{ ...event, entries: undefined, my_entries: event.entries }} staff={false} />);
  expect(await screen.findByText(/Show office: Outstanding/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("ride-time rows are parsed, reviewed, and only the selected matched rows applied", async () => {
  expect(parseRideTimes("Ada, Bramble, Hunter, 2026-11-14T09:10, Ring 1\n\nBea\tClover\tHunter\t2026-11-14T09:14\t")).toEqual([
    { rider_name: "Ada", horse_name: "Bramble", division_name: "Hunter", ride_time: "2026-11-14T09:10", ring: "Ring 1" },
    { rider_name: "Bea", horse_name: "Clover", division_name: "Hunter", ride_time: "2026-11-14T09:14", ring: null }]);
  const review = { id: "trt_1", status: "review", source_name: "Office", source_version: "v2", import_version: "iv1",
    rows: [{ row: 1, state: "matched", rider_name: "Ada", division_name: "Hunter", ride_time: "2026-11-14T09:10" },
           { row: 2, state: "unmatched", rider_name: "Cy", division_name: "Hunter", ride_time: "2026-11-14T09:20" },
           { row: 3, state: "matched", rider_name: "Bea", division_name: "Hunter", ride_time: "2026-11-14T09:14" }],
    changes: [{ row: 1, from: { at: "2026-11-14T08:00", source_version: "v1" } }] };
  api.post.mockResolvedValueOnce({ data: review }).mockResolvedValueOnce({ data: { ...review, status: "applied" } });
  const onApplied = jest.fn();
  render(<RideTimesPanel event={event} onApplied={onApplied} />);
  fireEvent.change(screen.getByLabelText("Source"), { target: { value: "Office" } });
  fireEvent.change(screen.getByLabelText("Source version"), { target: { value: "v2" } });
  fireEvent.change(screen.getByLabelText(/Rows/), { target: { value: "Ada, Bramble, Hunter, 2026-11-14T09:10, Ring 1" } });
  fireEvent.click(screen.getByText("Review rows"));
  expect(await screen.findByText(/No entered pair matches — held/)).toBeInTheDocument();
  expect(screen.getByText(/was 2026-11-14T08:00 from v1/)).toBeInTheDocument();
  expect(screen.queryByLabelText("Apply row 2")).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Apply row 3"));
  fireEvent.click(screen.getByText("Apply selected rows"));
  await waitFor(() => expect(onApplied).toHaveBeenCalled());
  expect(api.post.mock.calls[1]).toEqual(["/training-events/tev_1/ride-time-imports/trt_1/apply", expect.objectContaining({ import_version: "iv1", rows: [1] })]);
});


test("a second accept on the same entry uses the version the page re-read", async () => {
  const docs = (states) => ({ data: { can_review: true, requirements: [{ key: "a" }, { key: "b" }], entries: [{ entry_id: "tee_1", ready: false,
    requirements: [{ key: "a", purpose: "Coggins", state: states[0], document: { id: "d1" } },
                   { key: "b", purpose: "CVI", state: states[1], document: { id: "d2" } }] }] } });
  api.get.mockResolvedValue(docs(["needs_review", "needs_review"]));
  api.post.mockResolvedValueOnce(docs(["accepted", "needs_review"])).mockResolvedValueOnce(docs(["accepted", "accepted"]));
  const { rerender } = render(<ReadinessPanel event={event} staff onChanged={() => {}} />);
  fireEvent.click(await screen.findByRole("button", { name: "Accept Coggins for Ada" }));
  await screen.findByText(/Coggins: Accepted/);
  rerender(<ReadinessPanel event={{ ...event, entries: [{ ...event.entries[0], version: 5 }] }} staff onChanged={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept CVI for Ada" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toMatchObject({ version: 5, document_id: "d2" });
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("after a stale import, only rows still matched stay selected", async () => {
  const first = { id: "trt_1", status: "review", source_name: "O", source_version: "v", import_version: "iv1", changes: [],
    rows: [{ row: 1, state: "matched", rider_name: "Ada", division_name: "H", ride_time: "t" },
           { row: 2, state: "matched", rider_name: "Bea", division_name: "H", ride_time: "t" }] };
  const current = { ...first, import_version: "iv2", rows: [first.rows[0], { ...first.rows[1], state: "unmatched" }] };
  api.post.mockResolvedValueOnce({ data: first })
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "import_changed", message: "Entries changed.", current } } } })
    .mockResolvedValueOnce({ data: { ...current, status: "applied" } });
  render(<RideTimesPanel event={event} onApplied={() => {}} />);
  fireEvent.change(screen.getByLabelText("Source"), { target: { value: "O" } });
  fireEvent.change(screen.getByLabelText("Source version"), { target: { value: "v" } });
  fireEvent.change(screen.getByLabelText(/Rows/), { target: { value: "Ada, B, H, 2026-11-14T09:10" } });
  fireEvent.click(screen.getByText("Review rows"));
  fireEvent.click(await screen.findByText("Apply selected rows"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Entries changed.");
  fireEvent.click(screen.getByText("Apply selected rows"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1]).toMatchObject({ import_version: "iv2", rows: [1] });
  fireEvent.click(screen.getByText("Start a new import"));
  expect(screen.getByText("Review rows")).toBeInTheDocument();
});

test("tab-separated rows keep commas in names; empty fields become empty", () => {
  expect(parseRideTimes("Smith, Ada\tBramble\tHunter 2'6\t2026-11-14T09:10\tRing 1\tNorth")).toEqual([
    { rider_name: "Smith, Ada", horse_name: "Bramble", division_name: "Hunter 2'6", ride_time: "2026-11-14T09:10", ring: "Ring 1 North" }]);
  expect(parseRideTimes("Ada,,Hunter,,")).toEqual([{ rider_name: "Ada", horse_name: null, division_name: "Hunter", ride_time: null, ring: null }]);
});
