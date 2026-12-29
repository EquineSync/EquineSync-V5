import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { GroupVisitsList, GroupVisitDetail, OwnerGroupVisit, timingText } from "./CareGroupVisits";
import { withGroupVisits, GROUP_VISITS_ITEM, OWNER_GROUP_VISITS_ITEM } from "../components/Sidebar";
import { groupVisitsAvailable, resetGroupVisitsAvailable } from "../lib/groupVisitsCapability";
import { featureHomeForPath } from "../lib/featureHomes";
import { api } from "../lib/api";

let mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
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
      <Route path="/care/group-visits/:gid" element={<><GroupVisitDetail /><Where /><Link to="/care/group-visits/cgv_2">next</Link></>} />
      <Route path="/owner/group-visits" element={<><GroupVisitsList /><Where /></>} />
      <Route path="/owner/group-visits/:gid" element={<><OwnerGroupVisit /><Where /></>} />
    </Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); api.put.mockReset(); api.delete.mockReset(); api.patch.mockReset();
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
  expect(screen.getByTestId("group-visit-late-h2")).toHaveTextContent("include or decline");
  fireEvent.click(screen.getByTestId("group-visit-check-h2"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/care/group-visits/cgv_1/roster/h2", { checked: true }));
  await waitFor(() => expect(screen.getByTestId("group-visit-send")).not.toBeDisabled());   // one action at a time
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

test("a need that fails to save keeps what was typed", async () => {
  api.get.mockImplementation((url) => (url === "/horses" ? Promise.resolve({ data: [{ id: "h1", name: "Bella" }] })
    : Promise.resolve({ data: group({ roster: [{ horse_id: "h1", checked: true, need: null }] }) })));
  api.put.mockRejectedValue({ response: { data: { detail: { message: "The group visit changed meanwhile; reload it." } } } });
  renderAt("/care/group-visits/cgv_1");
  const field = await screen.findByLabelText("What Bella needs");
  fireEvent.change(field, { target: { value: "Coggins" } });
  fireEvent.click(screen.getByText("Save Need"));
  expect(await screen.findByRole("alert")).toHaveTextContent("changed meanwhile");
  await waitFor(() => expect(screen.getByLabelText("What Bella needs")).toHaveValue("Coggins"));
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

test("the owner sees only their rows and signs up a horse the server says is theirs to sign up", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  api.get.mockImplementation((url) => (url === "/horses"
    ? Promise.resolve({ data: [{ id: "h-other", name: "Someone else's", member_view: true }] })   // never used
    : Promise.resolve({ data: group({ sign_up_horses: [{ horse_id: "h7", name: "Pip" }],
      roster: [{ horse_id: "h1", horse_name: "Bella", checked: true, need: null, late: false,
        review: null, on_request: false, provider_access: false }] }) })));
  api.post.mockResolvedValue({ data: { group_visit: group(), late: true } });
  renderAt("/owner/group-visits/cgv_1");
  expect(await screen.findByTestId("owner-group-visit-noaccess-h1")).toBeInTheDocument();
  expect(screen.getByTestId("owner-group-visit-horse-h1")).toHaveTextContent("Bella");
  const choose = screen.getByTestId("owner-group-visit-choose");
  expect(screen.queryByRole("option", { name: "Someone else's" })).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/horses");
  fireEvent.change(choose, { target: { value: "h7" } });
  fireEvent.click(screen.getByTestId("owner-group-visit-sign-up"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/group-visits/cgv_1/sign-up/h7", { need: null }));
  expect(await screen.findByRole("status")).toHaveTextContent("after the deadline");
});

test("management following an owner link reads the group on its own page", async () => {
  api.get.mockImplementation((url) => (url === "/horses" ? Promise.resolve({ data: [] }) : Promise.resolve({ data: group() })));
  renderAt("/owner/group-visits/cgv_1");
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/care/group-visits/cgv_1"));
  expect(await screen.findByTestId("group-visit-page")).toBeInTheDocument();
});

test("owner lines say what reached the provider, and a declined request is said plainly", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  api.get.mockResolvedValue({ data: group({ status: "sent", request_closed: "declined", roster: [
    { horse_id: "h1", horse_name: "Bella", checked: true, on_request: true },
    { horse_id: "h2", horse_name: "Comet", checked: true, on_request: false }] }) });
  renderAt("/owner/group-visits/cgv_1");
  expect(await screen.findByTestId("owner-group-visit-line-h1")).toHaveTextContent("declined");
  expect(screen.getByTestId("owner-group-visit-line-h2")).toHaveTextContent("not sent to the provider yet");
  expect(screen.queryByTestId("owner-group-visit-choose")).toBeNull();
});

test("a late sign-up is declined in one step, and a double click sends once", async () => {
  let resolveSend;
  api.get.mockImplementation((url) => (url === "/horses" ? Promise.resolve({ data: [{ id: "h2", name: "Comet" }] })
    : Promise.resolve({ data: group({ roster: [{ horse_id: "h2", checked: false, late: true, review: null }] }) })));
  api.put.mockResolvedValue({ data: {} });
  api.post.mockImplementation(() => new Promise((res) => { resolveSend = res; }));
  renderAt("/care/group-visits/cgv_1");
  fireEvent.click(await screen.findByTestId("group-visit-decline-h2"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/care/group-visits/cgv_1/roster/h2", { checked: false }));
  await waitFor(() => expect(screen.getByTestId("group-visit-send")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("group-visit-send"));
  fireEvent.click(screen.getByTestId("group-visit-send"));
  expect(api.post).toHaveBeenCalledTimes(1);
  resolveSend({ data: { not_sent: [] } });
  expect(await screen.findByRole("status")).toHaveTextContent("Sent to the provider");
});

test("cancelling asks once more before it withdraws the request", async () => {
  api.get.mockImplementation((url) => (url === "/horses" ? Promise.resolve({ data: [] })
    : Promise.resolve({ data: group({ status: "sent", request: { id: "pvr_1", status: "open" } }) })));
  api.post.mockResolvedValue({ data: {} });
  renderAt("/care/group-visits/cgv_1");
  fireEvent.click(await screen.findByTestId("group-visit-cancel"));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("group-visit-cancel-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/group-visits/cgv_1/cancel", { reason: null }));
});

test("moving to another group starts afresh: the first group's preparation is not shown as the second's", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/horses") return Promise.resolve({ data: [] });
    if (url.endsWith("/prep")) return Promise.resolve({ data: { day: "2026-11-20", prep_available: true,
      horses: [{ horse_id: "h1", horse_name: "Bella", lists: [], missing: [{ kind: "no_list" }] }] } });
    return Promise.resolve({ data: group({ id: url.split("/").pop(), service: url.endsWith("cgv_2") ? "Teeth" : "Shots" }) });
  });
  renderAt("/care/group-visits/cgv_1");
  fireEvent.click(await screen.findByTestId("group-visit-prep-load"));
  await screen.findByTestId("group-visit-prep");
  fireEvent.click(screen.getByText("next"));
  await screen.findByText("Teeth");
  expect(screen.queryByTestId("group-visit-prep")).toBeNull();
  expect(screen.getByTestId("group-visit-prep-load")).toBeInTheDocument();
});

test("the window and exact timing shapes are sent as Providers reads them", async () => {
  api.get.mockImplementation((url) => (url === "/care/group-visits/providers"
    ? Promise.resolve({ data: { items: [{ provider_user_id: "vet-1", name: "Valley Vets" }] } })
    : Promise.resolve({ data: { items: [] } })));
  api.post.mockResolvedValue({ data: { group_visit: group() } });
  renderAt("/care/group-visits");
  fireEvent.click(await screen.findByTestId("group-visit-new"));
  await screen.findByRole("option", { name: "Valley Vets" });
  fireEvent.change(screen.getByTestId("group-visit-provider"), { target: { value: "vet-1" } });
  fireEvent.change(screen.getByTestId("group-visit-service"), { target: { value: "Shots" } });
  fireEvent.change(screen.getByTestId("group-visit-mode"), { target: { value: "window" } });
  fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-20T09:00" } });
  fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-11-20T12:00" } });
  fireEvent.click(screen.getByTestId("group-visit-create-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const timing = api.post.mock.calls[0][1].timing;
  expect(timing.mode).toBe("window");
  expect(timing.window_start).toBe(new Date("2026-11-20T09:00").toISOString());
  expect(timing.window_end).toBe(new Date("2026-11-20T12:00").toISOString());
  expect(timingText({ mode: "exact", at: "2026-11-20T10:00:00Z" })).toBe("2026-11-20T10:00:00Z");
  expect(timingText({ mode: "window", window_start: "a", window_end: "b" })).toBe("a to b");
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
  expect(withGroupVisits(sections, true, "trainer")[1].items).toEqual([OWNER_GROUP_VISITS_ITEM]);   // may own one
  expect(withGroupVisits(sections, true, "veterinarian")).toBe(sections);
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

// FF-10-R006: management moves a group visit to another day or time, against the version the form opened on. Once
// the provider has planned the visit, no move is offered here, and the page says the provider has it.
describe("moving a group visit to another day", () => {
  const detail = (extra) => api.get.mockImplementation((url) => (url === "/horses" ? Promise.resolve({ data: [] })
    : Promise.resolve({ data: group(extra) })));

  test("the form starts from the visit's own time and saves the new day against the version read", async () => {
    detail();
    api.patch.mockResolvedValue({ data: { group_visit: group({ timing: { mode: "day", day: "2026-11-27" }, version: 5 }), changed: true } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByTestId("group-visit-reschedule-mode")).toHaveValue("day");
    expect(screen.getByTestId("group-visit-reschedule-day")).toHaveValue("2026-11-20");
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    expect(await screen.findByRole("status")).toHaveTextContent(/^Saved\.$/);
    expect(api.patch).toHaveBeenCalledTimes(1);
    expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1", { timing: { mode: "day", day: "2026-11-27" }, expected_version: 4 });
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/care/group-visits/cgv_1").length).toBe(2));
  });

  test("a change while the request is open says it reaches the provider when sent again", async () => {
    detail({ status: "sent", request: { id: "pvr_1", status: "open" } });
    api.patch.mockResolvedValue({ data: { group_visit: group({ status: "sent", resend_needed: true }), changed: true } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved. The provider gets the change when you send it again.");
  });

  // CI runs on UTC, where a reader's clock and the stored instant agree. The page's own offset arithmetic (fromInstant)
  // is checked here on a clock 5h30 ahead of UTC, so a sign or offset slip fails in CI too. (Jest copies process.env,
  // so setting TZ at run time would not reach Date.)
  test("a window opens at the reader's clock time where that clock is not UTC", async () => {
    const offset = jest.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(-330);
    try {
      detail({ timing: { mode: "window", window_start: "2026-11-20T03:30:00+00:00", window_end: "2026-11-20T06:30:00+00:00" } });
      renderAt("/care/group-visits/cgv_1");
      fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
      expect(screen.getByLabelText("From")).toHaveValue("2026-11-20T09:00");
      expect(screen.getByLabelText("To")).toHaveValue("2026-11-20T12:00");
    } finally {
      offset.mockRestore();
    }
  });

  test("a window moves as Providers reads it, from the reader's own clock", async () => {
    const start = new Date(2026, 10, 20, 9, 0).toISOString();
    const end = new Date(2026, 10, 20, 12, 0).toISOString();
    detail({ timing: { mode: "window", window_start: start, window_end: end } });
    api.patch.mockResolvedValue({ data: { group_visit: group(), changed: true } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByLabelText("From")).toHaveValue("2026-11-20T09:00");
    expect(screen.getByLabelText("To")).toHaveValue("2026-11-20T12:00");
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-27T13:00" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-11-27T15:00" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1", { expected_version: 4, timing: {
      mode: "window", window_start: new Date(2026, 10, 27, 13, 0).toISOString(), window_end: new Date(2026, 10, 27, 15, 0).toISOString() } }));
  });

  test("saving the form as it opened sends nothing and says so", async () => {
    detail({ signup_deadline: "2026-11-18T09:30:45+00:00", note: "Gate code at the office" });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    expect(await screen.findByRole("status")).toHaveTextContent("Nothing was changed.");
    expect(api.patch).not.toHaveBeenCalled();
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
  });

  // Every other field of the visit is on the same form, and only what was changed is sent.
  const withProviders = (extra, items) => api.get.mockImplementation((url) => {
    if (url === "/horses") return Promise.resolve({ data: [] });
    if (url === "/care/group-visits/providers") {
      return items ? Promise.resolve({ data: { items } }) : Promise.reject(new Error("offline"));
    }
    return Promise.resolve({ data: group(extra) });
  });
  const VETS = [{ provider_user_id: "vet-1", name: "Valley Vets" }, { provider_user_id: "vet-2", name: "Hill Vets" }];
  const openForm = async () => {
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
  };
  const fill = (field, value) => fireEvent.change(screen.getByTestId(`group-visit-reschedule-${field}`), { target: { value } });
  const save = () => fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));

  test("the page and the form start from the visit's own details", async () => {
    withProviders({ note: "Gate code at the office", signup_deadline: new Date(2026, 10, 18, 9, 30).toISOString() }, VETS);
    await openForm();
    expect(await screen.findByTestId("group-visit-provider-name")).toHaveTextContent("Provider: Valley Vets");
    expect(screen.getByTestId("group-visit-note")).toHaveTextContent("Note for the provider: Gate code at the office");
    for (const [field, value] of [["provider", "vet-1"], ["category", "vet"], ["service", "Spring vaccinations"],
      ["location", "Wash rack"], ["deadline", "2026-11-18T09:30"], ["note", "Gate code at the office"]]) {
      expect(screen.getByTestId(`group-visit-reschedule-${field}`)).toHaveValue(value);
    }
  });

  test.each([
    ["category", "farrier", { category: "farrier" }],
    ["service", "  Autumn vaccinations ", { service: "Autumn vaccinations" }],
    ["location", "Barn aisle", { location: "Barn aisle" }],
    ["location", " ", { location: null }],
    ["deadline", "2026-11-18T09:30", { signup_deadline: new Date(2026, 10, 18, 9, 30).toISOString() }],
    ["note", "Use the back gate", { note: "Use the back gate" }],
  ])("a changed %s is the only field sent", async (field, value, sent) => {
    withProviders({}, VETS);
    api.patch.mockResolvedValue({ data: { group_visit: group({ version: 5 }), changed: true } });
    await openForm();
    fill(field, value);
    save();
    expect(await screen.findByRole("status")).toHaveTextContent(/^Saved\.$/);
    expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1", { ...sent, expected_version: 4 });
  });

  test("a deadline and a note can be cleared", async () => {
    withProviders({ signup_deadline: "2026-11-18T09:30:00+00:00", note: "Gate code" }, VETS);
    api.patch.mockResolvedValue({ data: { group_visit: group({ version: 5 }), changed: true } });
    await openForm();
    fill("deadline", "");
    fill("note", "");
    save();
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1",
      { signup_deadline: null, note: null, expected_version: 4 }));
  });

  test.each([
    ["open", "Saved. The provider you asked before still has the request. Send again to withdraw it and ask the new provider."],
    ["declined", "Saved. Send again to ask the new provider."],
  ])("another provider on a visit whose request is %s says what sending again does", async (status, words) => {
    withProviders({ status: "sent", request: { id: "pvr_1", status } }, VETS);
    api.patch.mockResolvedValue({ data: { group_visit: group({ status: "sent", resend_needed: true, version: 5 }), changed: true } });
    await openForm();
    await screen.findAllByRole("option", { name: "Hill Vets" });
    fill("provider", "vet-2");
    save();
    expect(await screen.findByRole("status")).toHaveTextContent(words);
    expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1", { provider_user_id: "vet-2", expected_version: 4 });
  });

  test("a new place never says the provider gets it, even while another change waits to be sent", async () => {
    withProviders({ status: "sent", resend_needed: true, request: { id: "pvr_1", status: "open" } }, VETS);
    api.patch.mockResolvedValue({ data: { group_visit: group({ status: "sent", resend_needed: true, version: 5 }), changed: true } });
    await openForm();
    fill("location", "Barn aisle");
    save();
    expect(await screen.findByRole("status")).toHaveTextContent(/^Saved\.$/);
  });

  test.each([
    ["is no longer in the directory", [VETS[1]], "The provider on this visit (not in the directory)"],
    ["can't be looked up", null, "The provider on this visit"],
  ])("a provider who %s stays on the visit", async (_name, items, option) => {
    withProviders({}, items);
    api.patch.mockResolvedValue({ data: { group_visit: group({ version: 5 }), changed: true } });
    await openForm();
    expect(await screen.findByRole("option", { name: option })).toBeInTheDocument();
    expect(screen.getByTestId("group-visit-reschedule-provider")).toHaveValue("vet-1");
    fill("location", "Barn aisle");
    save();
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1", { location: "Barn aisle", expected_version: 4 }));
  });

  test("another manager's new place closes the form, so it is never overwritten unseen", async () => {
    const reads = reloadsTo({ version: 5, location: "Barn aisle" });
    await openForm();
    fill("service", "Autumn vaccinations");
    untick();
    await waitFor(() => expect(reads()).toBe(2));
    expect(await screen.findByTestId("group-visit-moved-note")).toHaveTextContent("The visit is no longer as it was when the form opened.");
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
    expect(api.patch).not.toHaveBeenCalled();
  });

  test("an exact time opens at that time on the reader's clock", async () => {
    const at = new Date(2026, 10, 20, 14, 30).toISOString();
    detail({ timing: { mode: "exact", at } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByTestId("group-visit-reschedule-mode")).toHaveValue("exact");
    expect(screen.getByLabelText("At")).toHaveValue("2026-11-20T14:30");
  });

  // A save refused because another manager changed the visit closes the form: saving it again would replace a time
  // this page never showed. Opened again, it starts from the time just read, and saves against the new version.
  test("a move refused because the visit changed meanwhile closes the form, and it reopens at the new time", async () => {
    let reads = 0;
    api.get.mockImplementation((url) => {
      if (url === "/horses" || url.endsWith("/providers")) return Promise.resolve({ data: [] });
      reads += 1;
      return Promise.resolve({ data: reads === 1 ? group() : group({ timing: { mode: "day", day: "2026-11-25" }, version: 5 }) });
    });
    api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "group_visit_changed", message: "The group visit changed meanwhile; reload it." } } } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    expect(await screen.findByRole("alert"))
      .toHaveTextContent("The visit was changed meanwhile. The page now shows its latest details; make your change again.");
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
    await waitFor(() => expect(reads).toBe(2));
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByTestId("group-visit-reschedule-day")).toHaveValue("2026-11-25");
    api.patch.mockResolvedValueOnce({ data: { group_visit: group({ version: 6 }), changed: true } });
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    await waitFor(() => expect(api.patch).toHaveBeenLastCalledWith("/care/group-visits/cgv_1",
      { timing: { mode: "day", day: "2026-11-27" }, expected_version: 5 }));
  });

  test("any other refused move shows the server's words and keeps the chosen time to correct", async () => {
    detail({ status: "sent", request: { id: "pvr_1", status: "open" } });
    api.patch.mockRejectedValue({ response: { status: 422, data: { detail: { code: "group_visit_invalid",
      message: "timing.window_end must be after timing.window_start" } } } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-mode"), { target: { value: "window" } });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-27T15:00" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-11-27T13:00" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    expect(await screen.findByRole("alert")).toHaveTextContent("timing.window_end must be after timing.window_start");
    expect(screen.getByLabelText("From")).toHaveValue("2026-11-27T15:00");
  });

  // Another action on the page while the form is open reloads it with a newer version. The move is never checked
  // against a version whose time the form has not shown.
  const reloadsTo = (later) => {
    let reads = 0;
    api.get.mockImplementation((url) => {
      if (url === "/horses" || url.endsWith("/providers")) return Promise.resolve({ data: [] });
      reads += 1;
      const roster = [{ horse_id: "h1", checked: true }];
      return Promise.resolve({ data: reads === 1 ? group({ roster }) : group({ roster, ...later }) });
    });
    api.put.mockResolvedValue({ data: { group_visit: group() } });
    return () => reads;
  };
  const untick = () => fireEvent.click(within(screen.getByTestId("group-visit-horse-h1")).getByRole("checkbox"));

  test("a reload with the same time keeps the form and checks the move against the newer version", async () => {
    const reads = reloadsTo({ version: 5 });
    api.patch.mockResolvedValue({ data: { group_visit: group({ version: 6 }), changed: true } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    untick();
    await waitFor(() => expect(reads()).toBe(2));
    expect(screen.getByTestId("group-visit-reschedule-day")).toHaveValue("2026-11-27");
    await waitFor(() => expect(screen.getByTestId("group-visit-reschedule-save")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/care/group-visits/cgv_1",
      { timing: { mode: "day", day: "2026-11-27" }, expected_version: 5 }));
  });

  test("a reload that brings another time closes the form, and it reopens at that time", async () => {
    const reads = reloadsTo({ version: 5, timing: { mode: "day", day: "2026-11-25" } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    untick();
    await waitFor(() => expect(reads()).toBe(2));
    expect(await screen.findByTestId("group-visit-moved-note"))
      .toHaveTextContent("The visit is no longer as it was when the form opened. Open the form again to start from what it says now.");
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByTestId("group-visit-reschedule-day")).toHaveValue("2026-11-25");
    expect(screen.queryByTestId("group-visit-moved-note")).toBeNull();
    expect(api.patch).not.toHaveBeenCalled();
  });

  test("the closed-form note keeps its own line beside another action's result", async () => {
    let reads = 0;
    api.get.mockImplementation((url) => {
      if (url === "/horses" || url.endsWith("/providers")) return Promise.resolve({ data: [] });
      reads += 1;
      const roster = [{ horse_id: "h1", checked: true }];
      return Promise.resolve({ data: reads === 1 ? group({ roster })
        : group({ roster, version: 5, timing: { mode: "day", day: "2026-11-25" }, signup_opened_at: "2026-11-10T09:00:00+00:00" }) });
    });
    api.post.mockResolvedValue({ data: { group_visit: group(), told: 2 } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.click(screen.getByTestId("group-visit-open-signup"));
    expect(await screen.findByTestId("group-visit-moved-note")).toBeInTheDocument();
    expect(screen.getByText("Told 2 people on the owner side.")).toBeInTheDocument();
  });

  // Reopened at once after a refusal, before the reload answers: the form opens on the old time and version, then
  // closes when the reload brings the new time. A save before that would carry the old version and be refused.
  test("a form reopened before the reload answers closes when the new time arrives", async () => {
    let reads = 0;
    let release;
    api.get.mockImplementation((url) => {
      if (url === "/horses" || url.endsWith("/providers")) return Promise.resolve({ data: [] });
      reads += 1;
      if (reads === 1) return Promise.resolve({ data: group() });
      return new Promise((resolve) => { release = () => resolve({ data: group({ version: 5, timing: { mode: "day", day: "2026-11-25" } }) }); });
    });
    api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "group_visit_changed", message: "The group visit changed meanwhile; reload it." } } } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    await screen.findByRole("alert");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByTestId("group-visit-reschedule-day")).toHaveValue("2026-11-20");
    await act(async () => { release(); });
    await waitFor(() => expect(screen.queryByTestId("group-visit-reschedule")).toBeNull());
    expect(screen.getByTestId("group-visit-moved-note")).toBeInTheDocument();
    expect(api.patch).toHaveBeenCalledTimes(1);
  });

  test("a move refused because the provider planned the visit meanwhile leaves the provider's line and no form", async () => {
    let reads = 0;
    const planned = { status: "sent", request: { id: "pvr_1", status: "accepted", visit_id: "pv_1" },
      visit: { id: "pv_1", state: "planned", timing: { mode: "day", day: "2026-11-20" } } };
    api.get.mockImplementation((url) => {
      if (url === "/horses" || url.endsWith("/providers")) return Promise.resolve({ data: [] });
      reads += 1;
      return Promise.resolve({ data: reads === 1 ? group({ status: "sent", request: { id: "pvr_1", status: "open" } }) : group(planned) });
    });
    api.patch.mockRejectedValue({ response: { status: 409, data: { detail: { code: "group_visit_planned", message: "The provider has planned this visit; changes are the provider's now." } } } });
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    fireEvent.change(screen.getByTestId("group-visit-reschedule-day"), { target: { value: "2026-11-27" } });
    fireEvent.click(screen.getByTestId("group-visit-reschedule-save"));
    expect(await screen.findByRole("alert")).toHaveTextContent("changes are the provider's now");
    expect(await screen.findByTestId("group-visit-move-provider")).toBeInTheDocument();
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
    expect(screen.queryByTestId("group-visit-reschedule-open")).toBeNull();
  });

  test.each([["declined"], ["expired"], ["withdrawn"]])("a %s request can still be moved before it is sent again", async (status) => {
    detail({ status: "sent", request: { id: "pvr_1", status } });
    renderAt("/care/group-visits/cgv_1");
    expect(await screen.findByTestId("group-visit-reschedule-open")).toBeInTheDocument();
    expect(screen.queryByTestId("group-visit-move-provider")).toBeNull();
  });

  test("keeping the current time closes the form and saves nothing", async () => {
    detail();
    renderAt("/care/group-visits/cgv_1");
    fireEvent.click(await screen.findByTestId("group-visit-reschedule-open"));
    expect(screen.getByRole("form", { name: "Change Visit" })).toBeInTheDocument();
    expect(screen.getByTestId("group-visit-reschedule-save")).toHaveTextContent(/^Save Changes$/);
    fireEvent.click(screen.getByRole("button", { name: "Keep as Is" }));
    expect(screen.getByTestId("group-visit-reschedule-open")).toHaveTextContent(/^Change Visit$/);
    expect(screen.queryByTestId("group-visit-reschedule")).toBeNull();
    expect(api.patch).not.toHaveBeenCalled();
  });

  test.each([
    ["planned", "The provider has planned this visit. Any change to it is now the provider's to make."],
    ["missed", "The provider has planned this visit. Any change to it is now the provider's to make."],
    // Providers moves no visit with a result recorded, so the page says only that results are in.
    ["unresolved", "The provider has recorded results for this visit."],
    ["completed", "The provider has recorded results for this visit."],
  ])("a visit the provider planned (now %s) offers no move here, and the page says where it stands", async (state, words) => {
    detail({ status: "sent", request: { id: "pvr_1", status: "accepted", visit_id: "pv_1" },
      visit: { id: "pv_1", state, timing: { mode: "day", day: "2026-11-20" } } });
    renderAt("/care/group-visits/cgv_1");
    expect(await screen.findByTestId("group-visit-move-provider")).toHaveTextContent(words);
    expect(screen.queryByTestId("group-visit-reschedule-open")).toBeNull();
  });

  // Providers refuses any change to a cancelled visit, and a visit this page can't read may be cancelled: neither is
  // said to be the provider's to change.
  test.each([
    ["the provider cancelled", { id: "pv_1", state: "cancelled", timing: { mode: "day", day: "2026-11-20" } }],
    ["the visit can't be read", null],
  ])("a planned visit that %s offers no move and names no provider step", async (_name, visit) => {
    detail({ status: "sent", request: { id: "pvr_1", status: "accepted", visit_id: "pv_1" }, visit });
    renderAt("/care/group-visits/cgv_1");
    await screen.findByTestId("group-visit-page");
    expect(screen.queryByTestId("group-visit-reschedule-open")).toBeNull();
    expect(screen.queryByTestId("group-visit-move-provider")).toBeNull();
  });

  test("a cancelled visit offers no move and names no provider step", async () => {
    detail({ status: "cancelled" });
    renderAt("/care/group-visits/cgv_1");
    await screen.findByTestId("group-visit-page");
    expect(screen.queryByTestId("group-visit-reschedule-open")).toBeNull();
    expect(screen.queryByTestId("group-visit-move-provider")).toBeNull();
  });

  test("where the server has no group visits, the page offers no move", async () => {
    api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Not Found" } } });
    renderAt("/care/group-visits/cgv_1");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByTestId("group-visit-reschedule-open")).toBeNull();
  });
});
