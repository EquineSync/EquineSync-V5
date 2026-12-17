// FF-01-R006: "A missing widget shows its exact empty, create or denied state." On the provider dashboard each list says
// what its read did: still loading, refused, failed (with Try again), or answered with nothing. A failed read never
// reads as empty, and a refused refresh takes away rows the person may no longer see.
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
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

// The four lists that share one read helper: where each reads, what it says when the read answers with nothing, the
// editor whose success reloads it, and one row it can show.
const LISTS = [
  { name: "documents", url: "/service-provider/documents", testid: "provider-documents-list", what: "Provider documents", empty: /^No documents yet\./,
    nothing: { items: [] }, adapter: "provider_document_editor", form: "provider-document-form",
    some: { items: [{ id: "d1", title: "Lameness exam", filename: "exam.pdf", horse_name: "Juniper", kind: "vet_report", status: "uploaded", uploaded_at: "2026-11-01" }] },
    row: "provider-document-d1" },
  { name: "client requests", url: "/service-provider/client-requests", testid: "provider-clients-list", what: "Client requests", empty: /^No client requests yet\.$/,
    nothing: [], adapter: "provider_client_editor", form: "provider-client-request-form", some: [{ id: "r1", owner_email: "olive@example.com", status: "pending", horse_ids: [] }],
    row: "provider-client-request-r1" },
  { name: "care schedules", url: "/service-provider/care-schedules", testid: "provider-care-schedules-list", what: "Care schedules", empty: /^No schedules yet\.$/,
    nothing: [], adapter: "provider_reminder_editor", form: "provider-care-schedule-form", some: [{ id: "s1", horse_name: "Juniper", label: "Farrier", interval_days: 42, next_due_date: "2026-12-01" }],
    row: "provider-care-schedule-s1" },
  { name: "messages", url: "/service-provider/messages", testid: "provider-messages-list", what: "Messages", empty: /^No messages yet\.$/,
    nothing: { items: [] }, adapter: "provider_message_editor", form: "provider-message-form",
    some: { items: [{ id: "m1", subject: "Hoof check", body: "Looks good", horse_name: "Juniper", to_name: "Olive", created_at: "2026-11-01" }] },
    row: "provider-message-m1" },
];

const failed = () => Promise.reject(Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: { detail: "boom" } } }));
const refused = () => Promise.reject(Object.assign(new Error("Request failed with status code 403"), { response: { status: 403, data: { detail: "premium_required" } } }));
const never = () => new Promise(() => {});
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
let answers;   // url -> list of answers, used in order; the last one repeats
const serve = (url) => {
  const queue = answers[url];
  if (!queue) return Promise.resolve({ data: url === "/service-provider/reports" ? { items: FAMILIES } : { items: [] } });
  const next = queue.length > 1 ? queue.shift() : queue[0];
  return typeof next === "function" ? next() : Promise.resolve({ data: next });
};

beforeEach(() => {
  jest.clearAllMocks();
  answers = { "/service-provider/operating-center": [center] };
  api.get.mockImplementation((url) => serve(url));
});
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);

