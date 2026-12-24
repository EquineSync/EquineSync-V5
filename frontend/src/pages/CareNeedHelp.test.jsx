import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import CareNeedHelp from "./CareNeedHelp";
import { api } from "../lib/api";
import { careHelpAvailable, careHelpKnownAbsent, LEAD_REFUSAL as LEAD_WORDS, resetCareHelpAvailable } from "../lib/careHelp";
import { CARE_HELP_ITEM, withCareHelp } from "../components/useSidebarNavigation";

// FF-09-R006 / FF-41-R003: Need help (core/care_help.py). Off unless CARE_NEED_HELP_ENABLED mounts its routes; then
// off per barn until management turns it on. Every state shown is the server's.
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDateTime: (v) => `at ${v}` }));

const LEAD_REFUSAL = { response: { status: 403, data: { detail: "Barn management or a trainer reviews Need help" } } };
const NOT_HERE = { response: { status: 404, data: { detail: "Not Found" } } };
const HORSES = [{ id: "h1", name: "Comet" }, { id: "h2", name: "Bramble" }, { id: "h3", name: "Comet (old profile)", merged: true }];
const settings = (extra = {}) => ({ barn_id: "b1", need_help_enabled: true, recipient_user_ids: ["m1"],
  recipients: [{ user_id: "m1", name: "Morgan Lee", role: "barn_manager" }], missing_configuration: [], ...extra });
const request = (extra = {}) => ({ id: "help_1", barn_id: "b1", horse_id: "h1", task_id: null, urgency: "routine",
  message: "Comet is cast in his stall", requested_by: { user_id: "g1", name: "Gale Groom", role: "groom" },
  requested_at: "2026-12-09T08:00:00+00:00", recipients: [{ user_id: "m1", name: "Morgan Lee", role: "barn_manager" }],
  state: "sent", acknowledged_at: null, acknowledged_by: null,
  delivery_attempts: [{ user_id: "m1", channel: "in_app", at: "2026-12-09T08:00:01+00:00", result: "written" }],
  responsibility: null, closure: null, ...extra });

function serve({ probe = "lead", list = [], staff = [], conf = settings() } = {}) {
  api.get.mockImplementation((url) => {
    if (url === "/care-help/settings") {
      if (probe === "off") return Promise.reject(NOT_HERE);
      if (probe === "down") return Promise.reject({ response: { status: 502, data: {} } });
      if (probe === "staff") return Promise.reject(LEAD_REFUSAL);
      return Promise.resolve({ data: conf });
    }
    if (url === "/horses") return Promise.resolve({ data: HORSES });
    if (url === "/care-help/requests") return Promise.resolve({ data: list });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: { items: staff } });
    return Promise.reject(new Error(`unexpected read ${url}`));
  });
}
const show = async () => {
  render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
  await waitFor(() => expect(screen.queryByText("Loading…", { selector: "[data-testid=care-help-page] > p" })).toBeNull());
};
const person = (role, id = `${role}-1`) => ({ id, role, barn_id: "b1" });

beforeEach(() => {
  jest.clearAllMocks();
  resetCareHelpAvailable();
});

describe("where the switch is off nothing new shows", () => {
  test("the page says Need help is not available and offers nothing", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "off" });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-unavailable")).toHaveTextContent("Need Help is not available here.");
    expect(screen.queryByTestId("care-help-ask")).toBeNull();
    expect(screen.queryByTestId("care-help-contact")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("the menu entry appears only where the server has Need help, for barn staff, once", () => {
    const sections = [{ label: "Daily Work", items: [] }, { label: "My Horse", items: [] }];
    expect(withCareHelp(sections, false, "groom")).toBe(sections);
    expect(withCareHelp(sections, true, "horse_owner")).toBe(sections);
    expect(withCareHelp(sections, true, "veterinarian")).toBe(sections);
    const shown = withCareHelp(sections, true, "groom");
    expect(shown[0].items).toEqual([CARE_HELP_ITEM]);
    expect(CARE_HELP_ITEM).toMatchObject({ to: "/care/help", label: "Need Help" });
    expect(withCareHelp(shown, true, "groom")[0].items).toHaveLength(1);
  });
});

