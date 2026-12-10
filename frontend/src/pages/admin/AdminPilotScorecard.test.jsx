// FF-45-R006: the read-only pilot-close scorecard on Reports, against the shape GET /admin/pilot-close-scorecard
// returns (core/pilot_close_scorecard.py build; routes/pilot_close_scorecard.py turns ticket ids into admin_ref).
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminPilotScorecard from "./AdminPilotScorecard";
import AdminReports from "./AdminReports";
import { api } from "../../lib/api";
import { sealRecovery } from "../../lib/recoveryLifecycle";

jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  API: "",
  tokens: { getAccess: () => null },
  activeBarn: { get: () => null },
  parseDate: (s) => new Date(s),
  fmtDate: (s) => (s ? String(s).slice(0, 10) : "—"),
  fmtDateTime: (s) => (s ? String(s).slice(0, 16) : "—"),
}));
let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, loading: false }) }));

const ROUTE = "/admin/pilot-close-scorecard";
const TESTIMONIALS = "/admin/testimonial-consents";
const config = { _expectedUser: "es-staff", _expectedBarn: null };
const ref = (n) => `st_65a0000000000000000000${n}`;
const ticket = (n, over = {}) => ({ admin_ref: ref(n), subject: `Ticket ${n}`, severity: "high",
  category: "bug", status: "in_progress", created_at: "2026-12-01T00:00:00+00:00", ...over });
const answer = (over = {}) => ({
  generated_at: "2026-12-09T08:00:00+00:00",
  verdict: "not_ready",
  not_met: ["hard_launch_blockers", "rf19_journeys"],
  founder_checks: ["observability", "real_workflows", "founder_decision"],
  rows: [
    { key: "hard_launch_blockers", criterion: "No open hard-launch blocker", status: "not_met",
      evidence: "1 open ticket(s) classified as hard-launch blockers", classes: ["data loss", "sign-in failure"] },
    { key: "rf19_journeys", criterion: "Every RF19 journey passed with evidence", status: "not_met",
      evidence: "the RF19 evidence report could not be read" },
    { key: "observability", criterion: "Production observability operating", status: "manual",
      evidence: "Not measured in the app: the founder checks error reporting, uptime and alerting." },
    { key: "real_workflows", criterion: "Pilot users completing real workflows", status: "manual",
      evidence: "Not measured in the app: ongoing customer-success metrics come after the pilot (A12)." },
    { key: "founder_decision", criterion: "An explicit founder pilot-close decision", status: "founder",
      evidence: "The founder decides; the app does not record or infer it." },
  ],
  findings: { counts: { blocker: 1, review: 0, non_blocking: 2 }, blocker: [ticket(1)], review: [],
    non_blocking: [ticket(2, { severity: "low" }), ticket(3, { severity: "medium", category: "access" })], truncated: false },
  journeys: { available: false, reason: "PermissionError", overall_status: null, rows: [], ready: 0, total: 0 },
  non_blocking_classes: ["cosmetic copy"],
  not_pilot_close_blockers: ["post-pilot metrics"],
  ...over,
});
// No open tickets: the blocker row is "review" with the server's own evidence (_blocker_row), so it is a founder check.
const NO_TICKETS = { counts: { blocker: 0, review: 0, non_blocking: 0 }, blocker: [], review: [], non_blocking: [], truncated: false };
const NO_TICKETS_ROW = { key: "hard_launch_blockers", criterion: "No open hard-launch blocker", status: "review",
  evidence: "No open in-app support tickets are recorded; reports made by email, phone or in person are not here. The founder confirms none is open.",
  classes: ["data loss", "sign-in failure"] };
