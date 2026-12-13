// FF-45-R005: the staff side of testimonial consents, against routes/testimonial_consents.py and the shapes
// core/testimonial_consents.py returns (_staff_view, get, usable, request's warnings, every refusal's detail).
import React from "react";
import fs from "fs";
import path from "path";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import AdminTestimonialConsents, { TestimonialConsentsEntry, requestBody } from "./AdminTestimonialConsents";
import AdminReports from "./AdminReports";
import { api } from "../../lib/api";
import { READ_NOT_SHOWN } from "../../lib/adminErrorText";
import { sealRecovery } from "../../lib/recoveryLifecycle";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  API: "",
  tokens: { getAccess: () => null },
  activeBarn: { get: () => null },
  parseDate: (s) => new Date(s),
  fmtDate: (s) => (s ? String(s).slice(0, 10) : "—"),
  fmtDateTime: (s) => (s ? String(s).slice(0, 16) : "—"),
}));
// The reader's local calendar day (lib/invoiceLocalDate), which the use check sends when its date is empty and the
// record's end date is judged against. After every fixture's own dates (the newest is 3 Dec), so the use check's
// answers for an empty date are ones the server gives these records, and before any real day this runs on, so a
// UTC date in its place shows. Revocations recorded during a test are stamped that day, as the server stamps them.
const TODAY = "2026-12-05";
jest.mock("../../lib/invoiceLocalDate", () => ({ localInvoiceDate: () => "2026-12-05" }));
let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, loading: false }) }));

const ROUTE = "/admin/testimonial-consents";
const SCORECARD = "/admin/pilot-close-scorecard";
const config = { _expectedUser: "es-staff", _expectedBarn: null };
const row = (over = {}) => ({
  id: "tcs_1", subject_user_id: "u-ada", subject_name: "Ada Rider", testimonial: "Best barn in the county.",
  media: ["quote"], channels: ["site", "social"], audience: "Prospective boarders", ends_on: "2027-12-31",
  incentive: { type: "none", disclosure: null }, terms_hash: "h".repeat(64), status: "requested", minor_at_request: false,
  subject_signature: null, guardian_authorization: null, decision: null, revocation: null,
  created_at: "2026-12-01T00:00:00+00:00", ...over,
});
const signed = (over = {}) => ({ by: "u-ada", account_name: "Ada Rider", typed_name: "Ada", terms_hash: "h".repeat(64),
  at: "2026-12-02T10:00:00+00:00", ...over });
const active = (over = {}) => row({ status: "active", subject_signature: signed(), active_from: "2026-12-02T10:00:00+00:00", ...over });
const inForce = (over = {}) => detail({ ...active(), in_force: true, missing: [], ...over });
// core.testimonial_consents._revocation: every revoked record carries one.
const revocation = (over = {}) => ({ by: "u-ada", role: "subject", reason: null, at: "2026-12-03T09:00:00+00:00", ...over });
const PHONED = revocation({ by: "es-staff", role: "staff", reason: "Phoned 4 Dec", at: `${TODAY}T12:00:00+00:00` });
const detail = (over = {}) => ({ ...row(), in_force: false, missing: ["the person's signature on these terms"], ...over });
const refused = (status, text, headers) => Object.assign(new Error(text || "refused"), { response: { status, data: text ? { detail: text } : {}, headers: headers || {} } });
const settle = async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };
const page = () => render(<MemoryRouter><AdminTestimonialConsents /></MemoryRouter>);
const reports = () => render(<MemoryRouter><AdminReports /></MemoryRouter>);
const REPORT = { window: "30d", window_days: 30, _partial: false, _unavailable: [], _coverage: { observed: 1, expected: 1 } };

// One answer per URL; anything not named is the reports page's own read.
const serve = (answers) => api.get.mockImplementation((url, cfg) => {
  const key = Object.keys(answers).find((k) => url === k);
  if (key === undefined) return Promise.resolve({ data: REPORT });
  const value = answers[key];
  const out = typeof value === "function" ? value(cfg) : value;
  return out instanceof Error ? Promise.reject(out) : Promise.resolve({ data: out });
});

beforeEach(() => {
  jest.clearAllMocks(); api.get.mockReset(); api.post.mockReset();
  mockUser = { id: "es-staff", role: "horse_owner", platform_role: "platform_admin" };
});