describe("the probe", () => {
  test.each([
    ["the settings a lead reads", { data: { need_help_enabled: false } }, true],
    ["the refusal other barn staff get while the routes are mounted", LEAD_REFUSAL, true],
    ["the same refusal from a server that says Need Help",
      { response: { status: 403, data: { detail: "Barn management or a trainer reviews Need Help" } } }, true],
    ["a 403 in other words", { response: { status: 403, data: { detail: "Need Help is for barn staff" } } }, false],
    ["the same words without a 403",
      { response: { status: 409, data: { detail: "Barn management or a trainer reviews Need help" } } }, false],
    ["a 403 whose detail is not a sentence", { response: { status: 403, data: { detail: { code: "refused" } } } }, false],
  ])("reads %s: here or not", async (_name, answer, expected) => {
    api.get.mockImplementation(() => (answer.response ? Promise.reject(answer) : Promise.resolve(answer)));
    await expect(careHelpAvailable()).resolves.toBe(expected);
  });

  test("keeps a 'not here' answer and asks again after any other failure or refusal", async () => {
    api.get.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Email not verified" } } });
    await expect(careHelpAvailable()).resolves.toBe(false);
    expect(careHelpKnownAbsent()).toBe(false);
    api.get.mockRejectedValueOnce(NOT_HERE);
    await expect(careHelpAvailable()).resolves.toBe(false);
    expect(careHelpKnownAbsent()).toBe(true);
    await expect(careHelpAvailable()).resolves.toBe(false);
    expect(api.get).toHaveBeenCalledTimes(2);
  });

  test("a probe that could not tell says so, never that Need help does not exist, and can ask again", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "down" });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await screen.findByTestId("care-help-unreachable");
    expect(box).toHaveTextContent("Need Help could not be reached. Try again, or contact your manager directly.");
    expect(screen.queryByTestId("care-help-unavailable")).toBeNull();
    expect(screen.queryByTestId("care-help-ask")).toBeNull();
    serve({ probe: "staff" });
    fireEvent.click(within(box).getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("care-help-ask")).toBeInTheDocument();
  });

  test("a refusal for a reason of the server's own shows its words, not that Need help is unreachable", async () => {
    mockUser = person("groom", "g1");
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? Promise.reject({ response: { status: 403, data: { detail: "Email not verified" } } })
      : Promise.resolve({ data: [] })));
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-refused"))
      .toHaveTextContent("Email not verified. Contact your manager directly.");
    expect(screen.queryByTestId("care-help-unreachable")).toBeNull();
  });

  test("the page keeps the probe's answer: a later probe elsewhere does not change what it says", async () => {
    mockUser = person("groom", "g1");
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? Promise.reject({ response: { status: 403, data: { detail: "Email not verified" } } }) : Promise.resolve({ data: [] })));
    const { rerender } = render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-refused")).toHaveTextContent("Email not verified. Contact your manager directly.");
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? Promise.reject({ response: { status: 502, data: {} } }) : Promise.resolve({ data: [] })));
    await act(async () => { await careHelpAvailable(); });   // the menu asks again; the module's copy changes
    rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(screen.getByTestId("care-help-refused")).toHaveTextContent("Email not verified");
    expect(screen.queryByTestId("care-help-unreachable")).toBeNull();
  });

  test("an answer that does not say whether Need help is on is asked again next time", async () => {
    api.get.mockResolvedValueOnce({ data: {} }).mockResolvedValueOnce({ data: settings() });
    await expect(careHelpAvailable()).resolves.toBe(false);
    await expect(careHelpAvailable()).resolves.toBe(true);
    expect(api.get).toHaveBeenCalledTimes(2);
  });

  test("other staff are recognised by the server's own refusal words", () => {
    const fs = require("fs");
    const path = require("path");
    const route = fs.readFileSync(path.join(__dirname, "../../../backend/routes/care_help.py"), "utf8");
    const read = route.split('@router.get("/care-help/settings")')[1].split("\n    @router.")[0];   // the settings read only
    expect(read).toContain(`require_barn_lead(user, "${LEAD_WORDS}")`);
  });
});

