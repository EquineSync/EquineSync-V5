// G0: the admin screens changed here draw a refusal as a line of text instead of failing.
//
// A FastAPI `detail` can be a string, an object or a list. These screens used to put the detail straight
// onto the page; React cannot draw an object or a list, so a refusal that carried one took the screen down
// (two places showed "[object Object]" instead). Each screen is driven here with three shapes: the audit
// refusal in the shape core/audit.py sends it (an object), a 422 validation list, and a plain string. A line
// found on the page is also the proof that the screen is still mounted.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import { api } from "../../lib/api";
import { EXPORT_NOT_MADE, READ_NOT_SHOWN } from "../../lib/adminErrorText";
import AdminAlerts from "./AdminAlerts";
import AdminApprovals from "./AdminApprovals";
import AdminAuditLogs from "./AdminAuditLogs";
import AdminAuditLogDrawer from "./AdminAuditLogDrawer";
import AdminBilling from "./AdminBilling";
import AdminDashboard from "./AdminDashboard";
import AdminFacilities from "./AdminFacilities";
import AdminFacilityDrawer from "./AdminFacilityDrawer";
import AdminFeatures from "./AdminFeatures";
import AdminHorses from "./AdminHorses";
import AdminIntegrationDrawer from "./AdminIntegrationDrawer";
import AdminIntegrations from "./AdminIntegrations";
import AdminReports from "./AdminReports";
import AdminSettings from "./AdminSettings";
import AdminSubscriptionDrawer from "./AdminSubscriptionDrawer";
import AdminSubscriptions from "./AdminSubscriptions";
import AdminSupport from "./AdminSupport";
import AdminSupportDrawer from "./AdminSupportDrawer";
import AdminUsers from "./AdminUsers";
import UserDetailDrawer from "./UserDetailDrawer";
import AdminBillingDashboard from "../AdminBillingDashboard";

const mockUser = { id: "operator", barn_id: "hq", role: "horse_owner", platform_role: "platform_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn() },
  API: "http://api.test/api", tokens: { getAccess: () => "t" }, activeBarn: { get: () => null },
  fmtDate: v => v || "—", fmtDateTime: v => v || "—", parseDate: v => new Date(v),
}));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
// The editors keep an encrypted draft; jsdom has no Web Crypto, and no draft is written here.
jest.mock("../../hooks/useProtectedDraft", () => ({
  __esModule: true,
  default: () => ({ preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true }),
}));

const AUDIT_REFUSAL = {
  code: "audit_unavailable",
  message: "The audit store did not confirm this action's record, so it was not performed. Nothing was disclosed, charged or sent. Try again once audit is healthy.",
  action: "admin.read.access", action_id: "0123456789abcdef0123456789abcdef",
};
const VALIDATION_LIST = [{ loc: ["query", "limit"], msg: "ensure this value is less than or equal to 200", type: "value_error" }];
const refuse = (detail, status) => Promise.reject({
  message: `Request failed with status code ${status}`, response: { status, data: { detail } },
});
const noop = () => {};

// [name, element, the page's own fallback line]
const SCREENS = [
  ["Alerts", <AdminAlerts />, "Failed to load alerts."],
  ["Approvals", <AdminApprovals />, "Failed to load approvals."],
  ["Audit logs", <AdminAuditLogs />, "Failed to load audit logs."],
  ["Audit log drawer", <AdminAuditLogDrawer auditRef="row-1" open onClose={noop} />, "Could not load audit row."],
  ["Billing payments", <AdminBilling />, "Failed to load payments."],
  ["Dashboard", <AdminDashboard />, "Failed to load admin context."],
  ["Facilities", <AdminFacilities />, "Failed to load facilities."],
  ["Facility drawer", <AdminFacilityDrawer open barnId="barn-1" onClose={noop} />, "Could not load facility."],
  ["Horses", <AdminHorses />, "Failed to load horses."],
  ["Integration drawer", <AdminIntegrationDrawer slug="stripe" onClose={noop} />, "Failed to load integration detail."],
  ["Integrations", <AdminIntegrations />, "Failed to load integrations."],
  ["Reports", <AdminReports />, "Failed to load reports."],
  ["Settings", <AdminSettings />, "Failed to load settings."],
  ["Subscription drawer", <AdminSubscriptionDrawer adminRef="sub-1" open onClose={noop} />, "Could not load subscription."],
  ["Subscriptions", <AdminSubscriptions />, "Failed to load subscriptions."],
  ["Support", <AdminSupport />, "Failed to load tickets."],
  ["Support drawer", <AdminSupportDrawer ticketRef="t-1" open onClose={noop} />, "Could not load ticket."],
  ["Users", <AdminUsers />, "Failed to load users."],
  ["User drawer", <UserDetailDrawer open userId="u-1" onClose={noop} onAction={noop} />, "Could not load user."],
  ["Billing admin", <AdminBillingDashboard />, "Could not load billing admin."],
];
const show = element => render(<MemoryRouter>{element}</MemoryRouter>);
const drawn = () => document.body.textContent;