describe("the entry on Reports", () => {
  test("switched off (404): no entry and no link on Reports", async () => {
    serve({ [ROUTE]: refused(404, "Not found"), [SCORECARD]: refused(404, "Not found") });
    reports();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(ROUTE, { ...config, params: { status: "requested" } }));
    await settle();
    expect(screen.queryByTestId("admin-testimonial-consents-entry")).toBeNull();
    expect(screen.queryByText(/testimonial/i)).toBeNull();
  });

  test("on: Reports shows the entry, how many wait, and a link to the page", async () => {
    serve({ [ROUTE]: { items: [row(), row({ id: "tcs_2" })] }, [SCORECARD]: refused(404, "Not found") });
    reports();
    const entry = await screen.findByTestId("admin-testimonial-consents-entry");
    expect(within(entry).getByTestId("admin-testimonial-consents-waiting")).toHaveTextContent("2 waiting for a signature.");
    expect(within(entry).getByTestId("admin-testimonial-consents-open")).toHaveAttribute("href", "/admin/portal/testimonial-consents");
  });

  test("the list's cap of 500 is said as 500 or more", async () => {
    serve({ [ROUTE]: { items: Array.from({ length: 500 }, (_, i) => row({ id: `tcs_${i}` })) } });
    render(<MemoryRouter><TestimonialConsentsEntry /></MemoryRouter>);
    expect(await screen.findByTestId("admin-testimonial-consents-waiting")).toHaveTextContent("500 or more waiting for a signature.");
  });

  test.each(["support_admin", "read_only_auditor", "billing_admin", ""])("a %s platform role is never asked about it: no call, no entry", async (role) => {
    mockUser = { id: "es-staff", role: "horse_owner", platform_role: role };
    serve({ [ROUTE]: { items: [row()] }, [SCORECARD]: { rows: [] } });
    reports();
    await settle();
    expect(api.get.mock.calls.filter(([url]) => url === ROUTE || url === SCORECARD)).toEqual([]);
    expect(screen.queryByTestId("admin-testimonial-consents-entry")).toBeNull();
  });

  test.each([[refused(500, "Database unavailable")], [refused(502)], [new Error("Network Error")],
    [refused(403, "Platform role required: platform_admin, super_admin")]])(
    "a failed read (%s) leaves Reports without the entry", async (failure) => {
      serve({ [ROUTE]: failure });
      const { container } = render(<MemoryRouter><TestimonialConsentsEntry /></MemoryRouter>);
      await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === ROUTE)).toHaveLength(1));
      await settle();
      expect(container).toBeEmptyDOMElement();
    });

  test("a privileged-session refusal is left to the admin shell", async () => {
    serve({ [ROUTE]: refused(403, "Privileged session required", { "x-privileged-session": "expired_idle" }) });
    const { container } = render(<MemoryRouter><TestimonialConsentsEntry /></MemoryRouter>);
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  test("the page is a route under the admin portal, and the entry is on Reports", () => {
    const app = fs.readFileSync(path.join(__dirname, "..", "..", "App.js"), "utf8");
    expect(app).toContain('import AdminTestimonialConsents from "./pages/admin/AdminTestimonialConsents";');
    expect(app).toContain('<Route path="testimonial-consents" element={<AdminTestimonialConsents />} />');
    const portal = app.slice(app.indexOf('path="/admin/portal"'), app.indexOf("</Route>", app.indexOf('path="/admin/portal"')));
    expect(portal).toContain('path="testimonial-consents"');
  });
});