describe("staff ask for help", () => {
  const ask = async (urgency = "routine") => {
    fireEvent.change(screen.getByLabelText("Horse", { selector: "#care-help-horse" }), { target: { value: "h1" } });
    fireEvent.change(screen.getByTestId("care-help-urgency"), { target: { value: urgency } });
    fireEvent.change(screen.getByTestId("care-help-message"), { target: { value: "Comet is cast in his stall" } });
    fireEvent.click(screen.getByTestId("care-help-ask-send"));
  };

  test("a groom's request names the horse and says it reached inboxes, not that anyone has it", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    api.post.mockResolvedValue({ data: { record: request(), replayed: false } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    await ask();
    expect(await screen.findByTestId("care-help-answer-state"))
      .toHaveTextContent("In the inbox of the people named. Nobody has said they have it yet.");
    const [url, body] = api.post.mock.calls[0];
    expect(url).toBe("/care-help/requests");
    expect(body).toMatchObject({ horse_id: "h1", urgency: "routine", message: "Comet is cast in his stall" });
    expect(body.operation_id).toMatch(/^help-/);
    expect(screen.queryByTestId("care-help-requests")).toBeNull();   // the list is for barn leads
    expect(screen.queryByTestId("care-help-settings")).toBeNull();
    expect(screen.queryByText("Need Help Settings")).toBeNull();
    // Nothing but the probe reads the settings or the requests for a groom: both are barn leads' reads.
    expect(api.get.mock.calls.filter(([url]) => url === "/care-help/settings")).toHaveLength(1);
    expect(api.get.mock.calls.filter(([url]) => url === "/care-help/requests")).toHaveLength(0);
  });

  test("an urgent request nobody has taken says who to call, and the barn's number when the server gives one", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    api.post.mockResolvedValue({ data: { record: request({ urgency: "urgent" }), replayed: false,
      call_now: [{ user_id: "m1", name: "Morgan Lee" }], call_now_number: { display: "555 0100", tel: "5550100" } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    await ask("urgent");
    const call = await screen.findByTestId("care-help-call-now");
    expect(call).toHaveTextContent("Nobody has taken this yet. Call or find: Morgan Lee.");
    expect(within(call).getByTestId("care-help-call-number")).toHaveAttribute("href", "tel:5550100");
    expect(within(call).getByTestId("care-help-call-number")).toHaveTextContent("Call 555 0100");
  });

  test("merged profiles are never offered, in either form", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    for (const id of ["#care-help-horse", "#care-contact-horse"]) {
      const names = within(screen.getByLabelText("Horse", { selector: id })).getAllByRole("option").map((o) => o.textContent);
      expect(names).toEqual(expect.arrayContaining(["Comet", "Bramble"]));
      expect(names).not.toContain("Comet (old profile)");
    }
  });

  test("a request not confirmed for everyone names whom to contact, without saying nobody has it", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    api.post.mockResolvedValue({ data: { record: request({ state: "delivery_failed" }), replayed: false,
      direct_contact: [{ user_id: "m1", name: "Morgan Lee", role: "barn_manager" }] } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    await ask();
    expect(await screen.findByTestId("care-help-answer-state"))
      .toHaveTextContent("Not confirmed for everyone: at least one inbox notice could not be written.");
    expect(screen.getByTestId("care-help-direct-contact"))
      .toHaveTextContent("Not every inbox notice was confirmed written. Contact them directly: Morgan Lee.");
  });

  test("a request that reached nobody says so and who to contact directly", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    api.post.mockResolvedValue({ data: { record: request({ state: "no_recipient", recipients: [], delivery_attempts: [] }),
      replayed: false, direct_contact: [] } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    await ask();
    expect(await screen.findByTestId("care-help-answer-state"))
      .toHaveTextContent("Not sent: nobody current is set up to receive help requests.");
    expect(screen.getByTestId("care-help-direct-contact"))
      .toHaveTextContent("Contact your manager directly, then record that contact below.");
  });

  test("with Need help off for the barn the server's words show, and the contact can still be recorded", async () => {
    mockUser = person("working_student", "w1");
    serve({ probe: "staff" });
    api.post.mockImplementation((url) => (url === "/care-help/requests"
      ? Promise.reject({ response: { status: 409, data: { detail: { code: "need_help_off",
        message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } })
      : Promise.resolve({ data: { record: { id: "contact_1" }, replayed: false } })));
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    expect(screen.getByTestId("care-help-ask-note")).toHaveTextContent("If it is off, your request is refused");
    await ask();
    expect(await screen.findByTestId("care-help-off")).toHaveTextContent("Need Help is off for this barn. Record the exception");
    expect(screen.queryByTestId("care-help-ask-send")).toBeNull();
    fireEvent.change(screen.getByLabelText("Horse", { selector: "#care-contact-horse" }), { target: { value: "h2" } });
    fireEvent.change(screen.getByTestId("care-contact-method"), { target: { value: "in_person" } });
    fireEvent.change(screen.getByTestId("care-contact-who"), { target: { value: "Morgan" } });
    fireEvent.change(screen.getByTestId("care-contact-when"), { target: { value: "2026-12-09T07:30" } });
    fireEvent.change(screen.getByTestId("care-contact-outcome"), { target: { value: "Morgan came to the barn" } });
    fireEvent.click(screen.getByTestId("care-contact-save"));
    expect(await screen.findByTestId("care-contact-saved")).toHaveTextContent("Recorded.");
    const [url, body] = api.post.mock.calls[1];
    expect(url).toBe("/care-help/contacts");
    expect(body).toMatchObject({ horse_id: "h2", method: "in_person", contacted_name: "Morgan", outcome: "Morgan came to the barn",
      contacted_at: new Date(2026, 11, 9, 7, 30).toISOString() });
  });

  test("a retry of the same details is the same request; changed details are a new one", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    api.post.mockRejectedValueOnce(new Error("network")).mockRejectedValueOnce(new Error("network"));
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    await ask();
    await screen.findByTestId("care-help-ask-error");
    fireEvent.click(screen.getByTestId("care-help-ask-send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
    fireEvent.change(screen.getByTestId("care-help-message"), { target: { value: "Comet is cast, near the door" } });
    api.post.mockResolvedValueOnce({ data: { record: request(), replayed: false } });
    fireEvent.click(screen.getByTestId("care-help-ask-send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
    expect(api.post.mock.calls[2][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
  });

  test("the person who asked can close the request with what happened", async () => {
    mockUser = person("groom", "g1");
    serve({ probe: "staff" });
    api.post.mockImplementation((url) => (url === "/care-help/requests"
      ? Promise.resolve({ data: { record: request(), replayed: false } })
      : Promise.resolve({ data: { record: request({ closure: { kind: "no_longer_needed", outcome: "He got up",
        by: { user_id: "g1", name: "Gale Groom" }, at: "2026-12-09T08:05:00+00:00" } }), replayed: false } })));
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    await ask();
    const close = await screen.findByTestId("care-help-answer-close");
    fireEvent.change(within(close).getByLabelText("How it ended"), { target: { value: "no_longer_needed" } });
    fireEvent.change(within(close).getByLabelText("What happened"), { target: { value: "He got up" } });
    fireEvent.click(within(close).getByRole("button", { name: "Close the request" }));
    expect(await screen.findByText(/No longer needed, by Gale Groom/)).toBeInTheDocument();
    expect(api.post).toHaveBeenLastCalledWith("/care-help/requests/help_1/close", { kind: "no_longer_needed", outcome: "He got up" });
  });
});

describe("a barn lead's form follows the barn's setting", () => {
  test("a manager refused as off reads the setting again, sees it off, and gets the form back once it is turned on", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findByTestId("care-help-ask-send");
    await screen.findAllByRole("option", { name: "Comet" });
    serve({ conf: settings({ need_help_enabled: false }) });   // another manager turned it off meanwhile
    fireEvent.change(screen.getByLabelText("Horse", { selector: "#care-help-horse" }), { target: { value: "h1" } });
    fireEvent.change(screen.getByTestId("care-help-message"), { target: { value: "Comet is cast" } });
    fireEvent.click(screen.getByTestId("care-help-ask-send"));
    expect(await screen.findByTestId("care-help-off")).toHaveTextContent("Turn it on in Need Help Settings below.");
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is off.");
    api.put.mockResolvedValue({ data: settings() });
    fireEvent.click(screen.getByTestId("care-help-settings-on"));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByTestId("care-help-ask-send")).toBeInTheDocument();
    expect(screen.queryByTestId("care-help-off")).toBeNull();
    expect(screen.queryByText(/Record the exception on the task/)).toBeNull();
    expect(screen.getByTestId("care-help-ask-error")).toHaveTextContent("Your last request was not sent. Need Help is on now: send it again.");
  });

  const ask = () => {
    fireEvent.change(screen.getByLabelText("Horse", { selector: "#care-help-horse" }), { target: { value: "h1" } });
    fireEvent.change(screen.getByTestId("care-help-message"), { target: { value: "Comet is cast" } });
    fireEvent.click(screen.getByTestId("care-help-ask-send"));
  };

  test("a refusal whose re-read fails stays, and the settings say they may be out of date", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? Promise.reject({ response: { status: 502, data: {} } })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    expect(await screen.findByTestId("care-help-settings-stale")).toHaveTextContent("could not be read again, so they may be out of date");
    expect(screen.getByTestId("care-help-ask-error")).toHaveTextContent("Need Help is off for this barn. Record the exception on the task");
  });

  test("a settings read that started before a save cannot undo what the save answered", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let land;
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { land = resolve; })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    await waitFor(() => expect(land).toBeDefined());   // the refusal's re-read is on its way
    api.put.mockResolvedValue({ data: settings() });
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    await act(async () => { land({ data: settings({ need_help_enabled: false }) }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.queryByTestId("care-help-off")).toBeNull();
  });

  test("a settings read that started before a save and then fails does not mark the save's answer out of date", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let fail;
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? new Promise((_, reject) => { fail = () => reject({ response: { status: 502, data: {} } }); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    await waitFor(() => expect(fail).toBeDefined());
    api.put.mockResolvedValue({ data: settings() });
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    await act(async () => { fail(); });
    expect(screen.queryByTestId("care-help-settings-stale")).toBeNull();
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
  });

  test("a save that fails while a refusal's re-read is on its way does not throw that read away", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let land;
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { land = resolve; })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    await waitFor(() => expect(land).toBeDefined());
    api.put.mockRejectedValue({ response: { status: 422, data: { detail: "Name at least one current admin, manager or trainer to receive help requests" } } });
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText(/Name at least one current admin/)).toBeInTheDocument();
    await act(async () => { land({ data: settings({ need_help_enabled: false }) }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is off.");
    expect(screen.getByTestId("care-help-off")).toHaveTextContent("Turn it on in Need Help Settings below.");
  });

  test("a re-read that fails while a save is on its way does not throw the save's answer away", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? Promise.reject({ response: { status: 502, data: {} } })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    expect(await screen.findByTestId("care-help-settings-stale")).toBeInTheDocument();
    const lands = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { lands.push(resolve); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    await act(async () => { saved({ data: settings({ recipient_user_ids: ["m1"], recipients: [{ user_id: "m1", name: "Saved Recipient", role: "barn_manager" }] }) }); });
    // The save's own answer shows, before the read it starts answers. A read started after the save failed, so it is
    // still marked as possibly out of date until that new read answers.
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(screen.getByTestId("care-help-settings")).toHaveTextContent("Saved Recipient");
    expect(screen.getByTestId("care-help-settings-stale")).toBeInTheDocument();
    expect(lands).toHaveLength(1);
    await act(async () => { lands[0]({ data: settings() }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.queryByTestId("care-help-settings-stale")).toBeNull();
  });

  test("a read already on its way when a save answers is not shown; if the next read fails the save's answer stays, marked", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    const lands = [];
    const fails = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? new Promise((resolve, reject) => { lands.push(resolve); fails.push(reject); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    await waitFor(() => expect(lands.length).toBe(1));   // the refusal's read, answered by the server before the save
    await act(async () => { saved({ data: settings() }); });
    await waitFor(() => expect(lands.length).toBe(2));
    await act(async () => { lands[0]({ data: settings({ need_help_enabled: false }) }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    await act(async () => { fails[1]({ response: { status: 502, data: {} } }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.getByTestId("care-help-settings-stale")).toBeInTheDocument();
  });

  test("a refusal that arrives after a save started is not retired by that save's answer", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let refuse;
    api.post.mockImplementation(() => new Promise((_, reject) => { refuse = () => reject({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } }); }));
    ask();   // Send is pressed: nothing has been refused yet
    await waitFor(() => expect(refuse).toBeDefined());
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));   // a save starts before the refusal arrives
    await waitFor(() => expect(saved).toBeDefined());
    const lands = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { lands.push(resolve); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    await act(async () => { refuse(); });
    await act(async () => { saved({ data: settings() }); });
    expect(screen.getByTestId("care-help-ask-error")).toHaveTextContent("Need Help is off for this barn. Record the exception");
  });

  test("a save answered after its settings card has gone is read again by the card that replaced it", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    const view = render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findAllByRole("option", { name: "Comet" });
    await screen.findByTestId("care-help-settings-state");
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    mockUser = person("groom", "m1");   // the role changes: the settings card goes
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(screen.queryByTestId("care-help-settings-state")).toBeNull();
    mockUser = person("barn_manager", "m1");   // and comes back, reading the setting again
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    const reads = api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    let reread;
    const base = api.get.getMockImplementation();
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { reread = resolve; }) : base(url)));
    await act(async () => { saved({ data: settings({ need_help_enabled: false }) }); });   // the old card's save answers
    // Its answer is not shown by a card that has gone; the card on the page reads the setting again instead.
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.queryByTestId("care-help-off")).toBeNull();
    expect(api.get.mock.calls.filter(([url]) => url === "/care-help/settings")).toHaveLength(reads + 1);
    expect(screen.queryByText("Saved.")).toBeNull();
    await act(async () => { reread({ data: settings({ need_help_enabled: false }) }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is off.");
    expect(screen.getByTestId("care-help-off")).toBeInTheDocument();
  });

  test("an older read that answers after a newer one failed shows, marked as possibly out of date", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    const view = render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findByTestId("care-help-settings-state");
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    const base = api.get.getMockImplementation();
    const pending = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? new Promise((resolve, reject) => { pending.push({ resolve, reject }); }) : base(url)));
    mockUser = person("groom", "m1");   // the card goes while its save is on its way, and a new one reads
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    mockUser = person("barn_manager", "m1");
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { saved({ data: settings() }); });   // the save answers: the new card reads again
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => { pending[1].reject({ response: { status: 502, data: {} } }); });
    await act(async () => { pending[0].resolve({ data: settings({ need_help_enabled: false }) }); });   // read before the save was written
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is off.");
    expect(screen.getByTestId("care-help-settings-stale")).toBeInTheDocument();
    expect(screen.getByTestId("care-help-off")).toHaveTextContent("This may be out of date: the setting could not be read again.");
  });

  test("a save that gets no answer says it may have been saved and reads the settings again, setting aside reads already on their way", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    await show();
    await screen.findByTestId("care-help-settings-state");
    const base = api.get.getMockImplementation();
    const pending = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? new Promise((resolve, reject) => { pending.push({ resolve, reject }); }) : base(url)));
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    ask();   // a refusal's re-read is on its way when the save starts
    await waitFor(() => expect(pending).toHaveLength(1));
    api.put.mockRejectedValue(Object.assign(new Error("Network Error"), { request: {} }));   // sent, and nothing came back
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("No answer reached this page, so this may or may not have been saved. Check the settings shown here before saving again.")).toBeInTheDocument();
    expect(screen.queryByText("The settings could not be saved. Try again.")).toBeNull();
    expect(pending).toHaveLength(2);
    await act(async () => { pending[0].resolve({ data: settings({ need_help_enabled: false }) }); });   // read before the save landed
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.queryByTestId("care-help-off")).toBeNull();
    await act(async () => { pending[1].resolve({ data: settings({ recipient_user_ids: ["m1"], recipients: [{ user_id: "m1", name: "Saved Recipient", role: "barn_manager" }] }) }); });
    expect(screen.getByTestId("care-help-settings")).toHaveTextContent("Saved Recipient");
    expect(screen.queryByTestId("care-help-settings-stale")).toBeNull();
  });

  test("a save the server answers with an error may have been saved: the settings are read again, and an off view whose read failed says it may be out of date", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ conf: settings({ need_help_enabled: false }) });
    await show();
    expect(await screen.findByTestId("care-help-off")).toHaveTextContent("Turn it on in Need Help Settings below.");
    expect(screen.getByTestId("care-help-off")).not.toHaveTextContent("may be out of date");
    const reads = () => api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    const before = reads();
    const base = api.get.getMockImplementation();
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? Promise.reject({ response: { status: 502, data: {} } }) : base(url)));
    api.put.mockRejectedValue({ response: { status: 500, data: { detail: "Internal Server Error" } } });
    fireEvent.click(screen.getByTestId("care-help-settings-on"));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("The server reported an error, so this may or may not have been saved. Check the settings shown here before saving again.")).toBeInTheDocument();
    expect(reads()).toBe(before + 1);
    expect(await screen.findByTestId("care-help-settings-stale")).toBeInTheDocument();
    expect(screen.getByTestId("care-help-off")).toHaveTextContent("Turn it on in Need Help Settings below. This may be out of date: the setting could not be read again.");
    api.put.mockResolvedValue({ data: settings({ need_help_enabled: false }) });   // a later save is answered: the setting as it stands
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(screen.getByTestId("care-help-off")).toHaveTextContent("Turn it on in Need Help Settings below.");
    expect(screen.getByTestId("care-help-off")).not.toHaveTextContent("may be out of date");
  });

  test("a save stopped before it was sent says it was not saved and reads nothing again", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    await show();
    await screen.findByTestId("care-help-settings-state");
    const reads = () => api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    const before = reads();
    api.put.mockRejectedValue(Object.assign(new Error("The signed-in session changed in another tab. Reload to confirm your access."), { notSent: true }));   // stopped by the api client before it went
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("The settings could not be saved. Try again.")).toBeInTheDocument();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(reads()).toBe(before);
  });

  test("a save whose answer the api client set aside (the session or barn changed meanwhile) may have been saved and is read again", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    await show();
    await screen.findByTestId("care-help-settings-state");
    const reads = () => api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    const before = reads();
    api.put.mockRejectedValue(new Error("The response belongs to an earlier session or barn."));   // lib/api.js: after the request went
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("No answer reached this page, so this may or may not have been saved. Check the settings shown here before saving again.")).toBeInTheDocument();
    expect(reads()).toBe(before + 1);
  });

  test("of several reads on their way, the newest failing marks an older answer, even when an older read fails after it", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    await show();
    await screen.findByTestId("care-help-settings-state");
    const base = api.get.getMockImplementation();
    const pending = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings"
      ? new Promise((resolve, reject) => { pending.push({ resolve, reject }); }) : base(url)));
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    for (const n of [1, 2, 3]) {   // three refusals, each reading the settings again
      ask();
      await waitFor(() => expect(pending).toHaveLength(n));
      await waitFor(() => expect(screen.getByTestId("care-help-ask-send")).toBeEnabled());
    }
    await act(async () => { pending[2].reject({ response: { status: 502, data: {} } }); });   // the newest fails
    await act(async () => { pending[0].reject({ response: { status: 502, data: {} } }); });   // then the oldest
    await act(async () => { pending[1].resolve({ data: settings() }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.getByTestId("care-help-settings-stale")).toBeInTheDocument();
  });

  test("a save that gets no answer after its settings card has gone is read again by the card that replaced it", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    const view = render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findByTestId("care-help-settings-state");
    let lost;
    api.put.mockImplementation(() => new Promise((_, reject) => { lost = reject; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(lost).toBeDefined());
    mockUser = person("groom", "m1");
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    mockUser = person("barn_manager", "m1");
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findByTestId("care-help-settings-state");
    const reads = api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    await act(async () => { lost(Object.assign(new Error("Network Error"), { request: {} })); });
    expect(api.get.mock.calls.filter(([url]) => url === "/care-help/settings")).toHaveLength(reads + 1);
  });

  // The role changes while a settings card's first read is on its way, and a new card reads again.
  async function cardGoesWithItsReadPending() {
    mockUser = person("barn_manager", "m1");
    serve();
    const base = api.get.getMockImplementation();
    const pending = [];
    let probed = false;   // the page's own check that Need Help is here is answered; the cards' reads are held
    api.get.mockImplementation((url) => {
      if (url !== "/care-help/settings") return base(url);
      if (!probed) { probed = true; return base(url); }
      return new Promise((resolve, reject) => { pending.push({ resolve, reject }); });
    });
    const view = render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findAllByRole("option", { name: "Comet" });
    await waitFor(() => expect(pending).toHaveLength(1));
    mockUser = person("groom", "m1");
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    mockUser = person("barn_manager", "m1");
    view.rerender(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await waitFor(() => expect(pending).toHaveLength(2));
    return pending;
  }

  test("a read from a settings card that has gone is not shown, though it answers after the new card's", async () => {
    const [old, current] = await cardGoesWithItsReadPending();
    await act(async () => { current.resolve({ data: settings() }); });
    expect(await screen.findByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    await act(async () => { old.resolve({ data: settings({ need_help_enabled: false }) }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.queryByTestId("care-help-off")).toBeNull();
  });

  test("a failed read from a settings card that has gone does not end the check for the new card's answer", async () => {
    const [old, current] = await cardGoesWithItsReadPending();
    expect(screen.getByText("Checking whether Need Help is on for this barn…")).toBeInTheDocument();
    await act(async () => { old.reject({ response: { status: 502, data: {} } }); });
    expect(screen.getByText("Checking whether Need Help is on for this barn…")).toBeInTheDocument();
    await act(async () => { current.resolve({ data: settings({ need_help_enabled: false }) }); });
    expect(screen.getByTestId("care-help-off")).toBeInTheDocument();
  });

  test("a save answered after a newer read reads again, so what shows is from after the save", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    let setting = settings({ need_help_enabled: false });   // the server read before the save landed
    api.get.mockImplementation((url) => Promise.resolve({ data: url === "/care-help/settings" ? setting : url === "/horses" ? HORSES : [] }));
    ask();
    await waitFor(() => expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is off."));
    const reads = () => api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    const before = reads();
    setting = settings();
    await act(async () => { saved({ data: settings() }); });
    await waitFor(() => expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on."));
    expect(reads()).toBe(before + 1);
    expect(screen.getByText("Saved.")).toBeInTheDocument();
  });

  test("a read that started after a save and answers after it is read again, so it cannot undo the save", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    const lands = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { lands.push(resolve); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    await waitFor(() => expect(lands.length).toBe(1));   // the refusal's read, which the server answers before the save lands
    await act(async () => { saved({ data: settings() }); });
    await waitFor(() => expect(lands.length).toBe(2));   // the save reads again
    await act(async () => { lands[0]({ data: settings({ need_help_enabled: false }) }); });
    await act(async () => { lands[1]({ data: settings() }); });
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(screen.queryByTestId("care-help-off")).toBeNull();
  });

  test("an \"on\" answer to a save sent before a refusal does not retire the refusal", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    let saved;
    api.put.mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(saved).toBeDefined());
    const lands = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { lands.push(resolve); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    ask();
    await waitFor(() => expect(lands.length).toBe(1));
    await act(async () => { saved({ data: settings() }); });
    expect(screen.getByTestId("care-help-ask-error")).toHaveTextContent("Need Help is off for this barn. Record the exception");
    await act(async () => { lands.forEach((land) => land({ data: settings() })); });   // reads started after the refusal say on
    expect(screen.getByTestId("care-help-ask-error")).toHaveTextContent("Your last request was not sent. Need Help is on now: send it again.");
  });

  test("a refusal is weighed against the setting read when it arrives, not when Send was pressed", async () => {
    mockUser = person("barn_manager", "m1");
    serve();
    await show();
    await screen.findAllByRole("option", { name: "Comet" });
    const lands = [];
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? new Promise((resolve) => { lands.push(resolve); })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    let refuse;
    api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } })
      .mockImplementationOnce(() => new Promise((_, reject) => { refuse = () => reject({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } }); }));
    ask();
    await waitFor(() => expect(lands.length).toBe(1));   // the first refusal's re-read is on its way
    ask();
    await waitFor(() => expect(refuse).toBeDefined());
    await act(async () => {   // that read says on, and then the second request is refused as off, in one go
      lands[0]({ data: settings() });
      await Promise.resolve();
      refuse();
    });
    expect(screen.getByTestId("care-help-ask-error")).toHaveTextContent("Need Help is off for this barn. Record the exception");
  });

  test("a settings answer that does not say whether Need help is on is not shown as off", async () => {
    mockUser = person("trainer", "t1");
    let probed = false;
    api.get.mockImplementation((url) => {
      if (url === "/care-help/settings" && !probed) { probed = true; return Promise.resolve({ data: settings() }); }
      if (url === "/care-help/settings") return Promise.resolve({ data: { barn_id: "b1" } });
      return Promise.resolve({ data: url === "/horses" ? HORSES : [] });
    });
    await show();
    expect(await screen.findByText("Need Help settings could not be loaded.")).toBeInTheDocument();
    expect(screen.queryByTestId("care-help-off")).toBeNull();
    expect(screen.getByTestId("care-help-ask-note")).toBeInTheDocument();
  });

  test("while a lead's setting is read the form waits; if the read fails the form shows with the note", async () => {
    mockUser = person("trainer", "t1");
    let probed = false;
    let fail;
    api.get.mockImplementation((url) => {
      if (url === "/care-help/settings" && !probed) { probed = true; return Promise.resolve({ data: settings() }); }   // the probe
      if (url === "/care-help/settings") return new Promise((_, reject) => { fail = () => reject({ response: { status: 502, data: {} } }); });
      if (url === "/horses") return Promise.resolve({ data: HORSES });
      return Promise.resolve({ data: [] });
    });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);   // not show(): the settings section is still loading on purpose
    expect(await screen.findByText("Checking whether Need Help is on for this barn…")).toBeInTheDocument();
    expect(screen.queryByTestId("care-help-ask-send")).toBeNull();
    await waitFor(() => expect(fail).toBeDefined());
    await act(async () => { fail(); });
    expect(await screen.findByTestId("care-help-ask-note")).toHaveTextContent("If it is off, your request is refused");
    expect(screen.getByTestId("care-help-ask-send")).toBeInTheDocument();
  });

  test("a saved setting is the server's answer, even if reading it again would fail", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ conf: settings({ need_help_enabled: false }) });
    await show();
    await screen.findByTestId("care-help-off");
    api.get.mockImplementation((url) => (url === "/care-help/settings" ? Promise.reject({ response: { status: 502, data: {} } })
      : Promise.resolve({ data: url === "/horses" ? HORSES : [] })));
    api.put.mockResolvedValue({ data: settings() });
    const reads = () => api.get.mock.calls.filter(([url]) => url === "/care-help/settings").length;
    const before = reads();
    fireEvent.click(screen.getByTestId("care-help-settings-on"));
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByTestId("care-help-ask-send")).toBeInTheDocument();
    expect(screen.getByTestId("care-help-settings-state")).toHaveTextContent("Need Help is on.");
    expect(reads()).toBe(before);   // the save's own answer, not a second read
    expect(screen.queryByTestId("care-help-settings-stale")).toBeNull();
  });
});

