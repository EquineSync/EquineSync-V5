import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { GroupVisitsList, GroupVisitDetail, OwnerGroupVisit, timingText } from "./CareGroupVisits";
import { withGroupVisits, GROUP_VISITS_ITEM, OWNER_GROUP_VISITS_ITEM } from "../components/Sidebar";
import { groupVisitsAvailable, resetGroupVisitsAvailable } from "../lib/groupVisitsCapability";
import { featureHomeForPath } from "../lib/featureHomes";
import { api } from "../lib/api";

let mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() },
  fmtDate: (v) => String(v), fmtDateTime: (v) => String(v),
}));

const group = (extra = {}) => ({
  id: "cgv_1", service: "Spring vaccinations", category: "vet", provider_user_id: "vet-1",
  timing: { mode: "day", day: "2026-11-20" }, location: "Wash rack", signup_deadline: null, status: "draft",
  version: 4, roster: [], request: null, visit: null, resend_needed: false, ...extra,
});

function Where() {
  const location = useLocation();
  return <div data-testid="where">{location.pathname}</div>;
}

const renderAt = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <Routes>
      <Route path="/care/group-visits" element={<><GroupVisitsList /><Where /></>} />
      <Route path="/care/group-visits/:gid" element={<><GroupVisitDetail /><Where /></>} />
      <Route path="/owner/group-visits" element={<><GroupVisitsList /><Where /></>} />
      <Route path="/owner/group-visits/:gid" element={<><OwnerGroupVisit /><Where /></>} />
    </Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); api.put.mockReset(); api.delete.mockReset();
  resetGroupVisitsAvailable();
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-b" };
});

test("the list says the feature is not here when the server has no group visits", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  renderAt("/care/group-visits");
  expect(await screen.findByTestId("group-visits-unavailable")).toBeInTheDocument();
});

test("management creates a group visit with one request id and Providers' timing shape", async () => {
  api.get.mockImplementation((url) => (url === "/care/group-visits/providers"
    ? Promise.resolve({ data: { items: [{ provider_user_id: "vet-1", name: "Valley Vets", category: "vet" }] } })
    : Promise.resolve({ data: { items: [] } })));
  api.post.mockResolvedValue({ data: { group_visit: group(), replayed: false } });
  renderAt("/care/group-visits");
  fireEvent.click(await screen.findByTestId("group-visit-new"));
  await screen.findByRole("option", { name: "Valley Vets" });
  fireEvent.change(screen.getByTestId("group-visit-provider"), { target: { value: "vet-1" } });
  fireEvent.change(screen.getByTestId("group-visit-service"), { target: { value: "Spring vaccinations" } });
  fireEvent.change(screen.getByTestId("group-visit-day"), { target: { value: "2026-11-20" } });
  fireEvent.click(screen.getByTestId("group-visit-create-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/care/group-visits");
  expect(body).toMatchObject({ provider_user_id: "vet-1", category: "vet", service: "Spring vaccinations",
    timing: { mode: "day", day: "2026-11-20" }, location: null, signup_deadline: null });
  expect(body.request_id).toMatch(/^cgv-/);
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/care/group-visits/cgv_1"));
});

test("the roster shows what the server says about each horse, and sending reports horses not sent", async () => {
  const roster = [
    { horse_id: "h1", checked: true, need: "Shots", late: false, review: null, provider_access: true, on_request: false },
    { horse_id: "h4", checked: true, need: null, late: false, review: null, provider_access: false, on_request: false },
    { horse_id: "h2", checked: false, need: null, late: true, review: null, provider_access: true, on_request: false },
  ];
  api.get.mockImplementation((url) => (url === "/horses"
    ? Promise.resolve({ data: [{ id: "h1", name: "Bella" }, { id: "h2", name: "Comet" }, { id: "h4", name: "Nogrant" }, { id: "h5", name: "Dot" }] })
    : Promise.resolve({ data: group({ roster }) })));
  api.post.mockResolvedValue({ data: { group_visit: group({ status: "sent" }), request: { id: "pvr_1" }, not_sent: ["h4"] } });
  api.put.mockResolvedValue({ data: { group_visit: group({ roster }) } });
  renderAt("/care/group-visits/cgv_1");
  expect(await screen.findByTestId("group-visit-noaccess-h4")).toHaveTextContent("no access");
  expect(screen.getByTestId("group-visit-late-h2")).toHaveTextContent("review");
  fireEvent.click(screen.getByTestId("group-visit-check-h2"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/care/group-visits/cgv_1/roster/h2", { checked: true }));
  fireEvent.click(screen.getByTestId("group-visit-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/group-visits/cgv_1/send",
    expect.objectContaining({ respond_by: expect.stringMatching(/Z$/) })));
  expect(await screen.findByRole("status")).toHaveTextContent("Nogrant");
});

test("a planned visit closes the roster and names held changes; preparation shows what is missing", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Bella" }] });
    if (url.endsWith("/prep")) {
      return Promise.resolve({ data: { day: "2026-11-20", prep_available: true, horses: [
        { horse_id: "h1", horse_name: "Bella", lists: [], missing: [{ kind: "no_list" }] }] } });
    }
    return Promise.resolve({ data: group({ status: "sent", held_changes_not_sent: true,
      request: { id: "pvr_1", status: "accepted", visit_id: "pv_1" },
      roster: [{ horse_id: "h1", checked: true, provider_access: true, on_request: true }] }) });
  });
  renderAt("/care/group-visits/cgv_1");
  expect(await screen.findByTestId("group-visit-held")).toBeInTheDocument();
  expect(screen.getByTestId("group-visit-check-h1")).toBeDisabled();
  expect(screen.queryByTestId("group-visit-send")).toBeNull();
  fireEvent.click(screen.getByTestId("group-visit-prep-load"));
  expect(await screen.findByTestId("group-visit-prep-missing")).toHaveTextContent("No preparation list");
});

