import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MaintenanceHome, MaintenanceIssueDetail, clearPrivateMaintenanceWork, changedFields } from "./Maintenance";
import { withMaintenance, MAINTENANCE_ITEM } from "../components/Sidebar";
import { api } from "../lib/api";
import { resetMaintenanceCapabilities } from "../lib/maintenanceCapability";
import { featureHomeForPath } from "../lib/featureHomes";

let mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (v) => String(v) }));
jest.mock("./Equipment", () => () => <div data-testid="equipment-page">Equipment</div>);

const CAPS = { enabled: true, can_report: true, can_work: false, can_manage: false, target_kinds: ["equipment_item", "stall", "place"],
  unavailable: { photos: "Photo attachments are not available yet. Describe what you saw." } };
const issue = (extra = {}) => ({
  id: "fmi_1", version: 2, status: "reported", open: true, target: { kind: "place", id: null, label: "Hay barn roof" },
  description: "Leak over bay 3", observed_at: null, entered_at: "2026-10-25T13:00:00+00:00", reporter: { user_id: "owner-1", name: "Owner" },
  potential_hazard: false, team: null, setup_needed: true, information_requests: [], notes: [], resolution: null,
  resolution_amendments: [], disposition: null, service: { restricted: false, restriction: null, verification: null }, ...extra,
});

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>;
}

const renderAt = (path, state) => render(
  <MemoryRouter initialEntries={[state ? { pathname: path, state } : path]}>
    <Routes>
      <Route path="/" element={<div data-testid="root-page" />} />
      <Route path="/maintenance" element={<><MaintenanceHome /><Where /></>} />
      <Route path="/maintenance/issues/:issueId" element={<><MaintenanceIssueDetail /><Where /></>} />
      <Route path="/equipment" element={<Where />} />
    </Routes>
  </MemoryRouter>,
);