beforeEach(() => { jest.clearAllMocks(); });

describe.each(SCREENS)("%s", (name, element, fallback) => {
  test("a refused audit record is drawn as the read's own line", async () => {
    api.get.mockImplementation(() => refuse(AUDIT_REFUSAL, 503));
    show(element);
    expect((await screen.findAllByText(READ_NOT_SHOWN, { exact: false })).length).toBeGreaterThan(0);
    expect(drawn()).not.toMatch(/\[object Object\]|not performed|status code 503/);
  });

  test("a validation list is drawn as the page's fallback", async () => {
    api.get.mockImplementation(() => refuse(VALIDATION_LIST, 422));
    show(element);
    expect((await screen.findAllByText(fallback, { exact: false })).length).toBeGreaterThan(0);
    expect(drawn()).not.toMatch(/\[object Object\]|value_error|status code 422/);
  });

  test("a string is drawn as it came", async () => {
    api.get.mockImplementation(() => refuse("Platform admin role required.", 403));
    show(element);
    expect((await screen.findAllByText("Platform admin role required.", { exact: false })).length).toBeGreaterThan(0);
  });
});

test("the feature report's toast gets a line of text for an object and for a list", async () => {
  api.get.mockImplementation(() => refuse(AUDIT_REFUSAL, 503));
  show(<AdminFeatures />);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(READ_NOT_SHOWN));
  api.get.mockImplementation(() => refuse(VALIDATION_LIST, 422));
  show(<AdminFeatures />);
  await waitFor(() => expect(toast.error).toHaveBeenLastCalledWith("Could not load the feature report."));
});

// The reads one step in: a tab, a row's drawer, a panel that opens. `serve` answers the routes named and
// refuses every other one, so the screen around the refused read is the real one.
const serve = (answers, detail = AUDIT_REFUSAL, status = 503) => api.get.mockImplementation(url => {
  const hit = Object.keys(answers).find(key => String(url).startsWith(key));
  return hit ? Promise.resolve({ data: answers[hit] }) : refuse(detail, status);
});

test.each([
  ["events", "Failed to load webhook events."],
  ["dunning", "Failed to load dunning status."],
  ["kyc", "Could not load the KYC roster."],
])("Billing, the %s tab: an object and a list are each a line and the tabs stay", async (tab, fallback) => {
  serve({ "/admin/portal/payments": { items: [], total: 0 } });
  show(<AdminBilling />);
  fireEvent.click(screen.getByTestId(`admin-billing-tab-${tab}`));
  expect(await screen.findByText(READ_NOT_SHOWN)).toBeInTheDocument();
  expect(drawn()).not.toMatch(/\[object Object\]|not performed/);
  expect(screen.getByTestId("admin-billing-tabs")).toBeInTheDocument();

  serve({ "/admin/portal/payments": { items: [], total: 0 } }, VALIDATION_LIST, 422);
  fireEvent.click(screen.getByTestId("admin-billing-tab-payments"));
  fireEvent.click(screen.getByTestId(`admin-billing-tab-${tab}`));
  expect(await screen.findByText(fallback)).toBeInTheDocument();
});

const KYC_ROSTER = { items: [{ kind: "individual", id: "u1", full_name: "Casey Vet", role: "veterinarian", status: "eligible", payouts: {} }] };

test("Billing, one KYC account: a refused account read is a line, not [object Object]", async () => {
  api.get.mockImplementation(url => (url === "/admin/billing/kyc/accounts"
    ? Promise.resolve({ data: KYC_ROSTER }) : refuse(AUDIT_REFUSAL, 503)));
  show(<AdminBilling />);
  fireEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  fireEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-detail-error")).toHaveTextContent(READ_NOT_SHOWN);
  expect(screen.getByTestId("admin-billing-kyc-table")).toBeInTheDocument();
  expect(drawn()).not.toMatch(/\[object Object\]/);
});

test("Billing, read again from Stripe: an action's refusal keeps the server's sentence, a list gives the fallback", async () => {
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/admin/billing/kyc/accounts"
    ? KYC_ROSTER : { id: "u1", full_name: "Casey Vet", status: "eligible", resync_enabled: true, payouts: [] } }));
  show(<AdminBilling />);
  fireEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  fireEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  const reason = await screen.findByTestId("admin-billing-kyc-resync-reason");
  fireEvent.change(reason, { target: { value: "Provider says the bank was fixed" } });

  api.post.mockImplementation(() => refuse(AUDIT_REFUSAL, 503));
  fireEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-resync-notice")).toHaveTextContent(AUDIT_REFUSAL.message));

  api.post.mockImplementation(() => refuse(VALIDATION_LIST, 422));
  fireEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-resync-notice"))
    .toHaveTextContent("The request was refused before Stripe was read."));
  expect(screen.getByTestId("admin-billing-kyc-table")).toBeInTheDocument();
});

