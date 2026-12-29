jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, preserve: jest.fn().mockResolvedValue(true), restore: jest.fn(), error: "", busy: false }) }));
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../../lib/api";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import { sealRecovery } from "../../lib/recoveryLifecycle";
import BarnStep from "./BarnStep";
import CrudStep from "./CrudStep";
import { CsvImportPanel, OwnersStep, HorsesStep, RidersStep } from "./RecordsStep";
import OperationsSetupStep from "./OperationsSetupStep";
import StaffStep from "./StaffStep";
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, track: jest.fn() }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null, refresh: jest.fn() }) }));
jest.mock("./FormPrimitives", () => ({ Field: ({ label, value, onChange, testid, type }) => <label>{label}<input data-testid={testid} type={type} value={value ?? ""} onChange={e => onChange(e.target.value)} /></label>, Select: ({ label, value, onChange, options, testid }) => <label>{label}<select data-testid={testid} value={value} onChange={e => onChange(e.target.value)}><option value="" />{options.map(o => <option key={o.v} value={o.v}>{o.l}</option>)}</select></label> }));
let recovery, latest;
const change = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const draft = (adapter, subject) => [...latest].reverse().find(o => o.adapter === adapter && (!subject || o.subjectId === subject));
beforeEach(() => {
  latest = []; recovery = { status: "account", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation(o => { latest.push(o); return recovery; }); api.get.mockReset(); api.post.mockReset(); api.delete.mockReset();
  api.get.mockImplementation(path => Promise.resolve({ data: path.startsWith("/onboarding/sources/") ? { data: { name: "Barn", title: "Location board", disciplines: ["Dressage"] }, source_version: "version-1" } : path.startsWith("/feature-modules/") ? { records: [] } : [] }));
});
test("facility disciplines remain raw and restore without saving", async () => {
  render(<BarnStep onAnyChange={jest.fn()} />); await screen.findByTestId("barn-disc"); change("barn-disc", "Dressage, , unfinished,"); expect(draft("onboarding_barn").value.form.disciplines).toBe("Dressage, , unfinished,");
  act(() => draft("onboarding_barn").onRestore({ form: { name: "Retained", disciplines: "A,, B," }, baseVersion: "old" })); expect(screen.getByTestId("barn-disc")).toHaveValue("A,, B,"); expect(api.post).not.toHaveBeenCalled();
  expect(api.get).toHaveBeenCalledWith("/onboarding/sources/barn", { _expectedUser: "manager", _expectedBarn: "barn" });
});
test.each([[false, "America/Denver"], [true, "America/New_York"], [undefined, "America/New_York"]])(
  "the zone is suggested from the browser only when the server says none is stored (stored: %p)", async (stored, shown) => {
    const spy = jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({ timeZone: "America/Denver" }) });
    api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/New_York", timezone_stored: stored }, source_version: "version-1" } }));
    render(<BarnStep onAnyChange={jest.fn()} />);
    await waitFor(() => expect(screen.getByTestId("barn-tz")).toHaveValue(shown));
    spy.mockRestore();
  });