function serve({ caps = CAPS, list = { items: [] }, detail = issue(), detailError = null } = {}) {
  api.get.mockImplementation((url) => {
    if (url === "/facility-maintenance/capabilities") return Promise.resolve({ data: caps });
    if (url === "/facility-maintenance/issues") return Promise.resolve({ data: list });
    if (url === "/facility-maintenance/targets") return Promise.resolve({ data: { equipment_item: [{ id: "eq1", label: "Trailer" }], stall: [] } });
    if (url === "/facility-maintenance/people") return Promise.resolve({ data: { items: [] } });
    if (url === "/facility-maintenance/teams") return Promise.resolve({ data: { teams: [], responsibilities: [] } });
    if (url === "/facility-maintenance/visits") return Promise.resolve({ data: { items: [] } });
    if (url.startsWith("/facility-maintenance/issues/")) return detailError ? Promise.reject(detailError) : Promise.resolve({ data: detail });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  resetMaintenanceCapabilities();
  clearPrivateMaintenanceWork();
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
});

test("switched off, /maintenance stays the Equipment page for staff and sends others home", async () => {
  mockUser = { id: "groom-1", role: "groom", barn_id: "barn-b" };
  serve({ caps: { enabled: false } });
  renderAt("/maintenance");
  expect(await screen.findByTestId("equipment-page")).toBeInTheDocument();
  resetMaintenanceCapabilities();
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  renderAt("/maintenance");
  expect(await screen.findByTestId("root-page")).toBeInTheDocument();
});

test("an owner reports a place and sees the receipt; the draft is cleared", async () => {
  serve();
  api.post.mockResolvedValue({ data: { receipt: { issue_id: "fmi_9", entered_at: "2026-10-25T14:00:00Z", routed_to_team: false }, issue: issue() } });
  renderAt("/maintenance");
  const form = await screen.findByRole("form", { name: "Report a problem" });
  const kinds = [...form.querySelector("select").options].map((o) => o.value);
  expect(kinds).toEqual(["place"]);
  fireEvent.change(screen.getByLabelText("Where"), { target: { value: "Hay barn roof" } });
  fireEvent.change(screen.getByLabelText("What did you see"), { target: { value: "Leak over bay 3" } });
  fireEvent.click(screen.getByLabelText("I don't know when"));
  fireEvent.click(screen.getByText("Send report"));
  expect(await screen.findByTestId("report-receipt")).toHaveTextContent("Reference fmi_9");
  expect(screen.getByTestId("report-receipt")).toHaveTextContent("listed as unassigned");
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/facility-maintenance/issues");
  expect(body).toMatchObject({ target: { kind: "place", label: "Hay barn roof" }, observed_at: null, potential_hazard: false });
  expect(screen.getByLabelText("What did you see")).toHaveValue("");
});

test("a lost answer says the report is not confirmed, keeps the text, and resends with the same id", async () => {
  serve();
  api.post.mockRejectedValueOnce(new Error("Network Error"))
    .mockResolvedValueOnce({ data: { receipt: { issue_id: "fmi_9", entered_at: "t", routed_to_team: true }, issue: issue() } });
  renderAt("/maintenance");
  fireEvent.change(await screen.findByLabelText("Where"), { target: { value: "Gate" } });
  fireEvent.change(screen.getByLabelText("What did you see"), { target: { value: "Latch broken" } });
  fireEvent.click(screen.getByText("Send report"));
  expect(await screen.findByTestId("report-uncertain")).toHaveTextContent("Not confirmed");
  expect(screen.getByLabelText("What did you see")).toHaveValue("Latch broken");
  fireEvent.click(screen.getByText("Send report"));
  await screen.findByTestId("report-receipt");
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("an unsent draft survives leaving the page", async () => {
  serve();
  const first = renderAt("/maintenance");
  fireEvent.change(await screen.findByLabelText("What did you see"), { target: { value: "Water trough cracked" } });
  first.unmount();
  resetMaintenanceCapabilities();
  renderAt("/maintenance");
  expect(await screen.findByLabelText("What did you see")).toHaveValue("Water trough cracked");
  clearPrivateMaintenanceWork();
});

test("an item's own Report a problem link preselects it", async () => {
  serve();
  renderAt("/maintenance?kind=equipment_item&target=eq7&label=Mower");
  const form = await screen.findByRole("form", { name: "Report a problem" });
  expect(form.querySelector("select").value).toBe("equipment_item");
  expect(screen.getByLabelText("Equipment item")).toHaveValue("eq7");
});

test("workers see unassigned issues called out, not shown as assigned", async () => {
  mockUser = { id: "trainer-1", role: "trainer", barn_id: "barn-b" };
  serve({ caps: { ...CAPS, can_work: true }, list: { items: [issue()], unassigned: 1, hazards_without_incident: 0 } });
  renderAt("/maintenance");
  expect(await screen.findByTestId("unassigned-summary")).toHaveTextContent("1 open issue unassigned");
  expect(screen.getByTestId("unassigned")).toHaveTextContent("no responsible team");
  expect(screen.getByRole("heading", { name: "Work list" })).toBeInTheDocument();
});

test("an issue the reader may not see shows a safe unavailable state", async () => {
  serve({ detailError: { response: { status: 404, data: { detail: "This maintenance record is unavailable." } } } });
  renderAt("/maintenance/issues/fmi_x");
  expect(await screen.findByTestId("issue-unavailable")).toBeInTheDocument();
  expect(screen.queryByText("Leak over bay 3")).not.toBeInTheDocument();
  expect(screen.getByText("Go to Maintenance")).toHaveAttribute("href", "/maintenance");
});

test("Back returns to where the reader came from", async () => {
  serve();
  renderAt("/maintenance/issues/fmi_1", { from: "/equipment" });
  fireEvent.click(await screen.findByText("Back"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/equipment"));
});

test("a change refused because someone else changed the issue shows what changed", async () => {
  mockUser = { id: "trainer-1", role: "trainer", barn_id: "barn-b" };
  serve({ caps: { ...CAPS, can_work: true } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "issue_changed", message: "This issue changed. Review its current version.",
    current: issue({ version: 3, status: "in_progress", history: [] }) } } } });
  renderAt("/maintenance/issues/fmi_1");
  fireEvent.click(await screen.findByText("Start work"));
  expect(await screen.findByTestId("issue-conflict")).toHaveTextContent("Changed: status");
  expect(api.post.mock.calls[0][1]).toMatchObject({ action: "start", version: 2 });
});

test("changedFields compares only what the person relied on", () => {
  expect(changedFields(issue(), issue({ version: 9, status: "resolved", notes: [{ id: "n" }] }))).toEqual(["status"]);
});

test("the sidebar adds Maintenance once, only when switched on", () => {
  const sections = [{ label: "Operations", items: [{ to: "/equipment", label: "Equipment" }] }];
  expect(withMaintenance(sections, false)).toBe(sections);
  const shown = withMaintenance(sections, true);
  expect(shown[0].items).toContain(MAINTENANCE_ITEM);
  expect(withMaintenance(shown, true)[0].items.filter((i) => i === MAINTENANCE_ITEM)).toHaveLength(1);
});

test("the maintenance title returns to the maintenance home", () => {
  expect(featureHomeForPath("/maintenance")).toBe("/maintenance");
  expect(featureHomeForPath("/maintenance/issues/fmi_1")).toBe("/maintenance");
});

test("arriving from an item's link keeps an unsent report until the person discards it", async () => {
  serve();
  window.sessionStorage.setItem("fm-draft:owner-1", JSON.stringify({ kind: "place", target_id: "", label: "Gate",
    description: "Latch broken", observed_at: "", observed_unknown: true, potential_hazard: false }));
  renderAt("/maintenance?kind=equipment_item&target=eq7&label=Mower");
  expect(await screen.findByLabelText("What did you see")).toHaveValue("Latch broken");
  fireEvent.click(screen.getByText("Discard it and report Mower"));
  expect(screen.getByLabelText("What did you see")).toHaveValue("");
  expect(screen.getByLabelText("Equipment item")).toHaveValue("eq7");
});

test("amending a resolution sends the changed fields with the reason", async () => {
  mockUser = { id: "trainer-1", role: "trainer", barn_id: "barn-b" };
  const resolved = issue({ status: "resolved", open: false, history: [], notices: [],
    resolution: { work_performed: "Replaced bulb", resolution: "Works", performed_at: "t", performer: { name: "Pat" } } });
  serve({ caps: { ...CAPS, can_work: true }, detail: resolved });
  api.post.mockResolvedValue({ data: { issue: resolved } });
  renderAt("/maintenance/issues/fmi_1");
  const form = await screen.findByRole("form", { name: "Amend resolution" });
  const save = screen.getByText("Save amendment");
  expect(save).toBeDisabled();
  fireEvent.change(form.querySelector("textarea"), { target: { value: "Replaced socket" } });
  fireEvent.change(screen.getByLabelText("Why it is being amended"), { target: { value: "Wrong part" } });
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const body = api.post.mock.calls[0][1];
  expect(body).toMatchObject({ action: "amend_resolution", reason: "Wrong part", work_performed: "Replaced socket" });
  expect(body).not.toHaveProperty("resolution");
});

test("capabilities are asked again for a different person", async () => {
  mockUser = { id: "manager-1", role: "barn_manager", barn_id: "barn-b" };
  serve({ caps: { ...CAPS, can_work: true, can_manage: true } });
  const first = renderAt("/maintenance");
  await screen.findByRole("heading", { name: "Teams" });
  first.unmount();
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  serve();
  renderAt("/maintenance");
  await screen.findByRole("heading", { name: "My reports" });
  expect(screen.queryByRole("heading", { name: "Teams" })).not.toBeInTheDocument();
});

test("with utility failures on, a report can name the failed utility and what was done (FF-18-R007)", async () => {
  serve({ caps: { ...CAPS, utility_kinds: ["water", "electrical"] } });
  api.post.mockResolvedValue({ data: { receipt: { issue_id: "fmi_10", entered_at: "2026-10-25T14:00:00Z", routed_to_team: false }, issue: issue() } });
  renderAt("/maintenance");
  await screen.findByRole("form", { name: "Report a problem" });
  fireEvent.change(screen.getByLabelText("Where"), { target: { value: "Barn aisle" } });
  fireEvent.change(screen.getByLabelText("What did you see"), { target: { value: "No water at any tap" } });
  fireEvent.change(screen.getByTestId("report-utility-kind"), { target: { value: "water" } });
  expect(screen.getByText(/facility contacts are told at once/)).toBeInTheDocument();
  fireEvent.change(screen.getByTestId("report-action-taken"), { target: { value: "Filled buckets from the wash rack" } });
  fireEvent.click(screen.getByText("Send report"));
  await screen.findByTestId("report-receipt");
  expect(api.post.mock.calls[0][1]).toMatchObject({ utility_kind: "water", action_taken: "Filled buckets from the wash rack" });
});

test("an issue read that fails on the network offers a retry that reads it again", async () => {
  let calls = 0;
  serve();
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url.startsWith("/facility-maintenance/issues/") && ++calls === 1
    ? Promise.reject(new Error("Network Error")) : base(url)));
  renderAt("/maintenance/issues/fmi_1");
  expect(await screen.findByText("Could not load this issue.")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("issue-retry"));
  expect(await screen.findByTestId("maintenance-issue-detail")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