const noTickets = () => {
  const base = answer();
  return answer({ findings: NO_TICKETS, not_met: ["rf19_journeys"],
    founder_checks: ["hard_launch_blockers", "observability", "real_workflows", "founder_decision"],
    rows: base.rows.map((r) => (r.key === "hard_launch_blockers" ? NO_TICKETS_ROW : r)) });
};
// The RF19 report's eight journeys (core/rf19_staging_uat_evidence_capture.py UAT_ROWS) as the scorecard reads them
// (_journeys: key, area, status, blocker). Today every one is blocked_pending_official_staging_evidence.
const UAT = [["uat_enrollment", "Enrollment and signup"], ["uat_owner_guardian", "Owner/guardian/rider visibility"],
  ["uat_staff_trainer", "Staff/trainer workflows"], ["uat_provider", "Service-provider grants"],
  ["uat_field_reliability", "Field reliability: a medication note entered offline twice"],
  ["uat_billing", "Billing/payment/export truth"], ["uat_documents_messaging", "Documents, signatures, messaging"],
  ["uat_field_native", "Field reliability and native shell"]];
const uatRows = (status, blocker) => UAT.map(([key, area]) => ({ key, area, status, blocker }));
// Today's report: readable, every journey blocked, so the report is blocked too (_journey_row "not_met").
const todaysJourneys = () => answer({
  journeys: { available: true, overall_status: "blocked_pending_official_staging_evidence", ready: 0, total: 8,
    rows: uatRows("blocked_pending_official_staging_evidence", "Official staging evidence remains pending.") },
  rows: answer().rows.map((r) => (r.key === "rf19_journeys"
    ? { ...r, evidence: "0 of 8 journeys ready; report status blocked_pending_official_staging_evidence" } : r)),
});
// Ready for founder review: nothing not met, so no open blocker and every RF19 journey ready (_journey_row "founder").
const readyAnswer = () => {
  const base = noTickets();
  return { ...base, verdict: "ready_for_founder_review", not_met: [],
    founder_checks: ["hard_launch_blockers", "rf19_journeys", "observability", "real_workflows", "founder_decision"],
    journeys: { available: true, overall_status: "ready_for_founder_uat_review", ready: 8, total: 8, rows: uatRows("ready", "") },
    rows: base.rows.map((r) => (r.key === "rf19_journeys" ? { ...r, status: "founder",
      evidence: "8 of 8 journeys ready; report status ready_for_founder_uat_review; the founder accepts each at the close-of-pilot review" } : r)) };
};
const refused = (status, text, headers) => Object.assign(new Error(text || "refused"), { response: { status, data: text ? { detail: text } : {}, headers: headers || {} } });
const settle = async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };
const section = () => render(<MemoryRouter><AdminPilotScorecard /></MemoryRouter>);
const REPORT = { window: "30d", window_days: 30, _partial: false, _unavailable: [], _coverage: { observed: 1, expected: 1 } };
const serve = (value) => api.get.mockImplementation((url) => {
  if (url === TESTIMONIALS) return Promise.reject(refused(404, "Not found"));
  if (url !== ROUTE) return Promise.resolve({ data: REPORT });
  return value instanceof Error ? Promise.reject(value) : Promise.resolve({ data: value });
});
const scorecardCalls = () => api.get.mock.calls.filter(([url]) => url === ROUTE);

beforeEach(() => {
  jest.clearAllMocks(); api.get.mockReset();
  mockUser = { id: "es-staff", role: "horse_owner", platform_role: "super_admin" };
});