describe("barn leads follow each request", () => {
  test("each request shows its recipients and delivery attempts; taking one already taken says who has it", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ list: [request()] });
    api.post.mockResolvedValue({ data: { record: request({ responsibility: { by: { user_id: "t1", name: "Tara Trainer" } } }),
      replayed: true, taken_by_someone_else: true } });
    await show();
    const row = await screen.findByTestId("care-help-request-help_1");
    expect(row).toHaveTextContent("Routine · Comet");
    expect(row).toHaveTextContent("Recipients: Morgan Lee");
    expect(row).not.toHaveTextContent("Sent to");
    expect(within(row).getByTestId("care-help-attempts")).toHaveTextContent("Morgan Lee: in the app, written to their inbox, at 2026-12-09T08:00:01+00:00");
    expect(within(row).getByTestId("care-help-request-state")).toHaveTextContent("Nobody has said they have it yet.");
    fireEvent.click(within(row).getByTestId("care-help-take"));
    expect(await within(row).findByText("Tara Trainer is already handling it.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith("/care-help/requests/help_1/take");
  });

  test("a trainer who is not a recipient sees the request with no acknowledge, take or close", async () => {
    mockUser = person("trainer", "t9");
    serve({ list: [request({ state: "acknowledged", acknowledged_at: "2026-12-09T08:02:00+00:00",
      acknowledged_by: { user_id: "m1", name: "Morgan Lee" }, responsibility: { by: { user_id: "m1", name: "Morgan Lee" }, at: "2026-12-09T08:03:00+00:00" } })] });
    await show();
    const row = await screen.findByTestId("care-help-request-help_1");
    expect(within(row).getByTestId("care-help-request-state")).toHaveTextContent("Seen by Morgan Lee, at 2026-12-09T08:02:00+00:00.");
    expect(within(row).getByTestId("care-help-responsibility")).toHaveTextContent("Morgan Lee is handling it");
    expect(within(row).queryByTestId("care-help-acknowledge")).toBeNull();
    expect(within(row).queryByTestId("care-help-take")).toBeNull();
    expect(within(row).queryByTestId("care-help-request-close")).toBeNull();
    expect(screen.queryByTestId("care-help-settings-form")).toBeNull();   // trainers read the settings, management saves
  });

  test("a lead who is not a recipient is offered no acknowledge or take, even on a request nobody has", async () => {
    mockUser = person("barn_owner", "o1");   // barn owners read the list but are never recipients
    serve({ list: [request()] });
    await show();
    const row = await screen.findByTestId("care-help-request-help_1");
    expect(within(row).queryByTestId("care-help-acknowledge")).toBeNull();
    expect(within(row).queryByTestId("care-help-take")).toBeNull();
    expect(within(row).getByTestId("care-help-request-close")).toBeInTheDocument();   // management may close it
  });

  test("'I've seen it' after another recipient saw it first says who did", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ list: [request({ recipients: [{ user_id: "m1", name: "Morgan Lee" }, { user_id: "t1", name: "Tara Trainer" }] })] });
    api.post.mockResolvedValueOnce({ data: { record: request({ state: "acknowledged", acknowledged_at: "2026-12-09T08:01:00+00:00",
      acknowledged_by: { user_id: "t1", name: "Tara Trainer" } }), replayed: true } });
    await show();
    const row = await screen.findByTestId("care-help-request-help_1");
    fireEvent.click(within(row).getByTestId("care-help-acknowledge"));
    expect(await screen.findByText("Already seen by Tara Trainer.")).toBeInTheDocument();
    expect(screen.queryByText("Marked as seen.")).toBeNull();
    expect(api.post).toHaveBeenCalledWith("/care-help/requests/help_1/acknowledge");
  });

  test("'I've seen it' on a request nobody has seen marks it as seen", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ list: [request()] });
    api.post.mockResolvedValueOnce({ data: { record: request({ state: "acknowledged", acknowledged_at: "2026-12-09T08:01:00+00:00",
      acknowledged_by: { user_id: "m1", name: "Morgan Lee" } }), replayed: false } });
    await show();
    fireEvent.click(within(await screen.findByTestId("care-help-request-help_1")).getByTestId("care-help-acknowledge"));
    expect(await screen.findByText("Marked as seen.")).toBeInTheDocument();
  });

  test("a recipient is offered both on a request nobody has seen or taken", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ list: [request()] });
    await show();
    const row = await screen.findByTestId("care-help-request-help_1");
    expect(within(row).getByTestId("care-help-acknowledge")).toBeInTheDocument();
    expect(within(row).getByTestId("care-help-take")).toBeInTheDocument();
  });

  test("barn management may close any open request; a closed one shows how it ended", async () => {
    mockUser = person("barn_owner", "o1");
    serve({ list: [request(), request({ id: "help_2", closure: { kind: "resolved", outcome: "Vet came",
      by: { user_id: "m1", name: "Morgan Lee" }, at: "2026-12-09T09:00:00+00:00" } })] });
    await show();
    expect(await screen.findByTestId("care-help-request-help_1")).toContainElement(screen.getByTestId("care-help-request-close"));
    const closed = screen.getByTestId("care-help-request-help_2");
    expect(within(closed).getByTestId("care-help-closure")).toHaveTextContent("Resolved, by Morgan Lee, at 2026-12-09T09:00:00+00:00: Vet came");
    expect(within(closed).queryByTestId("care-help-request-close")).toBeNull();
  });
});