describe("the page", () => {
  test("switched off (404): nothing of the page shows", async () => {
    serve({ [ROUTE]: refused(404, "Not found") });
    const { container } = page();
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  test.each(["support_admin", "read_only_auditor"])("a %s opening it directly is told in the server's words", async (role) => {
    mockUser = { id: "es-staff", role: "horse_owner", platform_role: role };
    serve({ [ROUTE]: refused(403, "Platform role required: platform_admin, super_admin") });
    page();
    expect(await screen.findByTestId("admin-testimonial-consents-refused")).toHaveTextContent("Platform role required: platform_admin, super_admin");
    expect(screen.queryByTestId("admin-testimonial-consents-new")).toBeNull();
  });

  test("a privileged-session refusal of the list is left to the admin shell, not shown as a role refusal", async () => {
    // Every staff route runs require_platform_role, which refuses an expired privileged session this way
    // (core/privileged_session.py).
    serve({ [ROUTE]: refused(403, "Privileged session expired (30 minutes idle): sign in again", { "x-privileged-session": "expired_idle" }) });
    page();
    await settle();
    expect(screen.queryByTestId("admin-testimonial-consents-refused")).toBeNull();
    expect(screen.queryByText(/Privileged session expired/)).toBeNull();
  });

  test("a refusal with no words of its own reads plainly", async () => {
    mockUser = { id: "es-staff", role: "horse_owner", platform_role: "read_only_auditor" };
    serve({ [ROUTE]: refused(403) });
    page();
    expect(await screen.findByTestId("admin-testimonial-consents-refused")).toHaveTextContent("You don't have access.");
  });

  test("lists each request with words for its status, media and channels, and filters by status", async () => {
    serve({ [ROUTE]: (cfg) => ({ items: cfg.params.status === "active" ? [active({ id: "tcs_9" })]
      : [row(), row({ id: "tcs_2", status: "revoked", minor_at_request: true, revocation: revocation() })] }) });
    page();
    expect(await screen.findByTestId("admin-testimonial-consent-status-tcs_1")).toHaveTextContent("Waiting for a signature");
    expect(screen.getByTestId("admin-testimonial-consent-status-tcs_2")).toHaveTextContent("Revoked");
    expect(screen.getByTestId("admin-testimonial-consent-row-tcs_1")).toHaveTextContent("Written quote · Website, Social media · ends 2027-12-31");
    expect(screen.getByTestId("admin-testimonial-consent-row-tcs_2")).toHaveTextContent("a minor when requested");
    expect(screen.getByText(/EquineSync publishes nothing from here/)).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("admin-testimonial-consents-filter"), { target: { value: "active" } });
    expect(await screen.findByTestId("admin-testimonial-consent-status-tcs_9")).toHaveTextContent("Active");
    expect(api.get).toHaveBeenLastCalledWith(ROUTE, { ...config, params: { status: "active" } });
    expect(screen.queryByTestId("admin-testimonial-consent-row-tcs_1")).toBeNull();
  });

  test("a slow read for the old filter never shows under the new one", async () => {
    let slow;
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { items: [row()] } }))
      .mockImplementationOnce(() => new Promise((resolve) => { slow = resolve; }))
      .mockImplementationOnce(() => Promise.resolve({ data: { items: [] } }));
    page();
    await screen.findByTestId("admin-testimonial-consent-row-tcs_1");
    fireEvent.change(screen.getByTestId("admin-testimonial-consents-filter"), { target: { value: "active" } });
    fireEvent.change(screen.getByTestId("admin-testimonial-consents-filter"), { target: { value: "declined" } });
    expect(await screen.findByTestId("admin-testimonial-consents-empty")).toBeInTheDocument();
    await act(async () => { slow({ data: { items: [active({ id: "tcs_late" })] } }); });
    expect(screen.queryByTestId("admin-testimonial-consent-row-tcs_late")).toBeNull();
  });

  test.each([[refused(502)], [new Error("Network Error")]])("a failed first read (%s) shows one short line and Try again, none of the page", async (failure) => {
    api.get.mockRejectedValueOnce(failure).mockResolvedValueOnce({ data: { items: [row()] } });
    const { container } = page();
    const line = await screen.findByTestId("admin-testimonial-consents-error");
    expect(container).toHaveTextContent(/^This page could not be loaded\. Try again$/);
    expect(screen.queryByText("Testimonial consents")).toBeNull();
    expect(screen.queryByText(/EquineSync publishes nothing/)).toBeNull();
    expect(screen.queryByTestId("admin-testimonial-consents-filter")).toBeNull();
    fireEvent.click(within(line).getByText("Try again"));
    expect(await screen.findByTestId("admin-testimonial-consent-row-tcs_1")).toBeInTheDocument();
    expect(screen.getByText("Testimonial consents")).toBeInTheDocument();
  });

  test("a failed first read with the server's own words shows those words", async () => {
    api.get.mockRejectedValueOnce(refused(503, "Database unavailable"));
    const { container } = page();
    await screen.findByTestId("admin-testimonial-consents-error");
    expect(container).toHaveTextContent(/^Database unavailable Try again$/);
  });

  test("a failed re-read under another filter says so above the page and keeps it, without the other filter's rows", async () => {
    api.get.mockResolvedValueOnce({ data: { items: [row()] } }).mockRejectedValueOnce(refused(502));
    page();
    await screen.findByTestId("admin-testimonial-consent-row-tcs_1");
    fireEvent.change(screen.getByTestId("admin-testimonial-consents-filter"), { target: { value: "active" } });
    expect(await screen.findByTestId("admin-testimonial-consents-error")).toHaveTextContent("The consents could not be loaded.");
    expect(screen.getByText("Testimonial consents")).toBeInTheDocument();
    expect(screen.getByTestId("admin-testimonial-consents-filter")).toBeInTheDocument();
    expect(screen.queryByTestId("admin-testimonial-consent-row-tcs_1")).toBeNull();
  });

  test("a failed re-read under the same filter (after a write) keeps the rows it shows", async () => {
    let reads = 0, shown = detail();
    serve({ [ROUTE]: () => (++reads === 1 ? { items: [row()] } : refused(502)), [`${ROUTE}/tcs_1`]: () => shown });
    page();
    fireEvent.click(await screen.findByTestId("admin-testimonial-consent-row-tcs_1"));
    await screen.findByTestId("admin-testimonial-consent-detail-tcs_1");
    fireEvent.change(screen.getByLabelText(/Record a revocation given outside the app/), { target: { value: "Phoned 4 Dec" } });
    api.post.mockImplementationOnce(() => { shown = detail({ status: "revoked", revocation: PHONED }); return Promise.resolve({ data: shown }); });
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-revoke-save-tcs_1"));
    expect(await screen.findByTestId("admin-testimonial-consents-error")).toHaveTextContent(
      "The list could not be refreshed and may be out of date.");
    expect(reads).toBe(2);
    expect(screen.getByTestId("admin-testimonial-consent-row-tcs_1")).toBeInTheDocument();
  });
});