test("a browser that cannot say leaves the list unpicked, so the default cannot be saved by accident", async () => {
  const spy = jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({}) });
  api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/New_York", timezone_stored: false }, source_version: "version-1" } }));
  render(<BarnStep onAnyChange={jest.fn()} />);
  await screen.findByTestId("barn-disc");
  await waitFor(() => expect(screen.getByTestId("barn-tz")).toHaveValue(""));
  expect(screen.queryByTestId("barn-tz-suggested")).not.toBeInTheDocument();
  spy.mockRestore();
});
test("a restored draft with a zone the person chose is not called a suggestion", async () => {
  const spy = jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({ timeZone: "America/Denver" }) });
  api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/New_York", timezone_stored: false }, source_version: "version-1" } }));
  render(<BarnStep onAnyChange={jest.fn()} />);
  await screen.findByTestId("barn-tz-suggested");
  act(() => draft("onboarding_barn").onRestore({ form: { name: "Barn", disciplines: "", timezone: "America/Chicago" }, baseVersion: "version-1" }));
  await waitFor(() => expect(screen.getByTestId("barn-tz")).toHaveValue("America/Chicago"));
  expect(screen.queryByTestId("barn-tz-suggested")).not.toBeInTheDocument();
  spy.mockRestore();
});
test("opening setup saves nothing, and a suggested zone is sent only when the person saves", async () => {
  const spy = jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({ timeZone: "America/Denver" }) });
  api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/New_York", timezone_stored: false }, source_version: "version-1" } }));
  render(<BarnStep onAnyChange={jest.fn()} />);
  await waitFor(() => expect(screen.getByTestId("barn-tz")).toHaveValue("America/Denver"));
  expect(screen.getByTestId("barn-tz-suggested")).toHaveTextContent("Save to use it.");
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValue({ data: { state: "completed" } });
  await waitFor(() => expect(screen.getByTestId("barn-save")).toBeEnabled());
  fireEvent.click(screen.getByTestId("barn-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][0]).toBe("/onboarding/commands/barn");
  expect(api.post.mock.calls[0][1].data.timezone).toBe("America/Denver");
  spy.mockRestore();
});
test("choosing a zone is no longer a suggestion, and a stored zone never was", async () => {
  const spy = jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({ timeZone: "America/Denver" }) });
  api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/New_York", timezone_stored: false }, source_version: "version-1" } }));
  const view = render(<BarnStep onAnyChange={jest.fn()} />);
  await screen.findByTestId("barn-tz-suggested");
  change("barn-tz", "America/Chicago");
  expect(screen.queryByTestId("barn-tz-suggested")).not.toBeInTheDocument();
  view.unmount();
  api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/New_York", timezone_stored: true }, source_version: "version-1" } }));
  render(<BarnStep onAnyChange={jest.fn()} />);
  await waitFor(() => expect(screen.getByTestId("barn-tz")).toHaveValue("America/New_York"));
  expect(screen.queryByTestId("barn-tz-suggested")).not.toBeInTheDocument();
  spy.mockRestore();
});
test("a saved zone that is not on the list stays selected", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: { data: { name: "Barn", disciplines: [], timezone: "America/Boise", timezone_stored: true }, source_version: "version-1" } }));
  render(<BarnStep onAnyChange={jest.fn()} />);
  await waitFor(() => expect(screen.getByTestId("barn-tz")).toHaveValue("America/Boise"));
});
test("invalid CRUD number remains raw and cannot become zero or NaN", async () => {
  render(<CrudStep kind="inventory" onAnyChange={jest.fn()} />); change("inventory-name", "Hay"); change("inventory-category", "hay"); change("inventory-quantity", "1e-"); expect(draft("onboarding_crud").value.form.quantity).toBe("1e-");
  fireEvent.click(screen.getByTestId("inventory-add")); await screen.findByText("On hand must be a finite decimal number or left unknown."); expect(api.post).not.toHaveBeenCalled(); expect(screen.getByTestId("inventory-quantity")).toHaveValue("1e-");
});
test("roster read failure is not presented as an empty roster or working waiver consent", async () => {
  api.get.mockRejectedValue(new Error("Denied")); render(<OwnersStep onAnyChange={jest.fn()} />); await screen.findByText("The current roster could not be loaded."); expect(screen.queryByText("No records yet.")).not.toBeInTheDocument(); expect(screen.queryByText("Liability waiver signed")).not.toBeInTheDocument();
});
test("horse and rider forms retain raw invalid numeric input", async () => {
  const view = render(<MemoryRouter><HorsesStep onAnyChange={jest.fn()} /></MemoryRouter>); change("horses-age", "pending"); expect(draft("onboarding_records", "horses").value.form.age).toBe("pending"); await act(async () => {}); view.unmount();
  render(<RidersStep onAnyChange={jest.fn()} />); change("riders-age", "13-"); expect(draft("onboarding_records", "riders").value.form.age).toBe("13-"); await act(async () => {});
});
test("CSV restoration and editing each require fresh preview, never automatic import", async () => {
  render(<CsvImportPanel kind="owners" onAnyChange={jest.fn()} />); act(() => draft("onboarding_csv").onRestore({ csvText: "full_name\nPat", baseVersion: "new" })); expect(screen.getByTestId("owners-csv-text")).toHaveValue("full_name\nPat"); expect(screen.queryByTestId("owners-csv-commit")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValue({ data: { rows: [{ full_name: "Pat" }], count: 1, source_version: "reviewed-source", row_reviews: [{ status: "ready" }], review_summary: { ready: 1 }, commit_allowed: true } }); fireEvent.click(screen.getByTestId("owners-csv-preview")); await screen.findByTestId("owners-csv-commit"); change("owners-csv-text", "full_name\nNew Pat"); expect(screen.queryByTestId("owners-csv-commit")).not.toBeInTheDocument();
});
test("late preview for older CSV cannot authorize rows after input changes", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; })); render(<CsvImportPanel kind="owners" defaultOpen onAnyChange={jest.fn()} />); change("owners-csv-text", "full_name\nPat"); fireEvent.click(screen.getByTestId("owners-csv-preview")); change("owners-csv-text", "full_name\nNew"); await act(async () => resolve({ data: { rows: [{ full_name: "Pat" }], source_version: "stale" } })); expect(screen.queryByTestId("owners-csv-commit")).not.toBeInTheDocument();
});
test("partial CSV receipt retains raw input for held and failed rows", async () => {
  render(<CsvImportPanel kind="riders" defaultOpen onAnyChange={jest.fn()} />); change("riders-csv-text", "full_name,age\nPat,18\nMinor,13");
  api.post.mockResolvedValueOnce({ data: { rows: [{ full_name: "Pat", age: 18 }], count: 1, source_version: "v", row_reviews: [{ status: "ready" }], review_summary: { ready: 1 }, commit_allowed: true } }).mockResolvedValueOnce({ data: { state: "completed", result: { created: 1, skipped: 0, held: 1, errors: 1 } } });
  fireEvent.click(screen.getByTestId("riders-csv-preview")); await screen.findByTestId("riders-csv-commit"); fireEvent.click(screen.getByTestId("riders-csv-select-1")); fireEvent.click(screen.getByTestId("riders-csv-commit")); await screen.findByText(/1 errors.*original text and row results are retained/);
  expect(screen.getByTestId("riders-csv-text")).toHaveValue("full_name,age\nPat,18\nMinor,13"); expect(recovery.complete).not.toHaveBeenCalled(); expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ csvText: "full_name,age\nPat,18\nMinor,13", pendingCreate: null }));
});
test("oversize CSV remains visible with honest recovery limit and disabled import", () => {
  render(<CsvImportPanel kind="owners" defaultOpen onAnyChange={jest.fn()} />); change("owners-csv-text", "x".repeat(190 * 1024)); expect(screen.getByText(/too large for protected recovery/)).toBeInTheDocument(); expect(screen.getByTestId("owners-csv-preview")).toBeDisabled();
});
test("sharing restoration contains no visibility consent or automatic write", async () => {
  render(<OperationsSetupStep onAnyChange={jest.fn()} />); await waitFor(() => expect(screen.getByTestId("location-share-title")).toHaveValue("Location board"));
  act(() => draft("onboarding_operations", "location-share").onRestore({ form: { title: "Private draft", note: "Team note" }, baseVersion: "old" })); expect(screen.getByTestId("location-share-title")).toHaveValue("Private draft"); expect(draft("onboarding_operations", "location-share").value.form).not.toHaveProperty("enabled"); expect(api.post).not.toHaveBeenCalled();
});
test("operational quick-add uses the backend's nested feature-record payload", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "stall-1" } } }); render(<OperationsSetupStep onAnyChange={jest.fn()} />); change("stall-map-stall_id", "Stall 1"); change("stall-map-horse_name", "Valencia"); fireEvent.click(screen.getByTestId("stall-map-quick-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalled()); expect(api.post.mock.calls[0]).toEqual(["/onboarding/commands/stall-map", expect.objectContaining({ data: { data: expect.objectContaining({ stall_id: "Stall 1", horse_name: "Valencia" }) } }), { _expectedUser: "manager", _expectedBarn: "barn" }]);
});
test("staff restoration excludes private links and send approval; privacy lock clears input", async () => {
  render(<MemoryRouter><StaffStep onAnyChange={jest.fn()} /></MemoryRouter>); change("staff-email", "person@example.test"); expect(draft("onboarding_staff").value.form).toEqual({ email: "person@example.test", full_name: "", role: "trainer" });
  act(() => draft("onboarding_staff").onRestore({ form: { email: "restored@example.test", role: "trainer" }, pendingCreate: { request_id: "prior" } })); expect(api.post).not.toHaveBeenCalled(); await act(async () => sealRecovery()); expect(screen.getByTestId("staff-email")).toHaveValue("");
});
test("async CSV file bytes cannot repaint after lock", async () => {
  let resolve; const file = { text: () => new Promise(r => { resolve = r; }) }; render(<CsvImportPanel kind="owners" defaultOpen onAnyChange={jest.fn()} />); fireEvent.change(screen.getByTestId("owners-csv-file"), { target: { files: [file] } }); await waitFor(() => expect(resolve).toEqual(expect.any(Function))); await act(async () => sealRecovery()); await act(async () => resolve("full_name\nPrivate person")); expect(screen.getByTestId("owners-csv-text")).toHaveValue("");
});
test("a CSV receipt missing its error count cannot clear the original text", async () => {
  render(<CsvImportPanel kind="owners" defaultOpen />); change("owners-csv-text", "full_name\nPat");
  api.post.mockResolvedValueOnce({ data: { rows: [{ full_name: "Pat" }], count: 1, source_version: "v", row_reviews: [{ status: "ready" }], review_summary: { ready: 1 }, commit_allowed: true } }).mockResolvedValueOnce({ data: { state: "completed", result: { created: 1, skipped: 0, held: 0 } } });
  fireEvent.click(screen.getByTestId("owners-csv-preview")); await screen.findByTestId("owners-csv-commit"); fireEvent.click(screen.getByTestId("owners-csv-select-1")); fireEvent.click(screen.getByTestId("owners-csv-commit")); await screen.findByText(/still awaiting a verified receipt/);
  expect(screen.getByTestId("owners-csv-text")).toHaveValue("full_name\nPat"); expect(recovery.complete).not.toHaveBeenCalled();
});
test("management owner-list failure leaves an accessible retry and blocks incomplete horse creation", async () => {
  api.get.mockImplementation(path => path === "/horses/owner-options" ? Promise.reject(new Error("Offline")) : Promise.resolve({ data: [] }));
  render(<MemoryRouter><HorsesStep onAnyChange={jest.fn()} /></MemoryRouter>); await screen.findByText(/Horse owners could not be loaded/); change("horses-name", "Valencia"); expect(screen.getByTestId("horses-add")).toHaveTextContent("Add Horse"); fireEvent.click(screen.getByTestId("horses-add")); await screen.findByText("Owner is required");
  expect(screen.getByRole("button", { name: "Retry Owner List" })).toBeEnabled(); expect(screen.getByRole("link", { name: "Open Owner Setup" })).toHaveAttribute("href", "/setup/facility?step=owners"); expect(api.post).not.toHaveBeenCalled();
});
test("existing recurring-schedule bulk CSV path still renders, without exposing a wizard step", () => {
  render(<CsvImportPanel kind="recurring_schedules" defaultOpen />); expect(screen.getByTestId("recurring_schedules-csv-text")).toBeInTheDocument();
});
test("known failed invitation email is reported without claiming the invitation was delivered", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "invite-1", mail_status: "error" } } });
  render(<MemoryRouter><StaffStep onAnyChange={jest.fn()} /></MemoryRouter>); change("staff-email", "person@example.test"); fireEvent.click(screen.getByTestId("staff-invite"));
  await screen.findByText(/Invitation recorded\. Email sending failed/); expect(api.post).toHaveBeenCalledTimes(1);
});