describe("Need help settings", () => {
  test("management turns it on, names who receives requests, and sees what is missing", async () => {
    mockUser = person("barn_manager", "m1");
    serve({ conf: settings({ need_help_enabled: false, recipient_user_ids: [], recipients: [],
      missing_configuration: ["Some named recipients are no longer current and will not receive requests"] }),
    staff: [{ id: "t1", full_name: "Tara Trainer", role: "trainer" }, { id: "g1", full_name: "Gale Groom", role: "groom" }] });
    api.put.mockResolvedValue({ data: settings() });
    await show();
    expect(await screen.findByTestId("care-help-settings-state")).toHaveTextContent("Need Help is off. Staff can still record a call or conversation.");
    expect(screen.getByTestId("care-help-missing")).toHaveTextContent("Needs attention: Some named recipients are no longer current");
    expect(await screen.findByTestId("care-help-recipient-t1")).toBeInTheDocument();
    expect(screen.queryByTestId("care-help-recipient-g1")).toBeNull();   // grooms are not recipients
    expect(screen.queryByTestId("care-help-settings-phone")).toBeNull();   // the emergency number's switch is off
    // Off for the barn: management is told where to turn it on, and no request can be sent.
    expect(screen.getByTestId("care-help-off")).toHaveTextContent("Need Help is off for this barn. Turn it on in Need Help Settings below.");
    expect(screen.queryByTestId("care-help-ask-send")).toBeNull();
    expect(screen.getByTestId("care-help-contact")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("care-help-settings-on"));
    fireEvent.click(screen.getByTestId("care-help-recipient-t1"));
    serve({ conf: settings({ recipient_user_ids: ["t1"], recipients: [{ user_id: "t1", name: "Tara Trainer", role: "trainer" }] }),
      staff: [{ id: "t1", full_name: "Tara Trainer", role: "trainer" }] });
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(api.put).toHaveBeenCalledWith("/care-help/settings", { need_help_enabled: true, recipient_user_ids: ["t1"] }));
    expect(await screen.findByTestId("care-help-ask-send")).toBeInTheDocument();   // the reread setting opens the form
    expect(screen.queryByTestId("care-help-off")).toBeNull();
  });

  test("a trainer, who reads the setting but cannot change it, is told to contact management while it is off", async () => {
    mockUser = person("trainer", "t1");
    serve({ conf: settings({ need_help_enabled: false }) });
    await show();
    expect(await screen.findByTestId("care-help-off"))
      .toHaveTextContent("Need Help is off for this barn; barn management turns it on. Contact your manager directly, then record that contact below.");
    expect(screen.queryByTestId("care-help-ask-send")).toBeNull();
    expect(screen.queryByTestId("care-help-ask-note")).toBeNull();   // leads know the setting, so no "if it is off" note
  });

  test("no more recipients than the server accepts can be ticked, and a refused save says so in words", async () => {
    mockUser = person("barn_manager", "m1");
    const trainers = Array.from({ length: 11 }, (_, i) => ({ id: `t${i}`, full_name: `Trainer ${i}`, role: "trainer" }));
    serve({ conf: settings({ recipient_user_ids: [], recipients: [] }), staff: trainers });
    api.put.mockRejectedValue({ response: { status: 422, data: { detail: [{ loc: ["body", "recipient_user_ids"], msg: "too long" }] } } });
    await show();
    await screen.findByTestId("care-help-recipient-t10");
    for (let i = 0; i < 10; i += 1) fireEvent.click(screen.getByTestId(`care-help-recipient-t${i}`));
    expect(screen.getByTestId("care-help-recipient-t10")).toBeDisabled();
    expect(screen.getByTestId("care-help-recipient-t0")).toBeEnabled();   // a ticked one can still be unticked
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    expect(await screen.findByText("Some of these details were refused. Check them and try again.")).toBeInTheDocument();
  });

  test("the barn emergency number is offered only where the server includes it, and saved as written", async () => {
    mockUser = person("admin", "a1");
    serve({ conf: settings({ emergency_phone: null }) });
    api.put.mockResolvedValue({ data: settings({ emergency_phone: { display: "555 0100", tel: "5550100" } }) });
    await show();
    fireEvent.change(await screen.findByTestId("care-help-settings-phone"), { target: { value: "555 0100" } });
    fireEvent.click(screen.getByTestId("care-help-settings-save"));
    await waitFor(() => expect(api.put).toHaveBeenCalledWith("/care-help/settings",
      { need_help_enabled: true, recipient_user_ids: ["m1"], emergency_phone: "555 0100" }));
  });
});