test("opening sign-up reports how many people were told", async () => {
  api.get.mockImplementation((url) => (url === "/horses" ? Promise.resolve({ data: [] })
    : Promise.resolve({ data: group({ roster: [{ horse_id: "h1", checked: true }] }) })));
  api.post.mockResolvedValue({ data: { group_visit: group(), told: 2 } });
  renderAt("/care/group-visits/cgv_1");
  fireEvent.click(await screen.findByTestId("group-visit-open-signup"));
  expect(await screen.findByRole("status")).toHaveTextContent("Told 2 people");
  expect(api.post).toHaveBeenCalledWith("/care/group-visits/cgv_1/open-sign-up");
});

test("the owner sees only their rows and signs up a horse not yet on the visit", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  api.get.mockImplementation((url) => (url === "/horses"
    ? Promise.resolve({ data: [{ id: "h1", name: "Bella" }, { id: "h7", name: "Pip" }] })
    : Promise.resolve({ data: group({ roster: [{ horse_id: "h1", checked: true, need: null, late: false,
      review: null, on_request: false, provider_access: false }] }) })));
  api.post.mockResolvedValue({ data: { group_visit: group(), late: true } });
  renderAt("/owner/group-visits/cgv_1");
  expect(await screen.findByTestId("owner-group-visit-noaccess-h1")).toBeInTheDocument();
  const choose = screen.getByTestId("owner-group-visit-choose");
  expect(screen.queryByRole("option", { name: "Bella" })).toBeNull();   // already on the visit
  fireEvent.change(choose, { target: { value: "h7" } });
  fireEvent.click(screen.getByTestId("owner-group-visit-sign-up"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/group-visits/cgv_1/sign-up/h7", { need: null }));
  expect(await screen.findByRole("status")).toHaveTextContent("after the deadline");
});

test("the owner's list opens the owner page", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  api.get.mockImplementation((url) => (url === "/care/group-visits"
    ? Promise.resolve({ data: { items: [group()] } }) : Promise.resolve({ data: group() })));
  renderAt("/owner/group-visits");
  expect(screen.queryByTestId("group-visit-new")).toBeNull();
  fireEvent.click(await screen.findByTestId("group-visit-row-cgv_1"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/owner/group-visits/cgv_1"));
});

test("the menu entry appears only where the server has group visits, in the role's own section", () => {
  const sections = [{ label: "Operations", items: [] }, { label: "My Horse", items: [] }];
  expect(withGroupVisits(sections, false, "barn_manager")).toBe(sections);
  expect(withGroupVisits(sections, true, "barn_manager")[0].items).toEqual([GROUP_VISITS_ITEM]);
  expect(withGroupVisits(sections, true, "horse_owner")[1].items).toEqual([OWNER_GROUP_VISITS_ITEM]);
  expect(withGroupVisits(sections, true, "groom")).toBe(sections);
});

test("the probe keeps a 'not here' answer and asks again after any other failure", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  expect(await groupVisitsAvailable()).toBe(false);
  api.get.mockResolvedValueOnce({ data: { items: [] } });
  expect(await groupVisitsAvailable()).toBe(true);
  resetGroupVisitsAvailable();
  api.get.mockResolvedValueOnce({ data: [] });   // not the list's shape
  expect(await groupVisitsAvailable()).toBe(false);
  resetGroupVisitsAvailable();
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  expect(await groupVisitsAvailable()).toBe(false);
  expect(await groupVisitsAvailable()).toBe(false);
  expect(api.get).toHaveBeenCalledTimes(4);
});

test("feature titles return to the group-visit homes, and timings read plainly", () => {
  expect(featureHomeForPath("/care/group-visits/cgv_1")).toBe("/care/group-visits");
  expect(featureHomeForPath("/owner/group-visits/cgv_1")).toBe("/owner/group-visits");
  expect(timingText({ mode: "day", day: "2026-11-20" })).toBe("2026-11-20 (any time that day)");
});