describe.each(LISTS)("$name", (list) => {
  test("a failed read says so and offers Try again; it never shows the empty line", async () => {
    answers[list.url] = [failed, list.nothing];
    show();
    const problem = await screen.findByTestId(`${list.testid}-read-failed`, {}, { timeout: 5000 });
    expect(problem).toHaveTextContent(`${list.what} could not be loaded. Check your connection before assuming there are none.`);
    expect(problem).toHaveAttribute("role", "alert");
    expect(screen.queryByText(list.empty)).toBeNull();
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(list.empty)).toBeInTheDocument();
    expect(screen.queryByTestId(`${list.testid}-read-failed`)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-stale`)).toBeNull();   // a good answer clears the failure
  });

  test("while Try again is in flight the failure says so, and can't be pressed twice", async () => {
    answers[list.url] = [failed, never];
    show();
    const problem = await screen.findByTestId(`${list.testid}-read-failed`, {}, { timeout: 5000 });
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
    const button = await within(screen.getByTestId(`${list.testid}-read-failed`)).findByRole("button", { name: "Trying again…" });
    expect(button).toBeDisabled();
    expect(screen.queryByText(list.empty)).toBeNull();
  });

  test("a refused read is named, with no Try again, no empty line and no form to create with", async () => {
    answers[list.url] = [refused];
    show();
    const problem = await screen.findByTestId(`${list.testid}-read-refused`, {}, { timeout: 5000 });
    expect(problem).toHaveTextContent(`${list.what} aren't available to you.`);
    expect(within(problem).queryByRole("button")).toBeNull();
    expect(screen.queryByText(list.empty)).toBeNull();
    expect(screen.queryByTestId(list.form)).toBeNull();   // the server refuses the create the same way
  });

  test("a newer refusal wins over an older answer that lands after it", async () => {
    const older = deferred(), newer = deferred();
    answers[list.url] = [failed, () => older.promise, () => newer.promise];
    show();
    const problem = await screen.findByTestId(`${list.testid}-read-failed`, {}, { timeout: 5000 });
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));   // the older read
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });            // a save reloads: the newer read
    await act(async () => { newer.reject({ response: { status: 403 } }); });
    expect(await screen.findByTestId(`${list.testid}-read-refused`)).toBeInTheDocument();
    await act(async () => { older.resolve({ data: list.some }); });
    expect(screen.getByTestId(`${list.testid}-read-refused`)).toBeInTheDocument();
    expect(screen.queryByTestId(list.row)).toBeNull();
  });

  test("while the read is in flight it says loading, not empty", async () => {
    answers[list.url] = [never];
    show();
    expect(await screen.findByTestId(`${list.testid}-loading`, {}, { timeout: 5000 })).toHaveTextContent("Loading…");
    expect(screen.queryByText(list.empty)).toBeNull();
  });

  test("a failed refresh keeps the rows and says they may be out of date; a refused one takes them away", async () => {
    answers[list.url] = [list.some, failed, refused, failed];
    show();
    expect(await screen.findByTestId(list.row, {}, { timeout: 5000 })).toBeInTheDocument();
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });
    expect(await screen.findByTestId(`${list.testid}-read-stale`)).toHaveTextContent(`${list.what} could not be refreshed, so this list may be out of date.`);
    expect(screen.getByTestId(list.row)).toBeInTheDocument();
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });
    expect(await screen.findByTestId(`${list.testid}-read-refused`)).toBeInTheDocument();
    expect(screen.queryByTestId(list.row)).toBeNull();
    expect(screen.queryByTestId(`${list.testid}-read-stale`)).toBeNull();
    // After a refusal nothing is known, so a later failure is a failed read: never stale, never empty.
    await act(async () => { mockEditors[list.adapter].onSuccess({}); });
    expect(await screen.findByTestId(`${list.testid}-read-failed`)).toBeInTheDocument();
    expect(screen.queryByTestId(`${list.testid}-read-stale`)).toBeNull();
    expect(screen.queryByText(list.empty)).toBeNull();
    expect(screen.queryByTestId(list.row)).toBeNull();
  });
});

describe("reports", () => {
  test("a failed read says so with Try again, instead of loading for ever", async () => {
    answers["/service-provider/reports"] = [failed, { items: FAMILIES }];
    show();
    const problem = await screen.findByTestId("provider-reports-read-failed", {}, { timeout: 5000 });
    expect(problem).toHaveTextContent("Report families could not be loaded.");
    expect(screen.queryByText("Loading report families...")).toBeNull();
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("provider-report-visits-xlsx")).toBeInTheDocument();
  });

  test("loading says loading; an answer with no families says there are none", async () => {
    answers["/service-provider/reports"] = [never];
    const { unmount } = show();
    expect(await screen.findByText("Loading report families...", {}, { timeout: 5000 })).toBeInTheDocument();
    unmount();
    answers["/service-provider/reports"] = [{ items: [] }];
    show();
    expect(await screen.findByTestId("provider-reports-empty", {}, { timeout: 5000 })).toHaveTextContent("No report families are available to you yet.");
    expect(screen.queryByText("Loading report families...")).toBeNull();
  });
});

