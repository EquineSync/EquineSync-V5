// G-078 (CARE-WF-006, CARE-BR-008): the person who asked for help sees their request again after the page reloads, under
// Your Requests (GET /care-help/requests/mine), each line only once its action is recorded; Need Help off still lets
// them read and close it. Management are never told to contact their manager.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import CareNeedHelp from "./CareNeedHelp";
import { api } from "../lib/api";
import { LEAD_REFUSAL as LEAD_WORDS, resetCareHelpAvailable } from "../lib/careHelp";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDateTime: (v) => `at ${v}` }));

const MINE = "/care-help/requests/mine";
const STAFF_REFUSAL = { response: { status: 403, data: { detail: LEAD_WORDS } } };
const HORSES = [{ id: "h1", name: "Comet" }];
const MORGAN = { user_id: "m1", name: "Morgan Lee", role: "barn_manager" };
const settings = (on = true) => ({ barn_id: "b1", need_help_enabled: on, recipient_user_ids: ["m1"], recipients: [MORGAN],
  missing_configuration: [] });
const record = (extra = {}) => ({ id: "help_1", barn_id: "b1", horse_id: "h1", task_id: null, urgency: "routine",
  message: "Comet is cast in his stall", requested_by: { user_id: "g1", name: "Gale Groom", role: "groom" },
  requested_at: "2026-12-24T08:00:00+00:00", recipients: [MORGAN], state: "sent", acknowledged_at: null,
  acknowledged_by: null, delivery_attempts: [], responsibility: null, closure: null, ...extra });
const answer = (extra = {}, more = {}) => ({ record: record(extra), replayed: false, ...more });
const SEEN = { state: "acknowledged", acknowledged_at: "2026-12-24T08:02:00+00:00", acknowledged_by: MORGAN };
const TAKEN = { responsibility: { by: MORGAN, at: "2026-12-24T08:03:00+00:00" } };
const CLOSED = { closure: { kind: "resolved", outcome: "Got him up", by: MORGAN, at: "2026-12-24T08:10:00+00:00" } };
const person = (role, id) => ({ id, role, barn_id: "b1" });

// settings: what each read of /care-help/settings answers, in turn (the last repeats); mine: each read of Your Requests.
function serve({ settingsReads = [STAFF_REFUSAL], mine = [[]] } = {}) {
  let s = 0;
  let m = 0;
  api.get.mockImplementation((url) => {
    if (url === "/care-help/settings") {
      const next = settingsReads[Math.min(s++, settingsReads.length - 1)];
      if (next === "pending") return new Promise(() => {});
      return next?.response ? Promise.reject(next) : Promise.resolve({ data: next });
    }
    if (url === "/horses") return Promise.resolve({ data: HORSES });
    if (url === MINE) {
      const next = mine[Math.min(m++, mine.length - 1)];
      return next?.response ? Promise.reject(next) : Promise.resolve({ data: next });
    }
    if (url === "/care-help/requests") return Promise.resolve({ data: [] });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: { items: [] } });
    return Promise.reject(new Error(`unexpected read ${url}`));
  });
}
const yours = () => screen.findByTestId("care-help-mine");
const ask = () => {
  fireEvent.change(screen.getByLabelText("Horse", { selector: "#care-help-horse" }), { target: { value: "h1" } });
  fireEvent.change(screen.getByTestId("care-help-message"), { target: { value: "Comet is cast in his stall" } });
  fireEvent.click(screen.getByTestId("care-help-ask-send"));
};

beforeEach(() => {
  jest.clearAllMocks();
  resetCareHelpAvailable();
  mockUser = person("groom", "g1");
});

