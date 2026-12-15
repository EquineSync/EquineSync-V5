// FF-10-R010: a status change or archive names the version the person read. If the entry changed in between, nothing
// is saved, the row says which fields changed until the person acts again or dismisses it, and the list reloads.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import HealthCareLogs, { changedFieldLabels } from "./HealthCareLogs";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn(), delete: jest.fn(), post: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);

const { toast } = jest.requireMock("sonner");

const shoeing = { id: "f1", record_version: "v1", data: { horse_name: "Comet", farrier_name: "Sam", status: "scheduled" } };
const plan = { id: "m1", record_version: "m-v1", data: { horse_name: "Comet", medication_name: "Bute", dosage: "1 g", status: "scheduled" } };
const given = { id: "m2", record_version: "m-v2", data: { horse_name: "Comet", medication_name: "Banamine", status: "administered" } };

let lists;
const show = async (next) => {
  lists = next;
  api.get.mockImplementation((url) => Promise.resolve({ data: { records: lists[url.split("/").pop()] || [] } }));
  render(<HealthCareLogs />);
  await screen.findByText("Health Care Logs");
  await waitFor(() => expect(screen.queryByText("Loading health care logs...")).toBeNull());
};
const farrierCard = () => screen.getByText("Sam - trim").closest("div.rounded-xl");

beforeEach(() => {
  jest.clearAllMocks();
  api.patch.mockResolvedValue({ data: {} });
  api.delete.mockResolvedValue({ data: {} });
});

// The id a versioned write carries, so a write sent again after its answer was lost is saved at most once.
const REQUEST_ID = /^[A-Za-z0-9_-]{6,128}$/;
const versioned = (version) => ({ headers: { "If-Match": version, "X-Editor-Request-ID": expect.stringMatching(REQUEST_ID) } });
const requestIdOf = (call) => call[call.length - 1].headers["X-Editor-Request-ID"];
const lostAnswer = () => Object.assign(new Error("Network Error"), { code: "ERR_NETWORK", request: {} });
const NOT_CONFIRMED = "Not confirmed: this change may already be saved. Use Check again on the entry.";
const GONE = "This entry is no longer in the list.";
const GONE_HELD = "This entry is no longer in the list. It may have been archived by your earlier archive, which was not confirmed.";

test("a status change and an archive send the version the person read, each under its own request id", async () => {
  await show({ "farrier-history": [shoeing], "medication-logs": [plan] });
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/feature-modules/farrier-history/records/f1",
    { data: { status: "complete" } }, versioned("v1")));
  fireEvent.click(within(screen.getByText("Bute").closest("div.rounded-xl")).getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/feature-modules/medication-logs/records/m1",
    versioned("m-v1")));
  expect(requestIdOf(api.patch.mock.calls[0])).not.toEqual(requestIdOf(api.delete.mock.calls[0]));
});

test("an answer lost on its way back is not confirmed, and Check again sends the same write under the same id", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  expect(status).toHaveTextContent("Not confirmed.");
  expect(status).toHaveTextContent("this change may already be saved");
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith(NOT_CONFIRMED); // said once, where it is always heard
  expect(api.get).toHaveBeenCalledTimes(3); // no reload: the row keeps the version the write was made from
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[1]).toEqual(api.patch.mock.calls[0]);
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Health log updated"));
  await waitFor(() => expect(within(farrierCard()).queryByRole("status")).toBeNull());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
});

test("tapping the same action again on a row whose answer was lost sends the held write, not a new one", async () => {
  await show({ "medication-logs": [given] });
  api.delete.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "entered twice" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await screen.findByRole("status");
  expect(screen.getByLabelText("Why is this dose record being archived?")).toHaveValue("entered twice");
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledTimes(2));
  expect(api.delete.mock.calls[1]).toEqual(api.delete.mock.calls[0]);
  expect(api.delete.mock.calls[0][1]).toEqual({ ...versioned("m-v2"), data: { reason: "entered twice" } });
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Archived"));
});

test("a different action on a row whose answer was lost gets its own request id", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await within(farrierCard()).findByRole("status");
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledTimes(1));
  expect(requestIdOf(api.delete.mock.calls[0])).not.toEqual(requestIdOf(api.patch.mock.calls[0]));
});