describe("message recipients", () => {
  const pickHorse = async () => {
    fireEvent.change(await screen.findByTestId("provider-message-horse", {}, { timeout: 5000 }), { target: { value: "h1" } });
  };
  const placeholder = () => within(screen.getByTestId("provider-message-to")).getAllByRole("option")[0];

  test("before a horse is chosen the picker asks for one, and Send waits for a recipient", async () => {
    show();
    await screen.findByTestId("provider-message-horse", {}, { timeout: 5000 });
    expect(placeholder()).toHaveTextContent("Choose a horse first");
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();
  });

  test("a failed recipient read says so, not 'Choose a horse first', and Try again reads again", async () => {
    answers["/service-provider/messages/recipients"] = [failed, { recipients: [{ user_id: "o1", name: "Olive", relation: "owner" }] }];
    show();
    await pickHorse();
    const problem = await screen.findByTestId("provider-message-recipients-read-failed");
    expect(problem).toHaveTextContent("Recipients could not be loaded.");
    expect(placeholder()).toHaveTextContent("Recipients could not be loaded");
    expect(placeholder()).not.toHaveTextContent("Choose a horse first");
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("option", { name: "Olive · owner" })).toBeInTheDocument();
    expect(placeholder()).toHaveTextContent("Choose recipient");
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();
    fireEvent.change(screen.getByTestId("provider-message-to"), { target: { value: "o1" } });
    expect(screen.getByTestId("provider-message-send")).toBeEnabled();
  });

  test("after a horse change, Send waits for that horse's recipients", async () => {
    answers["/service-provider/operating-center"] = [{ ...center, shared_horses: [{ id: "h1", name: "Juniper" }, { id: "h2", name: "Pepper" }] }];
    answers["/service-provider/messages/recipients"] = [{ recipients: [{ user_id: "o1", name: "Olive", relation: "owner" }] }, never];
    show();
    await pickHorse();
    await screen.findByRole("option", { name: "Olive · owner" });
    fireEvent.change(screen.getByTestId("provider-message-to"), { target: { value: "o1" } });
    expect(screen.getByTestId("provider-message-send")).toBeEnabled();
    fireEvent.change(screen.getByTestId("provider-message-horse"), { target: { value: "h2" } });
    expect(await screen.findByRole("option", { name: "Loading recipients…" })).toBeInTheDocument();
    expect(screen.getByTestId("provider-message-send")).toBeDisabled();   // never Olive, about Pepper
  });

  test("a late answer for the previous horse never replaces this horse's recipients", async () => {
    const forJuniper = deferred(), forPepper = deferred();
    answers["/service-provider/operating-center"] = [{ ...center, shared_horses: [{ id: "h1", name: "Juniper" }, { id: "h2", name: "Pepper" }] }];
    answers["/service-provider/messages/recipients"] = [() => forJuniper.promise, () => forPepper.promise];
    show();
    await pickHorse();                                                                         // Juniper: held
    fireEvent.change(screen.getByTestId("provider-message-horse"), { target: { value: "h2" } }); // then Pepper
    await act(async () => { forPepper.resolve({ data: { recipients: [{ user_id: "b1", name: "Bob", relation: "owner" }] } }); });
    expect(await screen.findByRole("option", { name: "Bob · owner" })).toBeInTheDocument();
    await act(async () => { forJuniper.resolve({ data: { recipients: [{ user_id: "o1", name: "Olive", relation: "owner" }] } }); });
    expect(screen.queryByRole("option", { name: "Olive · owner" })).toBeNull();   // Juniper's people, never Pepper's
    expect(screen.getByRole("option", { name: "Bob · owner" })).toBeInTheDocument();
  });

  test("a failed recipients read keeps a recipient restored from a draft", async () => {
    answers["/service-provider/messages/recipients"] = [failed, { recipients: [{ user_id: "o1", name: "Olive", relation: "owner" }] }];
    show();
    await screen.findByTestId("provider-message-horse", {}, { timeout: 5000 });
    await act(async () => { mockEditors.provider_message_editor.setForm({ horse_id: "h1", to_user_id: "o1", subject: "Hoof", body: "Check" }); });
    const problem = await screen.findByTestId("provider-message-recipients-read-failed");
    fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
    await screen.findByRole("option", { name: "Olive · owner" });
    expect(screen.getByTestId("provider-message-to")).toHaveValue("o1");
    expect(screen.getByTestId("provider-message-send")).toBeEnabled();
  });

  test("a horse with nobody to write to says so", async () => {
    answers["/service-provider/messages/recipients"] = [{ recipients: [] }];
    show();
    await pickHorse();
    await screen.findByText("Nobody can receive messages about this horse");
    expect(placeholder()).toHaveTextContent("Nobody can receive messages about this horse");
  });
});