describe("Your Requests", () => {
  test("after a reload the person who asked sees their request, as the server recorded it", async () => {
    serve({ mine: [[answer(SEEN)]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await yours();
    expect(await within(box).findByTestId("care-help-answer-state")).toHaveTextContent("Seen by Morgan Lee, at 2026-12-24T08:02:00+00:00.");
    expect(box).toHaveTextContent("Routine · Comet");
    expect(box).toHaveTextContent("Comet is cast in his stall");
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([
    ["sent, nobody has said they have it", {}, "In the inbox of the people named. Nobody has said they have it yet.",
      ["Seen by", "is handling it", "Resolved, by"]],
    ["seen", SEEN, "Seen by Morgan Lee", ["is handling it", "Resolved, by"]],
    ["taken", { ...SEEN, ...TAKEN }, "Morgan Lee is handling it, since at 2026-12-24T08:03:00+00:00.", ["Resolved, by"]],
    ["closed", { ...SEEN, ...TAKEN, ...CLOSED }, "Resolved, by Morgan Lee, at 2026-12-24T08:10:00+00:00: Got him up", []],
  ])("each line shows only once its action is recorded: %s", async (_name, extra, shows, notYet) => {
    serve({ mine: [[answer(extra)]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await yours();
    await within(box).findByTestId("care-help-answer");
    expect(box).toHaveTextContent(shows);
    for (const words of notYet) expect(box).not.toHaveTextContent(words);
    for (const never of ["delivered", "read by", "on the way"]) expect(box).not.toHaveTextContent(never);
    if (extra.closure) expect(within(box).queryByTestId("care-help-answer-close")).toBeNull();
    else expect(within(box).getByTestId("care-help-answer-close")).toBeInTheDocument();
  });

  test("an urgent request nobody has taken says who to call or find, with the barn's number", async () => {
    serve({ mine: [[answer({ urgency: "urgent" }, { call_now: [MORGAN], call_now_number: { display: "555 0100", tel: "5550100" } })]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const call = await within(await yours()).findByTestId("care-help-call-now");
    expect(call).toHaveTextContent("Nobody has taken this yet. Call or find: Morgan Lee.");
    expect(within(call).getByTestId("care-help-call-number")).toHaveAttribute("href", "tel:5550100");
  });

  test("Check Again reads again, so a request seen since shows as seen", async () => {
    serve({ mine: [[answer()], [answer(SEEN)]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await yours();
    expect(await within(box).findByTestId("care-help-answer-state")).toHaveTextContent("Nobody has said they have it yet.");
    fireEvent.click(within(box).getByTestId("care-help-mine-again"));
    await waitFor(() => expect(within(box).getByTestId("care-help-answer-state")).toHaveTextContent("Seen by Morgan Lee"));
  });

  test("a request just asked shows there at once, and the next read's answer replaces it", async () => {
    serve({ mine: [[], [answer(SEEN)]] });
    api.post.mockResolvedValue({ data: answer() });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await yours();
    expect(await within(box).findByTestId("care-help-mine-empty")).toHaveTextContent("No open help requests from you.");
    await screen.findAllByRole("option", { name: "Comet" });
    ask();
    await waitFor(() => expect(within(box).getByTestId("care-help-answer-state")).toHaveTextContent("Seen by Morgan Lee"));
    expect(within(box).getAllByTestId("care-help-answer")).toHaveLength(1);
  });

  test("a read started before a request was asked doesn't hide it when it answers last", async () => {
    serve({ mine: [[answer(SEEN)]] });
    const served = api.get.getMockImplementation();
    let release;
    const first = new Promise((resolve) => { release = resolve; });
    let reads = 0;
    api.get.mockImplementation((url) => (url === MINE && reads++ === 0 ? first : served(url)));
    api.post.mockResolvedValue({ data: answer() });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await yours();
    await screen.findAllByRole("option", { name: "Comet" });
    ask();
    await waitFor(() => expect(within(box).getByTestId("care-help-answer-state")).toHaveTextContent("Seen by Morgan Lee"));
    await act(async () => { release({ data: [] }); await first; });
    expect(within(box).getByTestId("care-help-answer-state")).toHaveTextContent("Seen by Morgan Lee");
    expect(within(box).queryByTestId("care-help-mine-empty")).toBeNull();
  });

  test("the person who asked closes it there after a reload", async () => {
    serve({ mine: [[answer()], [answer(CLOSED)]] });
    api.post.mockResolvedValue({ data: answer(CLOSED) });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const close = await within(await yours()).findByTestId("care-help-answer-close");
    expect(await yours()).toHaveTextContent("Close it here when it is over. It stays in Your Requests until a day after it is closed.");
    fireEvent.change(within(close).getByLabelText("What happened"), { target: { value: "Got him up" } });
    fireEvent.click(within(close).getByRole("button", { name: "Close the request" }));
    expect(await screen.findByTestId("care-help-answer-closure")).toHaveTextContent("Resolved, by Morgan Lee");
    expect(api.post).toHaveBeenCalledWith("/care-help/requests/help_1/close", { kind: "resolved", outcome: "Got him up" });
  });

  test("with Need Help off the list still reads and closes, and nothing new can be asked", async () => {
    mockUser = person("barn_manager", "m9");
    serve({ settingsReads: [settings(false)], mine: [[answer()]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-off")).toBeInTheDocument();
    expect(screen.queryByTestId("care-help-ask-send")).toBeNull();
    expect(within(await yours()).getByTestId("care-help-answer-close")).toBeInTheDocument();
  });

  test("a read that fails says so and can be tried again", async () => {
    serve({ mine: [{ response: { status: 502, data: {} } }, [answer(SEEN)]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const box = await yours();
    expect(await within(box).findByTestId("care-help-mine-failed")).toHaveTextContent("Your requests could not be loaded.");
    expect(within(box).queryByTestId("care-help-mine-empty")).toBeNull();
    fireEvent.click(within(box).getByRole("button", { name: "Try Again" }));
    expect(await within(box).findByTestId("care-help-answer-state")).toHaveTextContent("Seen by Morgan Lee");
  });
});

describe("management are never told to contact their manager", () => {
  const noManager = () => expect(document.body.textContent).not.toMatch(/your manager/i);

  test("a request that reached nobody", async () => {
    mockUser = person("barn_manager", "m9");
    serve({ settingsReads: [settings(true)], mine: [[answer({ state: "no_recipient", recipients: [] }, { direct_contact: [] })]] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-direct-contact"))
      .toHaveTextContent("Contact someone who can help directly, then record that contact below.");
    noManager();
  });

  test("a refusal in the server's own words", async () => {
    mockUser = person("admin", "a9");
    serve({ settingsReads: [{ response: { status: 403, data: { detail: "Email not verified" } } }] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-refused")).toHaveTextContent("Email not verified. Contact someone who can help directly.");
    noManager();
  });

  test.each([
    ["with no full stop", "Email not verified"],
    ["with its own full stop", "Email not verified."],
    ["with a full stop and a space", "Email not verified. "],
    ["ending in a question", "Is the email verified?"],
  ])("a refusal %s is followed by exactly one stop", async (_name, detail) => {
    mockUser = person("admin", "a9");
    serve({ settingsReads: [{ response: { status: 403, data: { detail } } }] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    const said = (await screen.findByTestId("care-help-refused")).textContent;
    const words = detail.trim();
    expect(said).toBe(`${/[.!?]$/.test(words) ? words : `${words}.`} Contact someone who can help directly.`);
    expect(said).not.toMatch(/[.!?]\s*\./);
  });

  test("Need Help could not be reached", async () => {
    mockUser = person("barn_owner", "o9");
    serve({ settingsReads: [{ response: { status: 502, data: {} } }] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-unreachable"))
      .toHaveTextContent("Need Help could not be reached. Try again, or contact someone who can help directly.");
    noManager();
  });

  test("a request that did not go through", async () => {
    mockUser = person("barn_manager", "m9");
    serve({ settingsReads: [settings(true)] });
    api.post.mockRejectedValue(new Error("network"));
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findAllByRole("option", { name: "Comet" });
    ask();
    expect(await screen.findByTestId("care-help-ask-error"))
      .toHaveTextContent("That did not go through. Try again, or contact someone who can help directly.");
    noManager();
  });

  test("the ask box's note while the setting could not be read", async () => {
    mockUser = person("barn_manager", "m9");
    serve({ settingsReads: [settings(true), { response: { status: 502, data: {} } }] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-ask-note"))
      .toHaveTextContent("If it is off, your request is refused: contact someone who can help directly, then record that contact below.");
    noManager();
  });

  test("a request refused as off, while the setting is read again", async () => {
    mockUser = person("barn_manager", "m9");
    serve({ settingsReads: [settings(true), settings(true), "pending"] });
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "need_help_off",
      message: "Need Help is off for this barn. Record the exception on the task and contact your manager directly, then record that contact." } } } });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    await screen.findAllByRole("option", { name: "Comet" });
    ask();
    expect(await screen.findByTestId("care-help-ask-error")).toHaveTextContent("Need Help is off for this barn. Record the exception on the task and contact someone who can help directly, then record that contact.");
    noManager();
  });

  test("control: other staff keep their words", async () => {
    serve({ settingsReads: [{ response: { status: 502, data: {} } }] });
    render(<MemoryRouter><CareNeedHelp /></MemoryRouter>);
    expect(await screen.findByTestId("care-help-unreachable"))
      .toHaveTextContent("Need Help could not be reached. Try again, or contact your manager directly.");
  });
});
