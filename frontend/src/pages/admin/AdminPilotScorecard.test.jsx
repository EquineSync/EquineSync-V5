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
  category: "bug", status: "open", created_at: "2026-12-01T00:00:00+00:00", ...over });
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
    non_blocking: [ticket(2, { severity: "low" }), ticket(3, { severity: null, category: null })], truncated: false },
  journeys: { available: false, reason: "FileNotFoundError", overall_status: null, rows: [], ready: 0, total: 0 },
  non_blocking_classes: ["cosmetic copy"],
  not_pilot_close_blockers: ["post-pilot metrics"],
  ...over,
});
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

  test.each(["support_admin", "auditor", ""])("a %s platform role never asks (each read writes an audit row)", async (role) => {
    mockUser = { id: "es-staff", role: "horse_owner", platform_role: role };
    serve(answer());
    const { container } = section();
    await settle();
    expect(scorecardCalls()).toEqual([]);
    expect(container).toBeEmptyDOMElement();
  });

  test("a role refusal from the server reads plainly, without the server's role list", async () => {
    serve(refused(403, "Platform role required: platform_admin, super_admin"));
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-refused")).toHaveTextContent("You don't have access.");
    expect(screen.queryByText(/Platform role required/)).toBeNull();
  });

  test("a privileged-session refusal is left to the admin shell", async () => {
    serve(refused(403, "Privileged session required", { "x-privileged-session": "no_session" }));
    const { container } = section();
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  test("a failure says so in the server's words, never as an empty or zero scorecard", async () => {
    serve(refused(500, "Database unavailable"));
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-failed")).toHaveTextContent("Database unavailable");
    expect(screen.queryByTestId("admin-pilot-scorecard-count-blocker")).toBeNull();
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

  test("unmeasured is never zero: manual rows say not measured, counts of 0 read 0, a missing count reads unavailable", async () => {
    serve(answer({ findings: { counts: { blocker: 0, review: 0 }, blocker: [], review: [], non_blocking: [], truncated: false } }));
    section();
    const observability = await screen.findByTestId("admin-pilot-scorecard-row-observability");
    expect(within(observability).getByTestId("admin-pilot-scorecard-status-observability")).toHaveTextContent("Not measured in the app");
    expect(observability).not.toHaveTextContent(/\b0\b/);
    expect(screen.getByTestId("admin-pilot-scorecard-count-blocker")).toHaveTextContent("0");
    expect(screen.getByTestId("admin-pilot-scorecard-count-blocker")).not.toHaveAttribute("data-unavailable");
    expect(screen.getByTestId("admin-pilot-scorecard-count-non_blocking")).toHaveTextContent("unavailable");
    expect(screen.getByTestId("admin-pilot-scorecard-count-non_blocking")).toHaveAttribute("data-unavailable", "true");
    expect(screen.getByTestId("admin-pilot-scorecard-journeys-unread")).toHaveTextContent(
      "Not read: the RF19 evidence report could not be read (FileNotFoundError).");
  });

  test("tickets are named by admin_ref only, with a link into Support, and the subject and severity as sent", async () => {
    serve(answer());
    section();
    const blockers = await screen.findByTestId("admin-pilot-scorecard-list-blocker");
    const first = within(blockers).getByTestId(`admin-pilot-scorecard-ticket-${ref(1)}`);
    expect(first).toHaveTextContent(`${ref(1)} · Ticket 1 · severity high · bug · open · opened 2026-12-01`);
    expect(within(first).getByText("Open in Support")).toHaveAttribute("href", `/admin/portal/support?ticket=${ref(1)}`);
    expect(screen.getByTestId("admin-pilot-scorecard-count-blocker")).toHaveTextContent("1");
    expect(screen.getByTestId("admin-pilot-scorecard-count-non_blocking")).toHaveTextContent("2");
    expect(screen.getByTestId(`admin-pilot-scorecard-ticket-${ref(3)}`)).toHaveTextContent("Ticket 3 · open");
    expect(screen.queryByTestId("admin-pilot-scorecard-list-review")).toBeNull();
    expect(screen.queryByTestId("admin-pilot-scorecard-truncated")).toBeNull();
  });

  test("a truncated read says older tickets are not in the lists", async () => {
    serve(answer({ findings: { ...answer().findings, truncated: true } }));
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-truncated")).toHaveTextContent("Only the newest open tickets were read");
  });

  test("ready for founder review is never shown as a pilot close", async () => {
    serve(answer({ verdict: "ready_for_founder_review", not_met: [],
      journeys: { available: true, overall_status: "ready_for_founder_uat_review", ready: 2, total: 2,
        rows: [{ key: "j1", area: "Boarding", status: "ready", blocker: null }, { key: "j2", area: "Billing", status: "ready", blocker: null }] } }));
    section();
    expect(await screen.findByTestId("admin-pilot-scorecard-verdict")).toHaveTextContent("Verdict: Ready for founder review");
    expect(screen.getByTestId("admin-pilot-scorecard")).toHaveTextContent("This is not a pilot close: the founder decides that, and the app doesn't record it.");
    expect(screen.getByTestId("admin-pilot-scorecard")).not.toHaveTextContent(/pilot (is )?closed/i);
    expect(screen.getByTestId("admin-pilot-scorecard-journeys")).toHaveTextContent("2 of 2 ready; report status ready_for_founder_uat_review");
    expect(screen.queryByTestId("admin-pilot-scorecard-not-met")).toBeNull();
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