test("a write still being finished stays not confirmed, in words, and can be checked again", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "record_request_pending", message: "This change is not confirmed yet. Check again in a moment." } } } });
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This change is not confirmed yet. Check again in a moment."));
  expect(within(farrierCard()).getByRole("status")).toHaveTextContent("Not confirmed.");
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(3));
  expect(api.patch.mock.calls[2]).toEqual(api.patch.mock.calls[0]);
});

test("a held write refused on Check again is no longer held, and the refusal is shown", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  const current = { ...shoeing, record_version: "v2", data: { ...shoeing.data, notes: "Pulled a front shoe" } };
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "record_changed", current } } } });
  lists = { "farrier-history": [current] };
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Changed: Notes.");
  expect(within(farrierCard()).queryByRole("status")).toBeNull();
  await screen.findByText("Pulled a front shoe"); // reloaded in place
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(3));
  expect(api.patch.mock.calls[2][2]).toEqual(versioned("v2"));
  expect(requestIdOf(api.patch.mock.calls[2])).not.toEqual(requestIdOf(api.patch.mock.calls[0]));
});

test("a lost answer with no version from the server is said as before, with nothing held", async () => {
  await show({ "farrier-history": [{ ...shoeing, record_version: undefined }] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not update health log"));
  expect(within(farrierCard()).queryByRole("status")).toBeNull();
  expect(api.patch.mock.calls[0]).toEqual(["/feature-modules/farrier-history/records/f1", { data: { status: "complete" } }]);
});

test("a dose record's archive sends its reason and its version together", async () => {
  await show({ "medication-logs": [given] });
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "entered twice" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/feature-modules/medication-logs/records/m2",
    { ...versioned("m-v2"), data: { reason: "entered twice" } }));
});

test("a change saved in between is named on the row, not overwritten, and the retry uses the reloaded version", async () => {
  await show({ "farrier-history": [shoeing] });
  const current = { ...shoeing, record_version: "v2", data: { ...shoeing.data, notes: "Pulled a front shoe", farrier_name: "Sam" } };
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "record_changed", message: "This item changed. Review the current record.", current } } } });
  lists = { "farrier-history": [current] };
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("This entry was changed after you opened it, so your change was not saved.");
  expect(alert).toHaveTextContent("Changed: Notes.");
  expect(toast.error).not.toHaveBeenCalled();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6)); // the list reloaded
  await screen.findByText("Pulled a front shoe");
  expect(screen.getByRole("alert")).toHaveTextContent("Changed: Notes."); // still there after the reload
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(api.patch).toHaveBeenLastCalledWith("/feature-modules/farrier-history/records/f1",
    { data: { status: "complete" } }, versioned("v2")));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("if the reload after a conflict fails, the rows and the typed reason stay and the failure is said", async () => {
  await show({ "medication-logs": [given] });
  api.delete.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "record_changed", current: { ...given, record_version: "m-v3", data: { ...given.data, dosage: "5 ml" } } } } } });
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "entered twice" } });
  api.get.mockRejectedValue({ response: { status: 503 } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "Could not reload health care logs. What is shown may be out of date: use Refresh."));
  expect(screen.getByRole("alert")).toHaveTextContent("Changed: Dosage.");
  expect(screen.getByLabelText("Why is this dose record being archived?")).toHaveValue("entered twice");
  expect(screen.queryByText("Health care logs unavailable")).toBeNull();
});

test("the message can be dismissed", async () => {
  await show({ "injury-tracking": [{ id: "i1", record_version: "i-v1", data: { horse_name: "Comet", case_title: "Heat", status: "open" } }] });
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "record_changed", current: { id: "i1", data: { horse_name: "Comet", case_title: "Heat", status: "monitoring", severity: "mild" } } } } } });
  fireEvent.click(screen.getByRole("button", { name: "Resolve" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Changed: Severity, Status.");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a list loaded before versions were required is refreshed, in words", async () => {
  await show({ "farrier-history": [{ ...shoeing, record_version: undefined }] });
  api.patch.mockRejectedValueOnce({ response: { status: 428, data: { detail: {
    code: "record_version_required", message: "Name the version you read (If-Match) before changing this item." } } } });
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "This list was out of date and has been refreshed. Check the entry and try again."));
  // With no version from the server, the call is exactly as it always was: two arguments, no header.
  expect(api.patch.mock.calls[0]).toEqual(["/feature-modules/farrier-history/records/f1", { data: { status: "complete" } }]);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
});