describe("switch and roles", () => {
  test("switched off (404): Reports shows no scorecard section at all", async () => {
    serve(refused(404, "Not found"));
    render(<MemoryRouter><AdminReports /></MemoryRouter>);
    await waitFor(() => expect(scorecardCalls()).toHaveLength(1));
    await settle();
    expect(screen.queryByTestId("admin-pilot-scorecard")).toBeNull();
    expect(screen.queryByText(/scorecard/i)).toBeNull();
  });

  test("on: Reports carries the scorecard, read once with the session's request config", async () => {
    serve(answer());
    render(<MemoryRouter><AdminReports /></MemoryRouter>);
    expect(await screen.findByTestId("admin-pilot-scorecard")).toBeInTheDocument();
    expect(scorecardCalls()).toEqual([[ROUTE, config]]);
  });

  test.each(["support_admin", "read_only_auditor", "billing_admin", ""])("a %s platform role never asks (each read writes an audit row)", async (role) => {
    mockUser = { id: "es-staff", role: "horse_owner", platform_role: role };
    serve(answer());
    const { container } = section();
    await settle();
    expect(scorecardCalls()).toEqual([]);
    expect(container).toBeEmptyDOMElement();
  });

  test("a privileged-session refusal is left to the admin shell", async () => {
    serve(refused(403, "Privileged session required", { "x-privileged-session": "no_session" }));
    const { container } = section();
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  // The facility gate runs before the switch (server.py: include-level PRODUCT_FACILITY_DEPS), so its 403 can arrive
  // while the scorecard is off; core/tenancy.py words it "Facility unavailable" or names the payment restriction.
  test.each([[refused(500, "Database unavailable")], [refused(502)], [new Error("Network Error")],
    [refused(403, "Facility unavailable")], [refused(403, "Account access restricted — subscription payment required")]])(
    "a first read that fails (%s) adds nothing to Reports, as if the switch were off", async (failure) => {
      serve(failure);
      render(<MemoryRouter><AdminReports /></MemoryRouter>);
      await waitFor(() => expect(scorecardCalls()).toHaveLength(1));
      await settle();
      expect(screen.queryByTestId("admin-pilot-scorecard")).toBeNull();
      expect(screen.queryByText(/scorecard|Database unavailable|Facility unavailable|Account access restricted/i)).toBeNull();
    });
});

describe("what it shows", () => {
  test("the verdict, each criterion with its status in words, and what is not met", async () => {
    serve(answer());
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-verdict")).toHaveTextContent("Verdict: Not ready");
    expect(screen.getByTestId("admin-pilot-scorecard-not-met")).toHaveTextContent(
      "Not met: No open hard-launch blocker; Every RF19 journey passed with evidence.");
    expect(screen.getByTestId("admin-pilot-scorecard-status-hard_launch_blockers")).toHaveTextContent("Not met");
    expect(screen.getByTestId("admin-pilot-scorecard-status-founder_decision")).toHaveTextContent("The founder's decision");
    expect(screen.getByTestId("admin-pilot-scorecard-row-founder_decision")).toHaveTextContent("the app does not record or infer it");
    expect(screen.getByTestId("admin-pilot-scorecard-founder-checks")).toHaveTextContent("Production observability operating");
  });

  test("unmeasured is never zero: manual rows say not measured, an unread report says not read, counts of 0 read 0", async () => {
    serve(noTickets());
    section();
    const observability = await screen.findByTestId("admin-pilot-scorecard-row-observability");
    expect(within(observability).getByTestId("admin-pilot-scorecard-status-observability")).toHaveTextContent("Not measured in the app");
    expect(observability).not.toHaveTextContent(/\b0\b/);
    for (const key of ["blocker", "review", "non_blocking"]) expect(screen.getByTestId(`admin-pilot-scorecard-count-${key}`)).toHaveTextContent(/^0$/);
    expect(screen.getByTestId("admin-pilot-scorecard-status-hard_launch_blockers")).toHaveTextContent("Needs the founder's review");
    expect(screen.getByTestId("admin-pilot-scorecard-row-hard_launch_blockers")).toHaveTextContent("The founder confirms none is open.");
    expect(screen.getByTestId("admin-pilot-scorecard-journeys-unread")).toHaveTextContent(
      "Not read: the RF19 evidence report could not be read (PermissionError).");
  });

  test("tickets are named by admin_ref only, with a link into Support, and the subject and severity as sent", async () => {
    serve(answer());
    section();
    const blockers = await screen.findByTestId("admin-pilot-scorecard-list-blocker");
    const first = within(blockers).getByTestId(`admin-pilot-scorecard-ticket-${ref(1)}`);
    expect(first).toHaveTextContent(`${ref(1)} · Ticket 1 · severity high · bug · In progress · opened 2026-12-01`);
    expect(within(first).getByText("Open in Support")).toHaveAttribute("href", `/admin/portal/support?ticket=${ref(1)}`);
    expect(screen.getByTestId("admin-pilot-scorecard-count-blocker")).toHaveTextContent("1");
    expect(screen.getByTestId("admin-pilot-scorecard-count-non_blocking")).toHaveTextContent("2");
    expect(screen.getByTestId(`admin-pilot-scorecard-ticket-${ref(3)}`)).toHaveTextContent("Ticket 3 · severity medium · access · In progress");
    expect(screen.queryByTestId("admin-pilot-scorecard-list-review")).toBeNull();
    expect(screen.queryByTestId("admin-pilot-scorecard-truncated")).toBeNull();
  });

  test("a truncated read says older tickets are not in the lists", async () => {
    const base = answer();
    serve(answer({ findings: { ...base.findings, truncated: true },
      rows: base.rows.map((r) => (r.key === "hard_launch_blockers"
        ? { ...r, evidence: `${r.evidence}; only the newest 2000 open tickets were read, older ones were not` } : r)) }));
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-truncated")).toHaveTextContent("Only the newest open tickets were read");
  });

  test("ready for founder review is never shown as a pilot close", async () => {
    serve(readyAnswer());
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-verdict")).toHaveTextContent("Verdict: Ready for founder review");
    expect(screen.getByTestId("admin-pilot-scorecard")).toHaveTextContent("This is not a pilot close: the founder decides that, and the app doesn't record it.");
    expect(screen.getByTestId("admin-pilot-scorecard")).not.toHaveTextContent(/pilot (is )?closed/i);
    expect(screen.getByTestId("admin-pilot-scorecard-journeys")).toHaveTextContent("8 of 8 ready; report status: Ready for the founder's UAT review");
    expect(screen.getByTestId("admin-pilot-scorecard-journeys")).toHaveTextContent("Enrollment and signup: Ready");
    expect(screen.getByTestId("admin-pilot-scorecard-journeys")).not.toHaveTextContent(/_/);
    expect(screen.getByTestId("admin-pilot-scorecard-evidence-rf19_journeys")).toHaveTextContent(
      "8 of 8 journeys ready; report status: Ready for the founder's UAT review; the founder accepts each at the close-of-pilot review");
    expect(screen.queryByTestId("admin-pilot-scorecard-not-met")).toBeNull();
  });

  test("today's report (readable, every journey blocked) reads in words in the row and the journeys list", async () => {
    serve(todaysJourneys());
    section();
    const evidence = await screen.findByTestId("admin-pilot-scorecard-evidence-rf19_journeys");
    expect(evidence).toHaveTextContent("0 of 8 journeys ready; report status: Blocked until official staging evidence is supplied");
    expect(screen.getByTestId("admin-pilot-scorecard-row-rf19_journeys")).not.toHaveTextContent(/_/);
    expect(screen.getByTestId("admin-pilot-scorecard-status-rf19_journeys")).toHaveTextContent("Not met");
    const journeys = screen.getByTestId("admin-pilot-scorecard-journeys");
    expect(journeys).toHaveTextContent("0 of 8 ready; report status: Blocked until official staging evidence is supplied");
    expect(journeys).toHaveTextContent("Service-provider grants: Blocked until official staging evidence is supplied (Official staging evidence remains pending.)");
    expect(journeys).not.toHaveTextContent(/_/);
  });

  test("read-only: no buttons, no writes, nothing about renewal or payment", async () => {
    serve(answer());
    section();
    const card = await screen.findByTestId("admin-pilot-scorecard");
    expect(within(card).queryAllByRole("button")).toEqual([]);
    expect(api.post).not.toHaveBeenCalled();
    expect(card).not.toHaveTextContent(/renew|payment|charge|invoice/i);
  });
});

describe("late answers", () => {
  test("an answer after the session is sealed shows nothing", async () => {
    let finish;
    api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const { container } = section();
    await act(async () => { await sealRecovery(); });
    await act(async () => { finish({ data: answer() }); });
    expect(container).toBeEmptyDOMElement();
  });

  test("a seal clears a scorecard already shown, and it is not read again", async () => {
    serve(answer());
    const { container } = section();
    await screen.findByTestId("admin-pilot-scorecard");
    await act(async () => { await sealRecovery(); });
    expect(container).toBeEmptyDOMElement();
    expect(scorecardCalls()).toHaveLength(1);
  });
});