test("Horses, one horse's ledger summary: the drawer shows the line and the list stays", async () => {
  serve({ "/admin/portal/horses?": { items: [{ id: "h1", name: "Juniper", status: "active" }], total: 1, next_cursor: null } });
  show(<AdminHorses />);
  fireEvent.click(await screen.findByTestId("admin-horses-row-h1"));
  expect(await screen.findByTestId("admin-horse-drawer-error")).toHaveTextContent(READ_NOT_SHOWN);
  expect(screen.getByTestId("admin-horses-row-h1")).toBeInTheDocument();
  expect(drawn()).not.toMatch(/\[object Object\]/);
});

describe("Reports, the CSV export", () => {
  const realFetch = global.fetch;
  afterEach(() => { global.fetch = realFetch; });
  const answer = (status, body) => { global.fetch = jest.fn().mockResolvedValue({ ok: false, status, json: body }); };
  const press = async () => {
    api.get.mockResolvedValue({ data: {} });
    show(<AdminReports />);
    fireEvent.click(await screen.findByTestId("admin-reports-csv-download"));
    return screen.findByTestId("admin-reports-csv-error");
  };

  test("a refused audit record says no file was produced", async () => {
    answer(503, async () => ({ detail: AUDIT_REFUSAL }));
    expect(await press()).toHaveTextContent(EXPORT_NOT_MADE);
    expect(drawn()).not.toMatch(/\[object Object\]|not performed/);
    expect(global.fetch).toHaveBeenCalledWith(expect.stringContaining("/admin/portal/reports/export.csv?type="), expect.anything());
  });

  test("a string is shown as it came", async () => {
    answer(403, async () => ({ detail: "Your platform role cannot export." }));
    expect(await press()).toHaveTextContent("Your platform role cannot export.");
  });

  test.each([
    ["a validation list", 422, async () => ({ detail: VALIDATION_LIST })],
    ["a body that is not JSON", 502, async () => { throw new SyntaxError("Unexpected token <"); }],
  ])("%s gives the status line", async (label, status, body) => {
    answer(status, body);
    expect(await press()).toHaveTextContent(`Export failed (${status})`);
    expect(drawn()).not.toMatch(/\[object Object\]/);
  });
});

describe("Billing admin, the reads behind the overview", () => {
  const OVERVIEW = {
    "/admin/billing/overview": { stuck: { billing_events: 2, threshold_minutes: 10 } },
    "/admin/billing/subscriptions?": { items: [{ subscription_id: "sub_1", barn_name: "Hillside", status: "active" }], total: 1 },
  };

  test("a stuck queue that is refused shows the line inside its panel", async () => {
    serve(OVERVIEW);
    show(<AdminBillingDashboard />);
    fireEvent.click(await screen.findByTestId("stuck-events-toggle"));
    expect(await within(screen.getByTestId("stuck-events-list")).findByText(READ_NOT_SHOWN)).toBeInTheDocument();
    expect(screen.getByTestId("admin-billing-row-sub_1")).toBeInTheDocument();
  });

  test("one subscription that is refused shows the line inside its drawer", async () => {
    serve(OVERVIEW, VALIDATION_LIST, 422);
    show(<AdminBillingDashboard />);
    fireEvent.click(await screen.findByTestId("admin-billing-row-sub_1"));
    expect(await within(screen.getByTestId("admin-billing-drawer")).findByText("Could not load.")).toBeInTheDocument();
    expect(drawn()).not.toMatch(/\[object Object\]|value_error/);
  });
});

// The dashboard's activity feed is one of the reads refused when its access row cannot be saved. The page
// around it answers, so the feed's own line is the one drawn: the read's words, the fallback, or the string.
test.each([
  [AUDIT_REFUSAL, 503, READ_NOT_SHOWN],
  [VALIDATION_LIST, 422, "Could not load activity feed."],
  ["Platform admin role required.", 403, "Platform admin role required."],
])("Dashboard, the activity feed: a refusal is drawn in the feed as a line (%#)", async (detail, status, line) => {
  serve({
    "/admin/portal/me": { platform_role: "platform_admin", sections: [] },
    "/admin/portal/kpis": {},
    "/admin/portal/subscription-health": {},
  }, detail, status);
  show(<AdminDashboard />);
  expect(await screen.findByTestId("admin-activity-error")).toHaveTextContent(line);
  expect(screen.queryByTestId("admin-dashboard-error")).toBeNull();
  expect(drawn()).not.toMatch(/\[object Object\]|not performed|value_error/);
});
