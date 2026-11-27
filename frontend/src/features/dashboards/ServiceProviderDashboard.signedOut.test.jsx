// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// The provider dashboard has three reads behind lib/readFailure: the report families, the four lists that share one
// loader (documents, client requests, care schedules, messages) and the message recipients. A 500 on each, and a 403
// on the lists, are in ServiceProviderDashboard.readStates.test.jsx.
import React from "react";
import { act, render, screen, fireEvent, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/ConnectStatusPanel", () => () => null);
jest.mock("../../components/HorseDocumentsSection", () => ({ horseId }) => require("react").createElement("div", { "data-testid": "horse-documents-stub" }, horseId));
jest.mock("./ProviderCredentialsCard", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => require("react").createElement("div", { "data-testid": "operational-recovery-status-stub" }));
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
const mockEditors = {};
jest.mock("../../hooks/useWorkspaceEditor", () => (config) => {
  mockEditors[config.adapter] = config;
  return { busy: false, error: null, disabled: false, sourceError: null, execute: jest.fn() };
});
jest.setTimeout(20000);

const GRANTED = { advanced_reporting: "granted", document_uploads: "granted", messaging: "granted", client_invites: "granted", care_reminders: "granted" };
const center = { ...routes.successor_center, handovers_enabled: false, entitlements: { capabilities: GRANTED },
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [],
  shared_horses: [{ id: "h1", name: "Juniper" }] };
const FAMILIES = [{ key: "visits", label: "Visits", description: "Visit history" }];

// The four lists that share one read helper: where each reads, the card it is on, what it says when the read answers
// with nothing, the editor whose success reloads it, the form to create with, and one row it can show.
const LISTS = [
  { name: "documents", url: "/service-provider/documents", card: "provider-documents", testid: "provider-documents-list", what: "Provider documents", empty: /^No documents yet\./,
    adapter: "provider_document_editor", form: "provider-document-form",
    some: { items: [{ id: "d1", title: "Lameness exam", filename: "exam.pdf", horse_name: "Juniper", kind: "vet_report", status: "uploaded", uploaded_at: "2026-11-01" }] },
    row: "provider-document-d1" },
  { name: "client requests", url: "/service-provider/client-requests", card: "provider-clients", testid: "provider-clients-list", what: "Client requests", empty: /^No client requests yet\.$/,
    adapter: "provider_client_editor", form: "provider-client-request-form", some: [{ id: "r1", owner_email: "olive@example.com", status: "pending", horse_ids: [] }],
    row: "provider-client-request-r1" },
  { name: "care schedules", url: "/service-provider/care-schedules", card: "provider-care-reminders", testid: "provider-care-schedules-list", what: "Care schedules", empty: /^No schedules yet\.$/,
    adapter: "provider_reminder_editor", form: "provider-care-schedule-form", some: [{ id: "s1", horse_name: "Juniper", label: "Farrier", interval_days: 42, next_due_date: "2026-12-01" }],
    row: "provider-care-schedule-s1" },
  { name: "messages", url: "/service-provider/messages", card: "provider-messages", testid: "provider-messages-list", what: "Messages", empty: /^No messages yet\.$/,
    adapter: "provider_message_editor", form: "provider-message-form",
    some: { items: [{ id: "m1", subject: "Hoof check", body: "Looks good", horse_name: "Juniper", to_name: "Olive", created_at: "2026-11-01" }] },
    row: "provider-message-m1" },
];

const status = (code) => () => Promise.reject(Object.assign(new Error(`Request failed with status code ${code}`), { response: { status: code, data: { detail: "said by the server" } } }));
const failed = status(500);
const noResponse = () => Promise.reject(new Error("Network Error"));
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
const signedOut = { response: { status: 401, data: { detail: "Not authenticated" } } };
let answers;   // url -> list of answers, used in order; the last one repeats
const serve = (url) => {
  const queue = answers[url];
  if (!queue) return Promise.resolve({ data: url === "/service-provider/reports" ? { items: FAMILIES } : { items: [] } });
  const next = queue.length > 1 ? queue.shift() : queue[0];
  return typeof next === "function" ? next() : Promise.resolve({ data: next });
};
const reads = (url) => api.get.mock.calls.filter(([asked]) => asked === url).length;

beforeEach(() => {
  jest.clearAllMocks();
  answers = { "/service-provider/operating-center": [center] };
  api.get.mockImplementation((url) => serve(url));
});
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);