test("a second tap while the first is on its way sends nothing", async () => {
  await show({ "farrier-history": [shoeing] });
  let finish;
  api.patch.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  const complete = within(farrierCard()).getByRole("button", { name: "Complete" });
  fireEvent.click(complete);
  fireEvent.click(complete);
  expect(api.patch).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(within(farrierCard()).getByRole("button", { name: "Complete" })).toBeDisabled());
  finish({ data: {} });
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Health log updated"));
  expect(api.patch).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a dose record changed while its archive reason was typed keeps the reason, and the retry uses the new version", async () => {
  await show({ "medication-logs": [given] });
  const current = { ...given, record_version: "m-v3", data: { ...given.data, dosage: "5 ml" } };
  api.delete.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "record_changed", current } } } });
  lists = { "medication-logs": [current] };
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "entered twice" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Changed: Dosage.");
  await screen.findByText("Comet - 5 ml"); // reloaded in place
  expect(screen.getByLabelText("Why is this dose record being archived?")).toHaveValue("entered twice");
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(api.delete).toHaveBeenLastCalledWith("/feature-modules/medication-logs/records/m2",
    { ...versioned("m-v3"), data: { reason: "entered twice" } }));
});

test("other refusals are shown in the server's words, as before", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: "The record changed while this action was being submitted." } } });
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("The record changed while this action was being submitted."));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("changed fields are named as the form names them, in its order; blank and missing are the same", () => {
  expect(changedFieldLabels("medication-logs",
    { horse_name: "Comet", notes: "", dosage: "1 g", status: "scheduled" },
    { horse_name: "Comet", dosage: "2 g", status: "held", horse_id: "h1" })).toEqual(["Dosage", "Status", "horse id"]);
  expect(changedFieldLabels("farrier-history", { status: "scheduled" }, { status: "scheduled" })).toEqual([]);
});

// The independent review of 9fdc52f6.
test("a request the app stopped before sending is said in its words, and nothing is held", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(Object.assign(new Error("Confirm the current signed-in session before continuing."),
    { notSent: true }));
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Confirm the current signed-in session before continuing."));
  expect(within(farrierCard()).queryByRole("status")).toBeNull();
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(requestIdOf(api.patch.mock.calls[1])).not.toEqual(requestIdOf(api.patch.mock.calls[0]));
});

test("a server error is not confirmed either, and Check again sends the same write", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce({ response: { status: 502, data: "Bad gateway" } });
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  expect(toast.error).toHaveBeenCalledWith(NOT_CONFIRMED);
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[1]).toEqual(api.patch.mock.calls[0]);
});

test("a reload that shows the entry changed since the held write ends the hold; one that shows it unchanged keeps it", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await within(farrierCard()).findByRole("status");
  const loaded = () => waitFor(() => expect(screen.queryByText("Loading health care logs...")).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
  await loaded();
  expect(within(farrierCard()).getByRole("status")).toHaveTextContent("Not confirmed.");
  lists = { "farrier-history": [{ ...shoeing, record_version: "v2", data: { ...shoeing.data, status: "complete" } }] };
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(9));
  await loaded();
  await waitFor(() => expect(within(farrierCard()).queryByRole("status")).toBeNull());
});

test("a write still being finished reloads in place, and the hold ends once the entry shows it changed", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "record_request_pending", message: "This change is not confirmed yet. Check again in a moment." } } } });
  lists = { "farrier-history": [{ ...shoeing, record_version: "v2", data: { ...shoeing.data, status: "complete" } }] };
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
  await waitFor(() => expect(within(farrierCard()).queryByRole("status")).toBeNull());
  expect(toast.error).toHaveBeenCalledWith("This change is not confirmed yet. Check again in a moment.");
});

test("an answer that the held write may have been saved ends the hold, in words, and reloads", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  const message = "This change may have been saved. Check the entry as it is now before changing it again.";
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "record_request_unconfirmed", message, current: { ...shoeing, record_version: "v2" } } } } });
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
  expect(within(farrierCard()).queryByRole("status")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull(); // not called someone else's change
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
});

// The independent review of 3fd891cd.
test("an answer to another write on a held row leaves the held write held", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await within(farrierCard()).findByRole("status");
  api.delete.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Permission denied" } } });
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Permission denied"));
  expect(within(farrierCard()).getByRole("status")).toHaveTextContent("Not confirmed.");
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[1]).toEqual(api.patch.mock.calls[0]);
});