describe("one consent", () => {
  const open = async (answer) => {
    serve({ [ROUTE]: { items: [row()] }, [`${ROUTE}/tcs_1`]: answer });
    page();
    fireEvent.click(await screen.findByTestId("admin-testimonial-consent-row-tcs_1"));
    return screen.findByTestId("admin-testimonial-consent-detail-tcs_1");
  };

  test("an unsigned request says what it still lacks, and offers withdraw, revocation and a use check", async () => {
    const box = await open(detail());
    expect(within(box).getByTestId("admin-testimonial-consent-in-force-tcs_1")).toHaveTextContent("Not in force: missing the person's signature on these terms.");
    expect(within(box).getByTestId("admin-testimonial-consent-signature-tcs_1")).toHaveTextContent("The person has not signed.");
    expect(within(box).queryByTestId("admin-testimonial-consent-guardian-tcs_1")).toBeNull();
    expect(within(box).getByTestId("admin-testimonial-consent-withdraw-tcs_1")).toBeInTheDocument();
    expect(within(box).getByTestId("admin-testimonial-consent-revoke-tcs_1")).toBeInTheDocument();
  });

  test("a signed, active one names who signed, as what, and when", async () => {
    const box = await open(detail({ status: "active", in_force: true, missing: [], active_from: "2026-12-02T10:00:00+00:00",
      subject_signature: { by: "u-ada", account_name: "Ada Rider", typed_name: "Ada R.", at: "2026-12-02T10:00:00+00:00", terms_hash: "h".repeat(64) } }));
    expect(within(box).getByTestId("admin-testimonial-consent-in-force-tcs_1")).toHaveTextContent("In force now.");
    expect(within(box).getByTestId("admin-testimonial-consent-signature-tcs_1")).toHaveTextContent('Signed as "Ada R." by the account Ada Rider, 2026-12-02T10:00');
    expect(within(box).queryByTestId("admin-testimonial-consent-withdraw-tcs_1")).toBeNull();
  });

  test("its end date is judged on the reader's own day, not the UTC date", async () => {
    // Ends after the reader's day (mocked) but before any real date this runs on: a UTC date would call it past.
    // Created 1 Dec and signed 2 Dec, both before its end date, as the server requires.
    const box = await open(inForce({ ends_on: "2026-12-07" }));
    expect(within(box).getByTestId("admin-testimonial-consent-in-force-tcs_1")).toHaveTextContent("In force now.");
  });

  test("in force by its signatures but past its end date is not called in force", async () => {
    // Recorded 1 Jun 2025 to end 1 Jan 2026, signed the next day: get() still says in_force, since it doesn't check the end.
    const box = await open(detail({ status: "active", in_force: true, missing: [], created_at: "2025-06-01T00:00:00+00:00",
      ends_on: "2026-01-01", active_from: "2025-06-02T09:00:00+00:00",
      subject_signature: { by: "u-ada", account_name: "Ada Rider", typed_name: "Ada", at: "2025-06-02T09:00:00+00:00", terms_hash: "h".repeat(64) } }));
    expect(within(box).getByTestId("admin-testimonial-consent-in-force-tcs_1")).toHaveTextContent("Signed, but its end date has passed.");
  });

  test("minors: a missing guardian authorization is named in the server's words", async () => {
    const box = await open(detail({ minor_at_request: true,
      subject_signature: signed(), missing: ["an eligible guardian's authorization on these terms"] }));
    expect(within(box).getByTestId("admin-testimonial-consent-in-force-tcs_1")).toHaveTextContent(
      "Not in force: missing an eligible guardian's authorization on these terms.");
    expect(within(box).getByTestId("admin-testimonial-consent-guardian-tcs_1")).toHaveTextContent("No guardian has authorized it.");
    expect(box).toHaveTextContent("The person was a minor when this was requested.");
    // Signed by someone: it can't be withdrawn, only revoked.
    expect(within(box).queryByTestId("admin-testimonial-consent-withdraw-tcs_1")).toBeNull();
  });

  test("declined and revoked records say by whom, when and why, with no actions left but the use check", async () => {
    const box = await open(detail({ status: "revoked",
      decision: null, revocation: { by: "u-staff", role: "staff", reason: "Emailed us 3 Dec", at: "2026-12-03T09:00:00+00:00" } }));
    expect(box).toHaveTextContent("Revoked by staff, recording a revocation given elsewhere, 2026-12-03T09:00: Emailed us 3 Dec");
    expect(within(box).queryByTestId("admin-testimonial-consent-revoke-tcs_1")).toBeNull();
    expect(within(box).queryByTestId("admin-testimonial-consent-in-force-tcs_1")).toBeNull();
    expect(within(box).getByTestId("admin-testimonial-consent-usable-tcs_1")).toBeInTheDocument();
  });

  test("withdraw asks first, sends once, then reloads the record and the list", async () => {
    await open(detail());
    let finish;
    api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-tcs_1"));
    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByText(/Nobody has signed it; it can't be signed afterwards./)).toBeInTheDocument();
    const confirm = screen.getByTestId("admin-testimonial-consent-withdraw-confirm-tcs_1");
    // Both clicks land before React re-renders, so the button is still enabled: only the handler's gate stops the second.
    act(() => { fireEvent.click(confirm); expect(confirm).toBeEnabled(); fireEvent.click(confirm); });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith(`${ROUTE}/tcs_1/withdraw`, undefined, config);
    const before = api.get.mock.calls.length;
    await act(async () => { finish({ data: row({ status: "withdrawn" }) }); });
    expect(toast.success).toHaveBeenCalledWith("Request withdrawn.");
    expect(api.get.mock.calls.slice(before).map(([url]) => url)).toEqual([`${ROUTE}/tcs_1`, ROUTE]);
  });

  test("a withdraw the server refuses (409) shows its words and reloads", async () => {
    await open(detail());
    api.post.mockRejectedValueOnce(refused(409, "Only an unsigned request can be withdrawn; revoke a signed one."));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-tcs_1"));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-confirm-tcs_1"));
    expect(await screen.findByTestId("admin-testimonial-consent-notice-tcs_1")).toHaveTextContent("Only an unsigned request can be withdrawn; revoke a signed one.");
    expect(toast.success).not.toHaveBeenCalled();
  });

  test("recording a revocation needs a reason and sends it trimmed; a refusal shows the server's words", async () => {
    let shown = inForce();
    await open(() => shown);
    const save = screen.getByTestId("admin-testimonial-consent-revoke-save-tcs_1");
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Record a revocation given outside the app/), { target: { value: "  Phoned 4 Dec  " } });
    api.post.mockRejectedValueOnce(refused(409, "The consent changed. Reload it and try again."));
    fireEvent.click(save);
    expect(api.post).toHaveBeenCalledWith(`${ROUTE}/tcs_1/revoke`, { reason: "Phoned 4 Dec" }, config);
    expect(await screen.findByTestId("admin-testimonial-consent-notice-tcs_1")).toHaveTextContent("The consent changed. Reload it and try again.");
    api.post.mockImplementationOnce(() => { shown = inForce({ status: "revoked", in_force: false, revocation: PHONED }); return Promise.resolve({ data: shown }); });
    fireEvent.change(screen.getByLabelText(/Record a revocation given outside the app/), { target: { value: "Phoned 4 Dec" } });
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-revoke-save-tcs_1"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Revocation recorded."));
  });

  test("no answer to a write: says it may or may not have saved, reloads, sends nothing more", async () => {
    await open(detail());
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-tcs_1"));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-confirm-tcs_1"));
    expect(await screen.findByTestId("admin-testimonial-consent-notice-tcs_1")).toHaveTextContent("We couldn't confirm whether that was saved.");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("the use check asks the server and shows its reasons as given", async () => {
    await open(inForce());
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: false,
      reasons: ["the consent ended on 2027-12-31", "the consent does not cover the ads channel"] } }));
    fireEvent.change(screen.getByLabelText("Channel"), { target: { value: "ads" } });
    fireEvent.change(screen.getByLabelText(/On \(today if empty\)/), { target: { value: "2028-01-05" } });
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-usable-submit-tcs_1"));
    const result = await screen.findByTestId("admin-testimonial-consent-usable-result-tcs_1");
    expect(api.get).toHaveBeenLastCalledWith(`${ROUTE}/tcs_1/usable`, { ...config, params: { medium: "quote", channel: "ads", on: "2028-01-05" } });
    expect(result).toHaveTextContent("Not covered by this consent: Written quote on Ads, 2028-01-05.");
    expect(result).toHaveTextContent("the consent does not cover the ads channel");
    api.get.mockImplementationOnce(() => Promise.reject(refused(422, "on is a date (YYYY-MM-DD).")));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-usable-submit-tcs_1"));
    await waitFor(() => expect(screen.getByTestId("admin-testimonial-consent-usable-result-tcs_1")).toHaveTextContent("on is a date (YYYY-MM-DD)."));
  });
});