describe.each(LISTS)("$name", (list) => {
  const card = () => screen.getByTestId(list.card);

  test("a 401 on a refresh clears the rows and says to sign in again; a later failed read never brings them back as stale", async () => {
    const refresh = held();
    answers[list.url] = [list.some, () => refresh.promise, failed];
    show();
    expect(await screen.findByTestId(list.row, {}, { timeout: 5000 })).toBeInTheDocument();
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });   // a save reloads the list: this read is held open
    // Just before the 401: the row is still shown, with the form to create with.
    expect(screen.getByTestId(list.row)).toBeInTheDocument();
    expect(screen.getByTestId(list.form)).toBeInTheDocument();
    expect(screen.queryByTestId(`${list.testid}-read-signed-out`)).toBeNull();
    expect(reads(list.url)).toBe(2);

    await act(async () => { refresh.fail(signedOut); });

    expect(screen.getByTestId(`${list.testid}-read-signed-out`)).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(screen.queryByTestId(list.row)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-stale`)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-failed`)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-refused`)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-loading`)).toBeNull();
    expect(screen.queryByText(list.empty)).toBeNull();
    expect(card()).not.toHaveTextContent("could not be");
    expect(within(card()).queryByRole("button", { name: /Try/ })).toBeNull();
    expect(within(card()).queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Not authenticated")).toBeNull();
    // What the list's read did not show stays as on a failed read: the form to create with (a refusal alone hides it).
    expect(screen.getByTestId(list.form)).toBeInTheDocument();
    // No further read is started.
    expect(reads(list.url)).toBe(2);

    // The rows were cleared, not hidden: a later read that fails is a failed read with no rows, never the old rows as stale.
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });
    expect(await screen.findByTestId(`${list.testid}-read-failed`)).toHaveTextContent(`${list.what} could not be loaded.`);
    expect(screen.queryByTestId(`${list.testid}-read-stale`)).toBeNull();
    expect(screen.queryByTestId(list.row)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-signed-out`)).toBeNull();
  });

  test("a first read that answers 401 says to sign in again in place of 'Loading…', never 'could not be loaded'", async () => {
    const first = held();
    answers[list.url] = [() => first.promise];
    show();
    expect(await screen.findByTestId(`${list.testid}-loading`, {}, { timeout: 5000 })).toHaveTextContent("Loading…");

    await act(async () => { first.fail(signedOut); });

    expect(screen.getByTestId(`${list.testid}-read-signed-out`)).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(screen.queryByTestId(`${list.testid}-loading`)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-failed`)).toBeNull();
    expect(screen.queryByText(list.empty)).toBeNull();
    expect(within(card()).queryByRole("button", { name: /Try/ })).toBeNull();
    expect(reads(list.url)).toBe(1);
  });

  // Unchanged.
  test("a 404 is still said in the refusal's words with no form to create with, as a 403 is", async () => {
    answers[list.url] = [status(404)];
    show();
    const problem = await screen.findByTestId(`${list.testid}-read-refused`, {}, { timeout: 5000 });
    expect(problem).toHaveTextContent(`${list.what} aren't available to you.`);
    expect(within(problem).queryByRole("button")).toBeNull();
    expect(screen.queryByText(list.empty)).toBeNull();
    expect(screen.queryByTestId(list.form)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-signed-out`)).toBeNull();
  });

  test("no response is still 'could not be loaded' with Try again on a first read, and keeps the rows as stale on a refresh", async () => {
    answers[list.url] = [noResponse, list.some, noResponse];
    show();
    const problem = await screen.findByTestId(`${list.testid}-read-failed`, {}, { timeout: 5000 });
    expect(problem).toHaveTextContent(`${list.what} could not be loaded. Check your connection before assuming there are none.`);
    expect(screen.queryByTestId(`${list.testid}-read-signed-out`)).toBeNull();
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId(list.row)).toBeInTheDocument();
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });
    expect(await screen.findByTestId(`${list.testid}-read-stale`)).toHaveTextContent(`${list.what} could not be refreshed, so this list may be out of date.`);
    expect(screen.getByTestId(list.row)).toBeInTheDocument();
    expect(screen.getByTestId(list.form)).toBeInTheDocument();
    expect(screen.queryByTestId(`${list.testid}-read-signed-out`)).toBeNull();
  });
});

describe("documents", () => {
  test("a 401 closes the question about a document that was open: it is not open again when the list is read later", async () => {
    const list = LISTS[0];
    const refresh = held();
    answers[list.url] = [list.some, () => refresh.promise, list.some];
    show();
    fireEvent.click(await screen.findByTestId("provider-document-archive-d1", {}, { timeout: 5000 }));
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });   // a save reloads the list: this read is held open
    // Just before the 401: the question about the document is open.
    expect(screen.getByTestId("provider-document-archive-confirm")).toHaveTextContent("Lameness exam");

    await act(async () => { refresh.fail(signedOut); });
    expect(screen.getByTestId("provider-documents-list-read-signed-out")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-document-archive-confirm")).toBeNull();

    await act(async () => { mockEditors[list.adapter].onSuccess({}); });   // a later read answers with the same document
    expect(await screen.findByTestId(list.row)).toBeInTheDocument();
    expect(screen.queryByTestId("provider-document-archive-confirm")).toBeNull();
    expect(screen.queryByTestId("provider-documents-list-read-signed-out")).toBeNull();
  });
});

describe("reports", () => {
  const card = () => screen.getByTestId("provider-reports");

  test("a 401 on the report families read says to sign in again, with no families, no failure line and nothing to try again", async () => {
    const retry = held();
    answers["/service-provider/reports"] = [failed, () => retry.promise];
    show();
    const problem = await screen.findByTestId("provider-reports-read-failed", {}, { timeout: 5000 });
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));   // this read is held open
    // Just before the 401: the card says it is loading the families.
    expect(await screen.findByText("Loading report families...")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-reports-read-signed-out")).toBeNull();
    expect(reads("/service-provider/reports")).toBe(2);

    await act(async () => { retry.fail(signedOut); });

    expect(screen.getByTestId("provider-reports-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(screen.queryByText("Loading report families...")).toBeNull();
    expect(screen.queryByTestId("provider-reports-read-failed")).toBeNull();
    expect(screen.queryByTestId("provider-reports-read-refused")).toBeNull();
    expect(screen.queryByTestId("provider-reports-empty")).toBeNull();
    expect(screen.queryByTestId("provider-report-visits")).toBeNull();
    expect(card()).not.toHaveTextContent("could not be loaded");
    expect(within(card()).queryByRole("button", { name: /Try/ })).toBeNull();
    expect(within(card()).queryByRole("alert")).toBeNull();
    // The card's own heading stays, and no further read is started.
    expect(within(card()).getByRole("heading", { name: "Provider Reports" })).toBeInTheDocument();
    expect(reads("/service-provider/reports")).toBe(2);
  });

  // Unchanged.
  test.each([403, 404])("a %s is still said in the refusal's words, with nothing to try again", async (code) => {
    answers["/service-provider/reports"] = [status(code)];
    show();
    const problem = await screen.findByTestId("provider-reports-read-refused", {}, { timeout: 5000 });
    expect(problem).toHaveTextContent("Report families aren't available to you.");
    expect(within(card()).queryByRole("button", { name: /Try/ })).toBeNull();
    expect(screen.queryByText("Loading report families...")).toBeNull();
    expect(screen.queryByTestId("provider-reports-empty")).toBeNull();
    expect(screen.queryByTestId("provider-reports-read-signed-out")).toBeNull();
  });

  test("no response is still 'could not be loaded' with Try again, never the sign-in line", async () => {
    answers["/service-provider/reports"] = [noResponse];
    show();
    const problem = await screen.findByTestId("provider-reports-read-failed", {}, { timeout: 5000 });
    expect(problem).toHaveTextContent("Report families could not be loaded. Check your connection before assuming there are none.");
    expect(within(problem).getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(screen.queryByTestId("provider-reports-read-signed-out")).toBeNull();
  });
});

describe("message recipients", () => {
  // The pick is made inside act, so a recipients answer that is already there lands before the test looks.
  const pickHorse = async (id = "h1") => {
    const picker = await screen.findByTestId("provider-message-horse", {}, { timeout: 5000 });
    await act(async () => { fireEvent.change(picker, { target: { value: id } }); });
  };
  const placeholder = () => within(screen.getByTestId("provider-message-to")).getAllByRole("option")[0];

  // Unchanged.
  test.each([403, 404])("a %s is still said in the refusal's words, in the picker and under it, with nothing to try again", async (code) => {
    answers["/service-provider/messages/recipients"] = [status(code)];
    show();
    await pickHorse();
    const problem = await screen.findByTestId("provider-message-recipients-read-refused");
    expect(problem).toHaveTextContent("Recipients aren't available to you.");
    expect(within(problem).queryByRole("button")).toBeNull();
    expect(placeholder()).toHaveTextContent("Recipients aren't available to you");
    expect(screen.getByTestId("provider-message-to")).toBeDisabled();
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();
    expect(screen.queryByTestId("provider-message-recipients-read-signed-out")).toBeNull();
  });

  test("no response is still 'could not be loaded' in the picker and under it, with Try again", async () => {
    answers["/service-provider/messages/recipients"] = [noResponse];
    show();
    await pickHorse();
    const problem = await screen.findByTestId("provider-message-recipients-read-failed");
    expect(problem).toHaveTextContent("Recipients could not be loaded. Check your connection before assuming there are none.");
    expect(within(problem).getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(placeholder()).toHaveTextContent("Recipients could not be loaded");
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();
    expect(screen.queryByTestId("provider-message-recipients-read-signed-out")).toBeNull();
  });

  // The lead (27 Nov 2026): "The recipients are cleared, the line under the picker becomes the sign-in line with its
  // link, and the placeholder says the same words, "Sign in again to see this." No new words. One test: a 401 on that
  // read leaves no recipient selectable."
  test("a 401 on the recipients read leaves no recipient selectable: the picker holds one line, the sign-in words, and Send waits", async () => {
    const forPepper = held();
    answers["/service-provider/operating-center"] = [{ ...center, shared_horses: [{ id: "h1", name: "Juniper" }, { id: "h2", name: "Pepper" }] }];
    answers["/service-provider/messages/recipients"] = [{ recipients: [{ user_id: "o1", name: "Olive", relation: "owner" }] }, () => forPepper.promise];
    show();
    await pickHorse();
    // A recipient is selectable for the first horse, and Send is ready once she is chosen.
    expect(await screen.findByRole("option", { name: "Olive · owner" })).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("provider-message-to"), { target: { value: "o1" } });
    expect(screen.getByTestId("provider-message-send")).toBeEnabled();
    await pickHorse("h2");   // the next horse's read is held open
    expect(screen.getByRole("option", { name: "Loading recipients…" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Olive · owner" })).toBeNull();
    expect(screen.queryByTestId("provider-message-recipients-read-signed-out")).toBeNull();
    expect(reads("/service-provider/messages/recipients")).toBe(2);

    await act(async () => { forPepper.fail(signedOut); });

    // No recipient is selectable: the picker holds its one line, and that line is the sign-in words.
    const options = within(screen.getByTestId("provider-message-to")).getAllByRole("option");
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(options[0]).toHaveValue("");
    expect(screen.queryByRole("option", { name: "Olive · owner" })).toBeNull();
    expect(screen.getByTestId("provider-message-to")).toBeDisabled();
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();
    // No further read is started.
    expect(reads("/service-provider/messages/recipients")).toBe(2);
  });

  test("a 401 on the recipients read says to sign in again under the picker, with its link, and nothing to try again", async () => {
    const first = held();
    answers["/service-provider/messages/recipients"] = [() => first.promise];
    show();
    await pickHorse();
    fireEvent.change(screen.getByTestId("provider-message-subject"), { target: { value: "Hoof check" } });
    // Just before the 401: the picker says it is loading, and nothing is said under it.
    expect(await screen.findByRole("option", { name: "Loading recipients…" })).toBeInTheDocument();
    expect(screen.queryByTestId("provider-message-recipients-read-signed-out")).toBeNull();

    await act(async () => { first.fail(signedOut); });

    const line = screen.getByTestId("provider-message-recipients-read-signed-out");
    expect(line).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(within(line).getByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
    expect(screen.getByTestId("provider-message-form")).toContainElement(line);
    expect(placeholder()).toHaveTextContent(/^Sign in again to see this\.$/);
    expect(screen.queryByTestId("provider-message-recipients-read-failed")).toBeNull();
    expect(screen.queryByTestId("provider-message-recipients-read-refused")).toBeNull();
    expect(within(screen.getByTestId("provider-message-form")).queryByRole("button", { name: /Try/ })).toBeNull();
    expect(screen.getByTestId("provider-messages")).not.toHaveTextContent("could not be loaded");
    expect(screen.queryByText("Nobody can receive messages about this horse")).toBeNull();
    expect(screen.queryByText("Not authenticated")).toBeNull();
    // What the person typed stays, Send waits, and no further read is started.
    expect(screen.getByTestId("provider-message-subject")).toHaveValue("Hoof check");
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();
    expect(reads("/service-provider/messages/recipients")).toBe(1);
  });
});