test("a held write whose entry is gone when checked again ends the hold, says so, and reloads", async () => {
  await show({ "farrier-history": [shoeing] });
  api.delete.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  const status = await within(farrierCard()).findByRole("status");
  api.delete.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Current record not found" } } });
  lists = { "farrier-history": [] };
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE_HELD));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
  await waitFor(() => expect(screen.queryByText("Sam - trim")).toBeNull());
});

// The independent review of fd3de333.
test("a first archive of an entry already gone says it is gone, not that this change may have archived it", async () => {
  await show({ "farrier-history": [shoeing] });
  api.delete.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Current record not found" } } });
  lists = { "farrier-history": [] };
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE));
  expect(toast.error).not.toHaveBeenCalledWith(GONE_HELD);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
  await waitFor(() => expect(screen.queryByText("Sam - trim")).toBeNull());
});

// The independent review of dd26ed8a.
test("a held archive checked again while a reload ends its hold still says it may have archived the entry", async () => {
  await show({ "farrier-history": [shoeing] });
  api.delete.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  const status = await within(farrierCard()).findByRole("status");
  let answer;
  api.delete.mockImplementationOnce(() => new Promise((_resolve, reject) => { answer = reject; }));
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledTimes(2));
  lists = { "farrier-history": [] };
  fireEvent.click(screen.getByTestId("health-care-logs-refresh"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(6));
  await screen.findByText("No farrier records."); // that reload showed the entry gone, which ends the hold
  answer({ response: { status: 404, data: { detail: "Current record not found" } } });
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE_HELD));
});

test("an archive with a new reason, on a row whose archive is held, says the earlier archive may have archived it", async () => {
  await show({ "medication-logs": [given] });
  api.delete.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "entered twice" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await screen.findByRole("status");
  api.delete.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Current record not found" } } });
  lists = { "medication-logs": [] };
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"),
    { target: { value: "entered twice by mistake" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledTimes(2));
  expect(requestIdOf(api.delete.mock.calls[1])).not.toEqual(requestIdOf(api.delete.mock.calls[0]));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE_HELD));
});

// The independent review of 09ed2ad3.
const notFound = () => ({ response: { status: 404, data: { detail: "Current record not found" } } });

test("a status change on a row whose archive is held, answered 404, says the earlier archive may have archived it", async () => {
  await show({ "farrier-history": [shoeing] });
  api.delete.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  await within(farrierCard()).findByRole("status");
  api.patch.mockRejectedValueOnce(notFound());
  lists = { "farrier-history": [] };
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE_HELD));
});

test("an archive of a row whose status change is held, answered 404, says only that the entry is gone", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  await within(farrierCard()).findByRole("status");
  api.delete.mockRejectedValueOnce(notFound());
  lists = { "farrier-history": [] };
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE));
  expect(toast.error).not.toHaveBeenCalledWith(GONE_HELD);
});

test("an archive answered 404 is not tied to an archive held on another row", async () => {
  await show({ "farrier-history": [shoeing], "medication-logs": [plan] });
  api.delete.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Archive" }));
  await within(farrierCard()).findByRole("status");
  api.delete.mockRejectedValueOnce(notFound());
  lists = { "farrier-history": [shoeing], "medication-logs": [] };
  fireEvent.click(within(screen.getByText("Bute").closest("div.rounded-xl")).getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(GONE));
  expect(toast.error).not.toHaveBeenCalledWith(GONE_HELD);
  await waitFor(() => expect(screen.queryByText("Bute")).toBeNull());
  expect(within(farrierCard()).getByRole("status")).toHaveTextContent("Not confirmed."); // that row's hold is its own
});

test("a Check again the app stopped before sending keeps the write held, under the same id", async () => {
  await show({ "farrier-history": [shoeing] });
  api.patch.mockRejectedValueOnce(lostAnswer());
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Complete" }));
  const status = await within(farrierCard()).findByRole("status");
  api.patch.mockRejectedValueOnce(Object.assign(new Error("Confirm the current signed-in session before continuing."),
    { notSent: true }));
  fireEvent.click(within(status).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Confirm the current signed-in session before continuing."));
  expect(within(farrierCard()).getByRole("status")).toHaveTextContent("Not confirmed.");
  fireEvent.click(within(farrierCard()).getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(3));
  expect(api.patch.mock.calls[2]).toEqual(api.patch.mock.calls[0]);
});