describe("the use check's answer", () => {
  const open = async (answer) => {
    serve({ [ROUTE]: { items: [active()] }, [`${ROUTE}/tcs_1`]: answer });
    page();
    fireEvent.click(await screen.findByTestId("admin-testimonial-consent-row-tcs_1"));
    return screen.findByTestId("admin-testimonial-consent-detail-tcs_1");
  };
  const submit = () => fireEvent.click(screen.getByTestId("admin-testimonial-consent-usable-submit-tcs_1"));
  const result = () => screen.queryByTestId("admin-testimonial-consent-usable-result-tcs_1");

  test("names what was checked, and a changed field clears it until checked again", async () => {
    await open(inForce());
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: true, reasons: [] } }));
    submit();
    await waitFor(() => expect(result()).toHaveTextContent(`Covered by this consent: Written quote on Website, today (${TODAY}).`));
    expect(api.get).toHaveBeenLastCalledWith(`${ROUTE}/tcs_1/usable`, { ...config, params: { medium: "quote", channel: "site", on: TODAY } });
    fireEvent.change(screen.getByLabelText(/Check a use: medium/), { target: { value: "video" } });
    expect(result()).toBeNull();
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: false, reasons: ["the consent does not cover video"] } }));
    submit();
    await waitFor(() => expect(result()).toHaveTextContent(`Not covered by this consent: Video on Website, today (${TODAY}).`));
  });

  test("a slower earlier answer never replaces the newest check's", async () => {
    await open(inForce());
    let first;
    api.get.mockImplementationOnce(() => new Promise((resolve) => { first = resolve; }));
    submit();
    fireEvent.change(screen.getByLabelText("Channel"), { target: { value: "ads" } });
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: false, reasons: ["the consent does not cover the ads channel"] } }));
    submit();
    await waitFor(() => expect(result()).toHaveTextContent(`Not covered by this consent: Written quote on Ads, today (${TODAY}).`));
    await act(async () => { first({ data: { usable: true, reasons: [] } }); });
    expect(result()).toHaveTextContent(`Not covered by this consent: Written quote on Ads, today (${TODAY}).`);
    expect(result()).not.toHaveTextContent("Covered by this consent:");
  });

  test("a write the server refuses because the record changed clears the check, which was about the record before", async () => {
    let shown = inForce();
    await open(() => shown);
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: true, reasons: [] } }));
    submit();
    await waitFor(() => expect(result()).toHaveTextContent("Covered by this consent"));
    // The person revoked on their own Settings page meanwhile; the reload shows that.
    shown = inForce({ status: "revoked", in_force: false, revocation: revocation({ at: `${TODAY}T11:00:00+00:00` }) });
    fireEvent.change(screen.getByLabelText(/Record a revocation given outside the app/), { target: { value: "Phoned 4 Dec" } });
    api.post.mockRejectedValueOnce(refused(409, "This consent is not in force or waiting."));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-revoke-save-tcs_1"));
    expect(await screen.findByTestId("admin-testimonial-consent-notice-tcs_1")).toHaveTextContent("This consent is not in force or waiting.");
    await waitFor(() => expect(screen.getByTestId("admin-testimonial-consent-detail-tcs_1")).toHaveTextContent("Revoked by"));
    expect(result()).toBeNull();
  });

  test("an unclear write clears the check too", async () => {
    await open(inForce());
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: true, reasons: [] } }));
    submit();
    await waitFor(() => expect(result()).toHaveTextContent("Covered by this consent"));
    fireEvent.change(screen.getByLabelText(/Record a revocation given outside the app/), { target: { value: "Phoned 4 Dec" } });
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-revoke-save-tcs_1"));
    expect(await screen.findByTestId("admin-testimonial-consent-notice-tcs_1")).toBeInTheDocument();
    expect(result()).toBeNull();
  });

  test("a check still waiting when a write succeeds is not shown when it answers", async () => {
    let shown = inForce();
    await open(() => shown);
    let late;
    api.get.mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }));
    submit();
    fireEvent.change(screen.getByLabelText(/Record a revocation given outside the app/), { target: { value: "Phoned 4 Dec" } });
    api.post.mockImplementationOnce(() => { shown = inForce({ status: "revoked", in_force: false, revocation: PHONED }); return Promise.resolve({ data: shown }); });
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-revoke-save-tcs_1"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Revocation recorded."));
    await act(async () => { late({ data: { usable: true, reasons: [] } }); });
    expect(result()).toBeNull();
  });

  test("a date picked is sent and shown as that date, not as today", async () => {
    await open(inForce());
    fireEvent.change(screen.getByLabelText(/On \(today if empty\)/), { target: { value: "2027-06-01" } });
    api.get.mockImplementationOnce(() => Promise.resolve({ data: { usable: true, reasons: [] } }));
    submit();
    await waitFor(() => expect(result()).toHaveTextContent("Covered by this consent: Written quote on Website, 2027-06-01."));
    expect(result()).not.toHaveTextContent("today");
    expect(api.get).toHaveBeenLastCalledWith(`${ROUTE}/tcs_1/usable`, { ...config, params: { medium: "quote", channel: "site", on: "2027-06-01" } });
  });
});