test("inventory unknown readback stays unknown and a recovered explicit zero remains visible", async () => {
  api.get.mockResolvedValue({ data: [{ id: "hay-1", category: "hay", name: "Reviewed hay", quantity: null, unit: "bales", low_stock: true }] });
  render(<CrudStep kind="inventory" onAnyChange={jest.fn()} />);
  await screen.findByText("hay · Reviewed hay · Unknown bales");
  act(() => draft("onboarding_crud", "inventory").onRestore({ form: { category: "hay", name: "Zero stock", quantity: 0 } }));
  expect(screen.getByTestId("inventory-quantity")).toHaveValue("0");
  expect(api.post).not.toHaveBeenCalled();
});

test("blank inventory input is omitted, while explicit zero is included in the reviewed create command", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "new-hay" } } });
  render(<CrudStep kind="inventory" onAnyChange={jest.fn()} />);
  change("inventory-name", "Unknown stock"); change("inventory-category", "hay"); change("inventory-quantity", "  ");
  fireEvent.click(screen.getByTestId("inventory-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].data).not.toHaveProperty("quantity");
  await waitFor(() => expect(screen.getByTestId("inventory-name")).toHaveValue(""));
  change("inventory-name", "Confirmed zero"); change("inventory-category", "hay"); change("inventory-quantity", "0");
  fireEvent.click(screen.getByTestId("inventory-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].data.quantity).toBe(0);
});
test("deleting a saved equipment item names the version the list showed", async () => {
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/feature-modules/equipment" ? { records: [{ id: "eq1", record_version: "v-eq1", data: { name: "Saddle" } }] } : path.startsWith("/onboarding/sources/") ? { data: { title: "Location board" }, source_version: "version-1" } : path.startsWith("/feature-modules/") ? { records: [] } : [] }));
  api.delete.mockResolvedValue({ data: { ok: true } }); jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<OperationsSetupStep onAnyChange={jest.fn()} />); fireEvent.click(await screen.findByTestId("equipment-remove-eq1"));
  await waitFor(() => expect(api.delete).toHaveBeenCalled());
  const [url, config] = api.delete.mock.calls[0]; expect(url).toBe("/feature-modules/equipment/records/eq1"); expect(config.headers["If-Match"]).toBe("v-eq1");
  window.confirm.mockRestore();
});

// Reliability R1 (13 Nov 2026, the limiter's review): the Team step's own resend words the daily invitation limit
// with the time sending can start again, instead of "delivery could not be confirmed".
test("a resend refused by the invitation mail limit says when sending can start again", async () => {
  const base = api.get.getMockImplementation();
  api.get.mockImplementation(path => path === "/invites"
    ? Promise.resolve({ data: [{ id: "iv1", email: "a@example.com", role: "groom", status: "pending", sends: [] }] })
    : base(path));
  api.post.mockRejectedValue({ response: { status: 429, headers: { "retry-after": "3600" }, data: { detail: {
    code: "invitation_mail_limit", scope: "barn", retry_after_seconds: 3600,
    message: "Your barn has sent 100 invitation emails in the last 24 hours. You can send more later." } } } });
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><StaffStep onAnyChange={jest.fn()} /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("invite-resend-iv1"));
  expect(await screen.findByText(/^Your barn has sent 100 invitation emails in the last 24 hours\. You can send more after .+\.$/)).toBeInTheDocument();
  expect(screen.queryByText(/could not be confirmed/)).not.toBeInTheDocument();
});