describe("a capability withdrawn and given back", () => {
  test("rows shown before it was withdrawn are never shown again as if answered", async () => {
    const locked = { ...center, entitlements: { capabilities: { ...GRANTED, client_invites: "locked" } } };
    answers["/service-provider/operating-center"] = [center, locked, center];
    answers["/service-provider/client-requests"] = [LISTS[1].some, never];
    show();
    expect(await screen.findByTestId("provider-client-request-r1", {}, { timeout: 5000 })).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: /Refresh/ })[0]);   // withdrawn
    expect(await screen.findByTestId("provider-clients-locked")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: /Refresh/ })[0]);   // given back; its read never answers
    expect(await screen.findByTestId("provider-clients-list-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-client-request-r1")).toBeNull();
  });
});

describe("a refused list keeps a pending action's receipt check", () => {
  test("the recovery status stays when the form goes", async () => {
    answers["/service-provider/client-requests"] = [refused];
    show();
    await screen.findByTestId("provider-clients-list-read-refused", {}, { timeout: 5000 });
    expect(screen.queryByTestId("provider-client-request-form")).toBeNull();
    expect(within(screen.getByTestId("provider-clients")).getByTestId("operational-recovery-status-stub")).toBeInTheDocument();
  });
});

describe("horse certificates", () => {
  test("a horse that drops out after a refresh no longer has its documents shown", async () => {
    const two = { ...center, shared_horses: [{ id: "h1", name: "Juniper" }, { id: "h2", name: "Pepper" }] };
    answers["/service-provider/operating-center"] = [two, { ...center, shared_horses: [{ id: "h1", name: "Juniper" }] }];
    show();
    fireEvent.change(await screen.findByTestId("provider-horse-certificates-horse", {}, { timeout: 5000 }), { target: { value: "h2" } });
    expect(screen.getByTestId("horse-documents-stub")).toHaveTextContent("h2");
    fireEvent.click(screen.getAllByRole("button", { name: /Refresh/ })[0]);   // Pepper's grant has ended
    await waitFor(() => expect(screen.getByTestId("horse-documents-stub")).toHaveTextContent("h1"));
    expect(screen.getByTestId("provider-horse-certificates-horse")).toHaveValue("h1");
  });
});

test("FF-06-R008-A: a corrected vet record on the provider's panel shows its label", async () => {
  answers["/service-provider/operating-center"] = [{ ...center, recent_vet_records: [{ id: "vr1", horse_id: "h1", title: "Lameness re-check",
    date: "2026-11-03", correction_state: "corrected" }] }];
  show();
  expect(await screen.findByTestId("correction-label-vr1")).toHaveTextContent("Corrected");
});