describe("recording a request", () => {
  const fill = async ({ incentive = "none", endsOn = "2027-06-30" } = {}) => {
    fireEvent.click(await screen.findByTestId("admin-testimonial-consents-new"));
    fireEvent.change(screen.getByTestId("admin-testimonial-consents-search"), { target: { value: " ada " } });
    fireEvent.click(screen.getByTestId("admin-testimonial-consents-search-submit"));
    fireEvent.click(await screen.findByTestId("admin-testimonial-consents-pick-u-ada"));
    fireEvent.change(screen.getByLabelText(/The testimonial, word for word/), { target: { value: " Best barn. " } });
    fireEvent.click(screen.getByLabelText("Photo"));
    fireEvent.click(screen.getByLabelText("Written quote"));
    fireEvent.click(screen.getByLabelText("Website"));
    fireEvent.change(screen.getByLabelText("Audience"), { target: { value: "Boarders" } });
    fireEvent.change(screen.getByLabelText(/Ends on/), { target: { value: endsOn } });
    if (incentive === "non_monetary") fireEvent.click(screen.getByLabelText("Non-monetary"));
  };
  const listAnd = (extra = {}) => serve({ [ROUTE]: { items: [] }, "/admin/portal/users": { items: [{ id: "u-ada", full_name: "Ada Rider", email: "ada@example.test" }] }, ...extra });

  test("finds the person through the users search, then sends the exact terms once", async () => {
    listAnd();
    let finish;
    api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    page();
    await fill();
    expect(api.get).toHaveBeenCalledWith("/admin/portal/users", { ...config, params: { q: "ada", limit: 10 } });
    expect(screen.getByTestId("admin-testimonial-consents-person")).toHaveTextContent("For Ada Rider (ada@example.test)");
    const save = screen.getByTestId("admin-testimonial-consents-save");
    act(() => { fireEvent.click(save); expect(save).toBeEnabled(); fireEvent.click(save); });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith(ROUTE, { subject_user_id: "u-ada", testimonial: "Best barn.", media: ["photo", "quote"],
      channels: ["site"], audience: "Boarders", ends_on: "2027-06-30", incentive: { type: "none" } }, config);
    await act(async () => { finish({ data: { ...row(), warnings: [] } }); });
    expect(toast.success).toHaveBeenCalledWith("Request recorded.");
    expect(screen.queryByTestId("admin-testimonial-consents-person")).toBeNull();
  });

  test("a non-monetary incentive can't be sent without its disclosure, and there is no paid option", async () => {
    listAnd();
    page();
    await fill({ incentive: "non_monetary" });
    expect(screen.getByTestId("admin-testimonial-consents-save")).toBeDisabled();
    expect(screen.queryByLabelText(/payment/i)).toBeNull();
    fireEvent.change(screen.getByLabelText(/Describe it/), { target: { value: " A barn sweatshirt " } });
    expect(screen.getByTestId("admin-testimonial-consents-save")).not.toBeDisabled();
    expect(requestBody({ id: "u-ada" }, { testimonial: "x", media: ["quote"], channels: ["ads"], audience: "a", ends_on: "2027-01-01",
      incentive: "non_monetary", disclosure: " A barn sweatshirt " }).incentive).toEqual({ type: "non_monetary", disclosure: "A barn sweatshirt" });
  });

  test("the minor warning the server returns is shown as given", async () => {
    const warning = "The person is a minor and has no guardian who can give media-release permission now; this consent cannot come into force until one can.";
    listAnd();
    api.post.mockResolvedValueOnce({ data: { ...row({ minor_at_request: true }), warnings: [warning] } });
    page();
    await fill();
    fireEvent.click(screen.getByTestId("admin-testimonial-consents-save"));
    expect(await screen.findByTestId("admin-testimonial-consents-warning")).toHaveTextContent(warning);
  });

  test.each([
    // An end date already past is what the server refuses with these words (core._end_date).
    [422, "ends_on is a date (YYYY-MM-DD) after today.", "2026-12-01"],
    [404, "Person not found", undefined],
  ])("a %i refusal keeps the form and shows the server's words", async (status, text, endsOn) => {
    listAnd();
    api.post.mockRejectedValueOnce(refused(status, text));
    page();
    await fill({ endsOn });
    fireEvent.click(screen.getByTestId("admin-testimonial-consents-save"));
    expect(await screen.findByTestId("admin-testimonial-consents-form-notice")).toHaveTextContent(text);
    expect(screen.getByTestId("admin-testimonial-consents-person")).toBeInTheDocument();
    expect(screen.getByTestId("admin-testimonial-consents-save")).not.toBeDisabled();
  });

  const NOTICE = "We couldn't confirm whether the request was recorded. Check the requests waiting for a signature "
    + "for this one before recording it again.";
  const reads = () => api.get.mock.calls.filter(([url]) => url === ROUTE);

  test("no answer while another filter is chosen: the list switches to waiting requests, where the new one shows", async () => {
    let recorded = false;   // whether the server stored it is unknown to the page; here it did
    listAnd({ [ROUTE]: (cfg) => ({ items: cfg.params.status === "active" ? [active({ id: "tcs_old" })]
      : cfg.params.status === "requested" && recorded ? [row({ id: "tcs_new" })] : [] }) });
    api.post.mockImplementationOnce(() => { recorded = true; return Promise.reject(refused(502)); });
    page();
    fireEvent.change(await screen.findByTestId("admin-testimonial-consents-filter"), { target: { value: "active" } });
    await screen.findByTestId("admin-testimonial-consent-row-tcs_old");
    await fill();
    fireEvent.click(screen.getByTestId("admin-testimonial-consents-save"));
    expect(await screen.findByTestId("admin-testimonial-consents-form-notice")).toHaveTextContent(NOTICE);
    expect(await screen.findByTestId("admin-testimonial-consent-row-tcs_new")).toBeInTheDocument();
    expect(reads().at(-1)).toEqual([ROUTE, { ...config, params: { status: "requested" } }]);
    expect(screen.getByTestId("admin-testimonial-consents-filter")).toHaveValue("requested");
    expect(screen.queryByTestId("admin-testimonial-consent-row-tcs_old")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("no answer, and the waiting list can't be read either: another filter's rows are not left under it", async () => {
    listAnd({ [ROUTE]: (cfg) => (cfg.params.status === "active" ? { items: [active({ id: "tcs_old" })] }
      : cfg.params.status === "requested" ? refused(502) : { items: [] }) });
    api.post.mockRejectedValueOnce(refused(502));
    page();
    fireEvent.change(await screen.findByTestId("admin-testimonial-consents-filter"), { target: { value: "active" } });
    await screen.findByTestId("admin-testimonial-consent-row-tcs_old");
    await fill();
    fireEvent.click(screen.getByTestId("admin-testimonial-consents-save"));
    expect(await screen.findByTestId("admin-testimonial-consents-form-notice")).toHaveTextContent(NOTICE);
    expect(await screen.findByTestId("admin-testimonial-consents-error")).toHaveTextContent("The consents could not be loaded.");
    expect(screen.getByTestId("admin-testimonial-consents-filter")).toHaveValue("requested");
    expect(screen.queryByTestId("admin-testimonial-consent-row-tcs_old")).toBeNull();
    expect(screen.queryByTestId("admin-testimonial-consents-empty")).toBeNull();   // not "Nothing here": it wasn't read
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("no answer while waiting requests already show: the same list is read again", async () => {
    listAnd();
    api.post.mockRejectedValueOnce(refused(502));
    page();
    fireEvent.change(await screen.findByTestId("admin-testimonial-consents-filter"), { target: { value: "requested" } });
    await waitFor(() => expect(reads().at(-1)[1].params).toEqual({ status: "requested" }));
    await fill();
    const before = reads().length;
    fireEvent.click(screen.getByTestId("admin-testimonial-consents-save"));
    expect(await screen.findByTestId("admin-testimonial-consents-form-notice")).toHaveTextContent(NOTICE);
    await waitFor(() => expect(reads()).toHaveLength(before + 1));
    expect(reads().at(-1)[1].params).toEqual({ status: "requested" });
  });
  // The person search reads /admin/portal/users, which is refused when its access row cannot be saved
  // (core/audit_policy.py). That refusal's detail is an object; the search draws the read's own words for it.
  test("the person search draws a refused audit record, a list and a string each as a line", async () => {
    const refuse = (detail, status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
    const search = async (detail, status) => {
      serve({ [ROUTE]: { items: [] }, "/admin/portal/users": refuse(detail, status) });
      fireEvent.change(screen.getByTestId("admin-testimonial-consents-search"), { target: { value: "ada" } });
      fireEvent.click(screen.getByTestId("admin-testimonial-consents-search-submit"));
      await waitFor(() => expect(screen.getByTestId("admin-testimonial-consents-form-notice")).toBeInTheDocument());
      return screen.getByTestId("admin-testimonial-consents-form-notice");
    };
    serve({ [ROUTE]: { items: [] } });
    page();
    fireEvent.click(await screen.findByTestId("admin-testimonial-consents-new"));
    const audit = { code: "audit_unavailable", message: "The audit store did not confirm this action's record, so it was not performed." };
    expect(await search(audit, 503)).toHaveTextContent(READ_NOT_SHOWN);
    expect(document.body.textContent).not.toMatch(/not performed|\[object Object\]/);
    expect(await search([{ loc: ["query", "q"], msg: "too long", type: "value_error" }], 422)).toHaveTextContent("People could not be searched.");
    expect(await search("Platform admin role required.", 403)).toHaveTextContent("Platform admin role required.");
  });
});

describe("late answers", () => {
  test("a list that answers after the session is sealed shows nothing", async () => {
    let finish;
    api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const { container } = page();
    await act(async () => { await sealRecovery(); });
    await act(async () => { finish({ data: { items: [row()] } }); });
    expect(container).toBeEmptyDOMElement();
  });

  test("a seal clears the page, and a write that answers afterwards changes nothing", async () => {
    serve({ [ROUTE]: { items: [row()] }, [`${ROUTE}/tcs_1`]: detail() });
    page();
    fireEvent.click(await screen.findByTestId("admin-testimonial-consent-row-tcs_1"));
    await screen.findByTestId("admin-testimonial-consent-detail-tcs_1");
    let finish;
    api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-tcs_1"));
    fireEvent.click(screen.getByTestId("admin-testimonial-consent-withdraw-confirm-tcs_1"));
    await act(async () => { await sealRecovery(); });
    expect(screen.queryByTestId("admin-testimonial-consents")).toBeNull();
    const before = api.get.mock.calls.length;
    await act(async () => { finish({ data: row({ status: "withdrawn" }) }); });
    expect(toast.success).not.toHaveBeenCalled();
    expect(api.get.mock.calls.length).toBe(before);
  });

  test("an entry answer after the seal shows nothing on Reports", async () => {
    let finish;
    api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const { container } = render(<MemoryRouter><TestimonialConsentsEntry /></MemoryRouter>);
    await act(async () => { await sealRecovery(); });
    await act(async () => { finish({ data: { items: [row()] } }); });
    expect(container).toBeEmptyDOMElement();
  });
});
