import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() },
}));

const list = "/service-openings";
const board = { id: "board1", label: "Board opening", service: "board", barn_id: "barn1", status: "open", capacity: 1, places_free: 1, places_held: 0 };
const training = { ...board, id: "training1", label: "Training opening", service: "training" };
const first = { id: "z1", opening_id: board.id, state: "waiting", contact_name: "Synthetic Zoe" };
const later = { ...first, id: "a2", contact_name: "Synthetic Ari" };
const offered = { ...first, state: "offered" };
const detailPath = list + "/" + board.id;
const offerPath = detailPath + "/interests/" + first.id + "/offer";
const scope = { _expectedUser: "staff1", _expectedBarn: board.barn_id };

beforeEach(() => {
  mockUser = { id: "staff1", role: "barn_manager", barn_id: board.barn_id };
  api.get.mockReset();
  api.post.mockReset();
});

function showPage({ lost = false, persists = true } = {}) {
  let committed = false;
  api.get.mockImplementation(async url => {
    if (url === list) return { data: { items: [board, training] } };
    if (url !== detailPath) throw new Error("Unexpected detail read");
    return { data: {
      ...board, places_held: committed ? 1 : 0, places_free: committed ? 0 : 1,
      queue: committed ? [later] : [first, later], others: committed ? [offered] : [],
    } };
  });
  api.post.mockImplementation(async url => {
    if (url !== offerPath) throw new Error("Unexpected offer target");
    committed = persists;
    if (lost) throw new Error("Lost response");
    return { data: offered };
  });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
}

async function chooseAndOffer() {
  fireEvent.click(await screen.findByRole("button", { name: "View offers for Board opening" }));
  const panel = within(await screen.findByRole("region", { name: "Offers for Board opening" }));
  expect(await panel.findByRole("button", { name: "Offer place to Synthetic Zoe" })).toBeEnabled();
  expect(panel.queryByRole("button", { name: /offer place to synthetic ari/i })).toBeNull();
  fireEvent.click(panel.getByRole("button", { name: "Offer place to Synthetic Zoe" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(offerPath, {}, scope));
  expect(api.post).toHaveBeenCalledTimes(1);
  return panel;
}

const detailReads = () => api.get.mock.calls.filter(([url]) => url === detailPath).length;

async function refresh(panel) {
  const prior = detailReads();
  fireEvent.click(panel.getByRole("button", { name: "Refresh offers" }));
  await waitFor(() => expect(detailReads()).toBe(prior + 1));
  expect(api.get).toHaveBeenLastCalledWith(detailPath, scope);
}

async function expectHeld(panel) {
  expect(await panel.findByText("Synthetic Zoe · Offered")).toBeInTheDocument();
  expect(panel.getByText("Places held: 1")).toBeInTheDocument();
  expect(panel.getByText("Places free: 0")).toBeInTheDocument();
  expect(panel.queryByRole("button", { name: /offer place to/i })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
}

test("a manager offers the available place to the first waiting contact in server order and reads back the held place", async () => {
  showPage();
  const panel = await chooseAndOffer();
  expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
  await refresh(panel);
  await expectHeld(panel);
});

test("a trainer can open training offers and has no board offer control or board detail read", async () => {
  mockUser.role = "trainer";
  showPage();
  expect(await screen.findByRole("button", { name: "View offers for Training opening" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "View offers for Board opening" })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([list]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([true, false])("a lost offer response requires readback before another offer, persisted = %s", async persists => {
  showPage({ lost: true, persists });
  const panel = await chooseAndOffer();
  expect(await panel.findByRole("alert")).toHaveTextContent(/could not confirm/i);
  expect(detailReads()).toBe(1);
  expect(panel.queryByRole("button", { name: /offer place to|retry/i })).toBeNull();
  await refresh(panel);
  if (persists) await expectHeld(panel);
  else expect(await panel.findByRole("button", { name: "Offer place to Synthetic Zoe" })).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

describe("offer deadlines", () => {
  const localDeadline = "2090-01-16T12:30";
  const instant = new Date(localDeadline).toISOString();

  async function openDeadlineForm() {
    const server = { now: Date.parse(instant) - 60000, offer: null };
    api.post.mockImplementation(async (url, body) => {
      if (url !== offerPath) throw new Error("Unexpected offer target");
      server.offer = { deadline: body.deadline || null };
      return { data: { ...offered, offer: server.offer } };
    });
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [board] } };
      if (url !== detailPath) throw new Error("Unexpected detail read");
      const expired = server.offer?.deadline && server.now >= Date.parse(server.offer.deadline);
      const held = server.offer && !expired ? 1 : 0;
      return { data: {
        ...board, places_held: held, places_free: 1 - held,
        queue: server.offer ? [later] : [first, later],
        others: server.offer ? [{ ...offered, offer: server.offer, state: expired ? "expired" : "offered" }] : [],
      } };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "View offers for Board opening" }));
    const panel = within(screen.getByRole("region", { name: "Offers for Board opening" }));
    const input = await panel.findByLabelText(/offer deadline/i);
    const submit = () => fireEvent.click(panel.getByRole("button", { name: "Offer place to Synthetic Zoe" }));
    return { panel, input, submit, server };
  }

  test("sends a future local deadline with its offset and reads back expiry and the released place without another offer", async () => {
    const { panel, input, submit, server } = await openDeadlineForm();
    fireEvent.change(input, { target: { value: localDeadline } });
    submit();
    expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(offerPath, { deadline: instant }, scope);
    await refresh(panel);
    await expectHeld(panel);
    const date = panel.getByText("Synthetic Zoe · Offered").closest("li").querySelector("time");
    expect(date).toHaveAttribute("datetime", instant);
    expect(date).toHaveTextContent(/\d/);

    server.now = Date.parse(instant);
    await refresh(panel);
    const expired = await panel.findByText("Synthetic Zoe · Expired");
    expect(expired.closest("li").querySelector("time")).toHaveAttribute("datetime", instant);
    expect(panel.getByText("Places held: 0")).toBeInTheDocument();
    expect(panel.getByText("Places free: 1")).toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Offer place to Synthetic Ari" })).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a blank deadline stays open-ended on readback", async () => {
    const { panel, input, submit, server } = await openDeadlineForm();
    expect(input.value).toBe("");
    submit();
    expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(offerPath, {}, scope);
    server.now = Date.parse(instant) + 86400000;
    await refresh(panel);
    await expectHeld(panel);
    expect(within(panel.getByText("Synthetic Zoe · Offered").closest("li")).getByText("No deadline")).toBeInTheDocument();
  });

  test("a past deadline keeps the offer unsent and lets the operator correct it", async () => {
    const { panel, input, submit } = await openDeadlineForm();
    fireEvent.change(input, { target: { value: "2001-01-15T12:30" } });
    submit();
    expect(await panel.findByRole("alert")).toHaveTextContent(/future/i);
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: localDeadline } });
    submit();
    expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("recording the contact's answer", () => {
  const answerPath = detailPath + "/interests/" + first.id + "/answer";
  const accept = "Record acceptance for Synthetic Zoe";
  const decline = "Record decline for Synthetic Zoe";
  const stepWords = { agreement: "Agreement to sign", guardian: "Guardian or adult age to confirm", payer: "Payer to set up" };

  // An answer is recorded in two steps: the record button asks, and only its confirmation sends.
  async function answerWith(panel, name, confirmName) {
    fireEvent.click(await panel.findByRole("button", { name }));
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(panel.getByRole("button", { name: confirmName }));
  }

  async function openAnswers({
    state = "offered", steps = ["agreement", "guardian", "payer"], lost = false, persists = true, refusalStatus = null, opening = board,
  } = {}) {
    const path = list + "/" + opening.id;
    let row = { ...offered, opening_id: opening.id, state,
      ...(state === "accepted_pending_steps" ? { acceptance: { pending_steps: steps } } : {}) };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [opening] } };
      if (url !== path) throw new Error("Unexpected opening");
      if (refusalStatus) throw Object.assign(new Error("Unavailable"), { response: { status: refusalStatus } });
      const held = ["offered", "accepted_pending_steps"].includes(row.state) ? 1 : 0;
      return { data: { ...opening, places_held: held, places_free: 1 - held, queue: [{ ...later, opening_id: opening.id }], others: [row] } };
    });
    api.post.mockImplementation(async (url, body) => {
      if (url !== path + "/interests/" + first.id + "/answer" || typeof body.accepted !== "boolean") throw new Error("Unexpected answer");
      if (persists) {
        row = { ...row, state: body.accepted ? "accepted_pending_steps" : "declined",
          acceptance: body.accepted ? { pending_steps: steps } : null };
      }
      if (lost) throw new Error("Lost acknowledgement");
      return { data: row };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "View offers for " + opening.label }));
    return within(screen.getByRole("region", { name: "Offers for " + opening.label }));
  }

  test.each([
    ["adult", ["agreement", "payer"]],
    ["guardian required", ["agreement", "guardian", "payer"]],
  ])("acceptance retains the place and shows exactly the server's pending steps (%s)", async (_fixture, steps) => {
    const panel = await openAnswers({ steps });
    await answerWith(panel, accept, "Confirm Acceptance");
    expect(await panel.findByText("Answer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(answerPath, { accepted: true }, scope);
    await refresh(panel);
    const entry = await panel.findByText("Synthetic Zoe · Accepted, pending steps");
    const pending = within(entry.closest("li")).getByRole("list", { name: "Pending steps" });
    // In words, never the server's step codes (each step's words are its first part; a link to its page may follow).
    expect(within(pending).getAllByRole("listitem").map(item => item.firstChild.textContent)).toEqual(steps.map(step => stepWords[step]));
    expect(panel.getByText("Places held: 1")).toBeInTheDocument();
    expect(panel.getByText("Places free: 0")).toBeInTheDocument();
    expect(panel.queryByRole("button", { name: accept })).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("decline releases the place on readback", async () => {
    const panel = await openAnswers();
    await answerWith(panel, decline, "Confirm Decline");
    expect(await panel.findByText("Answer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(answerPath, { accepted: false }, scope);
    await refresh(panel);
    expect(await panel.findByText("Synthetic Zoe · Declined")).toBeInTheDocument();
    expect(panel.getByText("Places held: 0")).toBeInTheDocument();
    expect(panel.getByText("Places free: 1")).toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Offer place to Synthetic Ari" })).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("an accepted place lists the steps it still waits on in words, not the server's codes", async () => {
    const panel = await openAnswers({ state: "accepted_pending_steps", steps: ["agreement", "guardian", "payer", "later_step"] });
    const entry = await panel.findByText("Synthetic Zoe · Accepted, pending steps");
    const pending = within(entry.closest("li")).getByRole("list", { name: "Pending steps" });
    // Each step's words are its first part; a link to the page where it is done may follow (ServiceOpeningOffers.stepLinks).
    expect(within(pending).getAllByRole("listitem").map(item => item.firstChild.textContent))
      .toEqual(["Agreement to sign", "Guardian or adult age to confirm", "Payer to set up", "Another step"]);
  });

  test.each([
    [accept, "Record that Synthetic Zoe accepted this place?", "Confirm Acceptance"],
    [decline, "Record that Synthetic Zoe declined this place? The place is released, and a decline can't be undone.", "Confirm Decline"],
  ])("%s asks first, and Cancel sends nothing", async (name, question, confirmName) => {
    const panel = await openAnswers();
    fireEvent.click(await panel.findByRole("button", { name }));
    expect(panel.getByText(question)).toBeInTheDocument();
    // The confirmation takes focus and reads the question; Cancel gives focus back to the button that asked.
    expect(panel.getByRole("button", { name: confirmName })).toHaveFocus();
    expect(panel.getByRole("button", { name: confirmName })).toHaveAccessibleDescription(question);
    expect(panel.queryByRole("button", { name: "Withdraw offer for Synthetic Zoe" })).toBeNull();
    fireEvent.click(panel.getByRole("button", { name: "Cancel" }));
    expect(panel.queryByText(question)).toBeNull();
    expect(panel.getByRole("button", { name })).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("Refresh offers closes an open question", async () => {
    const panel = await openAnswers();
    fireEvent.click(await panel.findByRole("button", { name: accept }));
    expect(panel.getByRole("button", { name: "Confirm Acceptance" })).toBeInTheDocument();
    await refresh(panel);
    expect(await panel.findByRole("button", { name: accept })).toBeEnabled();
    expect(panel.queryByRole("button", { name: "Confirm Acceptance" })).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a trainer records a response on the training opening they manage", async () => {
    mockUser.role = "trainer";
    const panel = await openAnswers({ opening: training });
    await answerWith(panel, decline, "Confirm Decline");
    expect(await panel.findByText("Answer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(list + "/" + training.id + "/interests/" + first.id + "/answer", { accepted: false }, scope);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("an offer recipient without management access cannot open staff answer controls", async () => {
    mockUser = { id: "recipient1", role: "rider", barn_id: board.barn_id };
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have access");
    expect(screen.queryByRole("button", { name: accept })).toBeNull();
    expect(screen.queryByRole("button", { name: decline })).toBeNull();
    expect(api.get).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each(["expired", "refused", "other barn"])("%s detail withholds both answer actions", async kind => {
    const panel = await openAnswers(kind === "expired" ? { state: "expired" } : { refusalStatus: kind === "other barn" ? 404 : 403 });
    if (kind === "expired") expect(await panel.findByText("Synthetic Zoe · Expired")).toBeInTheDocument();
    else expect(await panel.findByRole("alert")).toHaveTextContent("This opening is unavailable.");
    expect(panel.queryByRole("button", { name: accept })).toBeNull();
    expect(panel.queryByRole("button", { name: decline })).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([true, false])("lost answer acknowledgement requires same-opening readback, persisted = %s", async persists => {
    const panel = await openAnswers({ lost: true, persists });
    await answerWith(panel, decline, "Confirm Decline");
    expect(await panel.findByRole("alert")).toHaveTextContent(/could not confirm.*answer/i);
    expect(panel.queryByRole("button", { name: decline })).toBeNull();
    expect(panel.queryByRole("button", { name: accept })).toBeNull();
    expect(detailReads()).toBe(1);
    await refresh(panel);
    if (persists) {
      expect(await panel.findByText("Synthetic Zoe · Declined")).toBeInTheDocument();
      expect(panel.queryByRole("button", { name: decline })).toBeNull();
    } else {
      expect(await panel.findByRole("button", { name: decline })).toBeEnabled();
    }
    expect(api.post).toHaveBeenCalledWith(answerPath, { accepted: false }, scope);
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("withdrawing a live offer", () => {
  const withdraw = "Withdraw offer for Synthetic Zoe";
  const confirm = "Confirm withdrawal";
  const deadline = "2090-01-16T18:30:00Z";

  function fixture({ opening = board, state = "offered", lost = false, persisted = true, crossBarn = false, secondsLeft,
    offerDeadline = deadline } = {}) {
    const path = list + "/" + opening.id;
    const route = path + "/interests/" + first.id + "/withdraw-offer";
    const waiting = { ...first, opening_id: opening.id, offer: null };
    const other = { ...later, opening_id: opening.id };
    let row = { ...waiting, state, offer: { deadline: offerDeadline }, ...(secondsLeft === undefined ? {} : { offer_seconds_left: secondsLeft }) };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [opening] } };
      if (url !== path) throw new Error("Unexpected detail read");
      if (crossBarn) throw Object.assign(new Error("Opening unavailable"), { response: { status: 404 } });
      const held = row.state === "offered" ? 1 : 0;
      return { data: { ...opening, places_held: held, places_free: 1 - held,
        queue: row.state === "waiting" ? [other, row] : [other], others: row.state === "waiting" ? [] : [row],
      } };
    });
    api.post.mockImplementation(async url => {
      if (url !== route) throw new Error("Unexpected withdrawal");
      if (persisted) row = waiting;
      if (lost) throw new Error("Lost acknowledgement");
      return { data: row };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    return { opening, path, route };
  }

  async function openPanel({ opening }) {
    fireEvent.click(await screen.findByRole("button", { name: "View offers for " + opening.label }));
    return within(screen.getByRole("region", { name: "Offers for " + opening.label }));
  }

  async function start(panel) {
    fireEvent.click(await panel.findByRole("button", { name: withdraw }));
    expect(api.post).not.toHaveBeenCalled();
    return panel.getByRole("button", { name: confirm });
  }

  async function readAgain(panel, path) {
    const before = api.get.mock.calls.length;
    fireEvent.click(panel.getByRole("button", { name: "Refresh offers" }));
    await waitFor(() => expect(api.get.mock.calls.length).toBe(before + 1));
    expect(api.get).toHaveBeenLastCalledWith(path, scope);
  }

  test.each([["barn_manager", board], ["trainer", training]])("%s withdraws once and sees the contact waiting and capacity released", async (role, opening) => {
    mockUser.role = role;
    const selected = fixture({ opening });
    const panel = await openPanel(selected);
    fireEvent.click(await start(panel));
    expect(await panel.findByText("Offer withdrawn.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(selected.route, {}, scope);
    await readAgain(panel, selected.path);
    expect(await panel.findByText("Synthetic Zoe · Waiting")).toBeInTheDocument();
    expect(panel.getByText("Places held: 0")).toBeInTheDocument();
    expect(panel.getByText("Places free: 1")).toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Offer place to Synthetic Ari" })).toBeEnabled();
    expect(panel.queryByRole("button", { name: withdraw })).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("expired detail remains visible with no withdrawal", async () => {
    const panel = await openPanel(fixture({ state: "expired" }));
    expect(await panel.findByText("Synthetic Zoe · Expired")).toBeInTheDocument();
    expect(panel.queryByRole("button", { name: withdraw })).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("an offer that lapses during confirmation sends no withdrawal", async () => {
    const panel = await openPanel(fixture());
    const button = await start(panel);
    const now = jest.spyOn(Date, "now").mockReturnValue(Date.parse(deadline));
    try { fireEvent.click(button); } finally { now.mockRestore(); }
    expect(panel.getByRole("alert")).toHaveTextContent(/refresh/i);
    expect(api.post).not.toHaveBeenCalled();
  });

  // The server says how long a live offer has left (offer_seconds_left); the page counts that down on its own timer,
  // so this device's clock, right or wrong, does not decide whether the offer is still live.
  test("an offer the server holds as live keeps its controls while this device's clock is past its deadline", async () => {
    const ahead = jest.spyOn(Date, "now").mockReturnValue(Date.parse(deadline) + 3_600_000);
    // A page open for hours before this read: the count starts at the read, not when the page opened.
    const opened = jest.spyOn(performance, "now").mockReturnValue(8 * 3_600_000);
    try {
      const panel = await openPanel(fixture({ secondsLeft: 600 }));
      expect(await panel.findByRole("button", { name: "Record acceptance for Synthetic Zoe" })).toBeEnabled();
      expect(panel.getByRole("button", { name: "Record decline for Synthetic Zoe" })).toBeEnabled();
      fireEvent.click(await start(panel));
      expect(await panel.findByText("Offer withdrawn.")).toBeInTheDocument();
      expect(api.post).toHaveBeenCalledTimes(1);
    } finally { ahead.mockRestore(); opened.mockRestore(); }
  });

  test("an offer counted down past the server's seconds left sends no withdrawal, though this device's clock is early", async () => {
    const panel = await openPanel(fixture({ secondsLeft: 60 }));
    const button = await start(panel);
    const elapsed = jest.spyOn(performance, "now").mockReturnValue(performance.now() + 61_000);
    try { fireEvent.click(button); } finally { elapsed.mockRestore(); }
    expect(panel.getByRole("alert")).toHaveTextContent(/refresh/i);
    expect(api.post).not.toHaveBeenCalled();
  });

  // Mocks both clocks for one click: the page's timer moves by timer ms, the device clock by clock ms.
  function after({ timer = 0, clock = 0 }, click) {
    const realTimer = performance.now();
    const realClock = Date.now();
    const timerNow = jest.spyOn(performance, "now").mockReturnValue(realTimer + timer);
    const clockNow = jest.spyOn(Date, "now").mockReturnValue(realClock + clock);
    try { click(); } finally { timerNow.mockRestore(); clockNow.mockRestore(); }
  }

  test("an offer lapses on a device that slept: its clock kept counting while the page's timer stopped", async () => {
    const panel = await openPanel(fixture({ secondsLeft: 600 }));
    const button = await start(panel);
    after({ timer: 1000, clock: 3_600_000 }, () => fireEvent.click(button));   // an hour asleep, a second of timer
    expect(panel.getByRole("alert")).toHaveTextContent("Refresh offers to check whether this offer is still live.");
    expect(panel.getByRole("heading", { name: "Place offers" })).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("an offer counts down from when its read was sent, not from when the answer came back", async () => {
    let shift = 0;
    const realTimer = performance.now.bind(performance);
    const realClock = Date.now.bind(Date);
    const timerNow = jest.spyOn(performance, "now").mockImplementation(() => realTimer() + shift);
    const clockNow = jest.spyOn(Date, "now").mockImplementation(() => realClock() + shift);
    try {
      const { path } = fixture({ secondsLeft: 600 });
      const read = api.get.getMockImplementation();
      api.get.mockImplementation(async (url, config) => {
        if (url === path) shift += 5000;   // the read takes five seconds on both clocks
        return read(url, config);
      });
      const panel = await openPanel({ opening: board });
      const button = await start(panel);
      shift += 596_000;   // 601 s after the read was sent, 596 s after its answer came back
      fireEvent.click(button);
      expect(panel.getByRole("alert")).toHaveTextContent("Refresh offers to check whether this offer is still live.");
      expect(api.post).not.toHaveBeenCalled();
    } finally { timerNow.mockRestore(); clockNow.mockRestore(); }
  });

  test("an offer still inside the server's seconds left is withdrawn after minutes on both clocks", async () => {
    const panel = await openPanel(fixture({ secondsLeft: 600 }));
    const button = await start(panel);
    after({ timer: 300_000, clock: 300_000 }, () => fireEvent.click(button));
    expect(await panel.findByText("Offer withdrawn.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("an offer with no deadline has no countdown, and keeps its controls", async () => {
    const panel = await openPanel(fixture({ secondsLeft: null, offerDeadline: null }));
    expect(await panel.findByRole("button", { name: "Record acceptance for Synthetic Zoe" })).toBeEnabled();
    expect(panel.getByRole("button", { name: "Record decline for Synthetic Zoe" })).toBeEnabled();
    fireEvent.click(await start(panel));
    expect(await panel.findByText("Offer withdrawn.")).toBeInTheDocument();
  });

  test.each([
    ["Record acceptance for Synthetic Zoe", "Refresh offers to check whether this offer can still be answered."],
    ["Record decline for Synthetic Zoe", "Refresh offers to check whether this offer can still be answered."],
    [withdraw, "Refresh offers to check whether this offer is still live."],
  ])("an offer that lapsed while the panel was open says so when %s is used", async (name, words) => {
    const panel = await openPanel(fixture({ secondsLeft: 60 }));
    const button = await panel.findByRole("button", { name });
    after({ timer: 61_000, clock: 61_000 }, () => fireEvent.click(button));
    expect(panel.getByRole("alert")).toHaveTextContent(words);
    expect(panel.queryByRole("button", { name: /^Confirm/ })).toBeNull();
    expect(panel.queryByRole("button", { name })).toBeNull();
    expect(panel.getByRole("heading", { name: "Place offers" })).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([["Record acceptance for Synthetic Zoe", "Confirm Acceptance"], ["Record decline for Synthetic Zoe", "Confirm Decline"]])(
    "an offer that lapses between %s and its confirmation sends no answer", async (name, confirmName) => {
      const panel = await openPanel(fixture({ secondsLeft: 60 }));
      fireEvent.click(await panel.findByRole("button", { name }));
      const button = panel.getByRole("button", { name: confirmName });
      after({ timer: 61_000, clock: 61_000 }, () => fireEvent.click(button));
      expect(panel.getByRole("alert")).toHaveTextContent("Refresh offers to check whether this offer can still be answered.");
      expect(panel.getByRole("heading", { name: "Place offers" })).toHaveFocus();
      expect(api.post).not.toHaveBeenCalled();
    });

  test("the withdrawal question hides the answer buttons, takes focus, and Cancel gives it back", async () => {
    const panel = await openPanel(fixture());
    const button = await start(panel);
    expect(button).toHaveFocus();
    expect(button).toHaveAccessibleDescription("Withdraw the offer for Synthetic Zoe and return this contact to the waiting queue?");
    expect(panel.queryByRole("button", { name: "Record acceptance for Synthetic Zoe" })).toBeNull();
    expect(panel.queryByRole("button", { name: "Record decline for Synthetic Zoe" })).toBeNull();
    fireEvent.click(panel.getByRole("button", { name: "Cancel" }));
    expect(panel.getByRole("button", { name: withdraw })).toHaveFocus();
    expect(panel.getByRole("button", { name: "Record acceptance for Synthetic Zoe" })).toBeEnabled();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("one question is open at a time, across offers", async () => {
    const ari = { ...later, opening_id: board.id, state: "offered", offer: { deadline }, offer_seconds_left: 600 };
    const zoe = { ...first, opening_id: board.id, state: "offered", offer: { deadline }, offer_seconds_left: 600 };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [board] } };
      if (url !== detailPath) throw new Error("Unexpected detail read");
      return { data: { ...board, capacity: 2, places_held: 2, places_free: 0, queue: [], others: [zoe, ari] } };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    const panel = await openPanel({ opening: board });
    fireEvent.click(await panel.findByRole("button", { name: "Record acceptance for Synthetic Zoe" }));
    expect(panel.getByRole("button", { name: "Confirm Acceptance" })).toBeInTheDocument();
    fireEvent.click(panel.getByRole("button", { name: "Withdraw offer for Synthetic Ari" }));
    expect(panel.queryByRole("button", { name: "Confirm Acceptance" })).toBeNull();
    expect(panel.getByText("Withdraw the offer for Synthetic Ari and return this contact to the waiting queue?")).toBeInTheDocument();
    fireEvent.click(panel.getByRole("button", { name: "Record decline for Synthetic Zoe" }));
    expect(panel.queryByRole("button", { name: confirm })).toBeNull();
    expect(panel.getByRole("button", { name: "Confirm Decline" })).toHaveFocus();
    expect(panel.getAllByRole("button", { name: /^Confirm/ })).toHaveLength(1);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("asking about a live offer clears another offer's lapse message", async () => {
    const zoe = { ...first, opening_id: board.id, state: "offered", offer: { deadline }, offer_seconds_left: 60 };
    const ari = { ...later, opening_id: board.id, state: "offered", offer: { deadline }, offer_seconds_left: 600 };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [board] } };
      if (url !== detailPath) throw new Error("Unexpected detail read");
      return { data: { ...board, capacity: 2, places_held: 2, places_free: 0, queue: [], others: [zoe, ari] } };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    const panel = await openPanel({ opening: board });
    const lapsed = await panel.findByRole("button", { name: "Record decline for Synthetic Zoe" });
    after({ timer: 61_000, clock: 61_000 }, () => fireEvent.click(lapsed));
    expect(panel.getByRole("alert")).toHaveTextContent("Refresh offers to check whether this offer can still be answered.");
    after({ timer: 61_000, clock: 61_000 }, () => fireEvent.click(panel.getByRole("button", { name: "Record decline for Synthetic Ari" })));
    expect(panel.queryByRole("alert")).toBeNull();
    expect(panel.getByRole("button", { name: "Confirm Decline" })).toHaveFocus();
  });

  test("an answer question and the out-of-order offer form close each other", async () => {
    const zoe = { ...first, opening_id: board.id, state: "offered", offer: { deadline }, offer_seconds_left: 600 };
    const ari = { ...later, opening_id: board.id };
    const bea = { ...later, id: "b3", opening_id: board.id, contact_name: "Synthetic Bea" };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [board] } };
      if (url !== detailPath) throw new Error("Unexpected detail read");
      return { data: { ...board, capacity: 2, places_held: 1, places_free: 1, queue: [ari, bea], others: [zoe] } };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    const panel = await openPanel({ opening: board });
    fireEvent.click(await panel.findByRole("button", { name: "Record acceptance for Synthetic Zoe" }));
    expect(panel.getByRole("button", { name: "Confirm Acceptance" })).toBeInTheDocument();
    fireEvent.click(panel.getByRole("button", { name: "Offer out of order to Synthetic Bea" }));
    expect(panel.queryByRole("button", { name: "Confirm Acceptance" })).toBeNull();
    expect(panel.getByRole("button", { name: "Confirm out-of-order offer" })).toBeInTheDocument();
    expect(panel.getAllByRole("button", { name: "Cancel" })).toHaveLength(1);
    fireEvent.click(panel.getByRole("button", { name: "Record decline for Synthetic Zoe" }));
    expect(panel.queryByLabelText("Exception reason")).toBeNull();
    expect(panel.queryByRole("button", { name: "Confirm out-of-order offer" })).toBeNull();
    expect(panel.getByRole("button", { name: "Confirm Decline" })).toHaveFocus();
    expect(panel.getAllByRole("button", { name: "Cancel" })).toHaveLength(1);
    expect(api.post).not.toHaveBeenCalled();
  });

  // Zoe offered (seconds left as given), Ari next in the queue and Bea after him, one place free.
  function queueWithAnOffer(secondsLeft) {
    const zoe = { ...first, opening_id: board.id, state: "offered", offer: { deadline }, offer_seconds_left: secondsLeft };
    const ari = { ...later, opening_id: board.id };
    const bea = { ...later, id: "b3", opening_id: board.id, contact_name: "Synthetic Bea" };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [board] } };
      if (url !== detailPath) throw new Error("Unexpected detail read");
      return { data: { ...board, capacity: 2, places_held: 1, places_free: 1, queue: [ari, bea], others: [zoe] } };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    return openPanel({ opening: board });
  }

  test("the withdrawal question and the out-of-order offer form close each other", async () => {
    const panel = await queueWithAnOffer(600);
    fireEvent.click(await panel.findByRole("button", { name: withdraw }));
    expect(panel.getByRole("button", { name: confirm })).toHaveFocus();
    fireEvent.click(panel.getByRole("button", { name: "Offer out of order to Synthetic Bea" }));
    expect(panel.queryByRole("button", { name: confirm })).toBeNull();
    expect(panel.getByLabelText("Exception reason")).toBeInTheDocument();
    fireEvent.click(panel.getByRole("button", { name: withdraw }));
    expect(panel.queryByLabelText("Exception reason")).toBeNull();
    expect(panel.getByRole("button", { name: confirm })).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a lapsed offer's button leaves a typed out-of-order reason in place", async () => {
    const panel = await queueWithAnOffer(60);
    fireEvent.click(await panel.findByRole("button", { name: "Offer out of order to Synthetic Bea" }));
    fireEvent.change(panel.getByLabelText("Exception reason"), { target: { value: "Synthetic approved exception" } });
    after({ timer: 61_000, clock: 61_000 }, () => fireEvent.click(panel.getByRole("button", { name: "Record decline for Synthetic Zoe" })));
    expect(panel.getByRole("alert")).toHaveTextContent("Refresh offers to check whether this offer can still be answered.");
    expect(panel.getByLabelText("Exception reason")).toHaveValue("Synthetic approved exception");
    expect(panel.getByRole("heading", { name: "Place offers" })).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("Cancel on a question whose offer has lapsed gives focus to the panel's title", async () => {
    const panel = await openPanel(fixture({ secondsLeft: 60 }));
    fireEvent.click(await panel.findByRole("button", { name: "Record decline for Synthetic Zoe" }));
    expect(panel.getByRole("button", { name: "Confirm Decline" })).toHaveFocus();
    after({ timer: 61_000, clock: 61_000 }, () => fireEvent.click(panel.getByRole("button", { name: "Cancel" })));
    expect(panel.queryByRole("button", { name: "Record decline for Synthetic Zoe" })).toBeNull();
    expect(panel.getByRole("heading", { name: "Place offers" })).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a withdrawal the server refuses, as for an offer that lapsed there first, says to refresh", async () => {
    const { route } = fixture({ secondsLeft: 600 });
    api.post.mockImplementation(async url => {
      if (url !== route) throw new Error("Unexpected withdrawal");
      throw Object.assign(new Error("Conflict"), { response: { status: 409 } });
    });
    const panel = await openPanel({ opening: board });
    fireEvent.click(await start(panel));
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "The withdrawal could not be recorded. Refresh offers to check its current state.");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a trainer sees no Board withdrawal entry and reads no Board detail", async () => {
    mockUser.role = "trainer";
    fixture();
    expect(await screen.findByText("Board opening")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "View offers for Board opening" })).toBeNull();
    expect(screen.queryByRole("button", { name: withdraw })).toBeNull();
    expect(api.get.mock.calls.map(([url]) => url)).toEqual([list]);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a cross-barn detail refusal offers no withdrawal", async () => {
    const panel = await openPanel(fixture({ crossBarn: true }));
    expect(await panel.findByRole("alert")).toHaveTextContent("This opening is unavailable.");
    expect(panel.queryByRole("button", { name: withdraw })).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([true, false])("lost withdrawal acknowledgement requires readback, persisted = %s", async persisted => {
    const selected = fixture({ lost: true, persisted });
    const panel = await openPanel(selected);
    fireEvent.click(await start(panel));
    expect(await panel.findByRole("alert")).toHaveTextContent(/could not confirm.*withdrawal/i);
    expect(panel.queryByRole("button", { name: withdraw })).toBeNull();
    expect(api.get.mock.calls.map(([url]) => url)).toEqual([list, selected.path]);
    await readAgain(panel, selected.path);
    if (persisted) {
      expect(await panel.findByText("Synthetic Zoe · Waiting")).toBeInTheDocument();
      expect(panel.queryByRole("button", { name: withdraw })).toBeNull();
    } else {
      expect(await panel.findByRole("button", { name: withdraw })).toBeEnabled();
    }
    expect(api.post).toHaveBeenCalledWith(selected.route, {}, scope);
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("out-of-order offers", () => {
  const chooseLater = "Offer out of order to Synthetic Ari";
  const reason = "Synthetic approved scheduling exception";

  async function openExceptions({ opening = board, lost = false, persists = true, refused = false } = {}) {
    const path = list + "/" + opening.id;
    const route = path + "/interests/" + later.id + "/offer";
    const next = { ...first, opening_id: opening.id };
    const selected = { ...later, opening_id: opening.id };
    let recorded = null;
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [opening] } };
      if (url !== path) throw new Error("Unexpected opening");
      return { data: { ...opening, queue: recorded ? [next] : [next, selected], others: recorded ? [recorded] : [],
        places_free: recorded ? 0 : 1, places_held: recorded ? 1 : 0 } };
    });
    api.post.mockImplementation(async (url, body) => {
      if (url !== route) throw new Error("Unexpected offer target");
      if (refused) throw Object.assign(new Error("Forbidden"), { response: { status: 403 } });
      if (persists) recorded = { ...selected, state: "offered", offer: { exception_reason: body.exception_reason } };
      if (lost) throw new Error("Lost acknowledgement");
      return { data: recorded };
    });
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "View offers for " + opening.label }));
    return { panel: within(screen.getByRole("region", { name: "Offers for " + opening.label })), path, route };
  }

  async function confirmException(panel) {
    fireEvent.click(await panel.findByRole("button", { name: chooseLater }));
    const input = panel.getByLabelText("Exception reason");
    const confirm = panel.getByRole("button", { name: "Confirm out-of-order offer" });
    expect(confirm).toBeDisabled();
    fireEvent.change(input, { target: { value: "   " } });
    expect(confirm).toBeDisabled();
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: " " + reason + " " } });
    fireEvent.click(confirm);
  }

  test.each([["barn_manager", board], ["trainer", training]])("%s records one reasoned exception for the selected contact", async (role, opening) => {
    mockUser.role = role;
    const { panel, path, route } = await openExceptions({ opening });
    await confirmException(panel);
    expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(route, { exception_reason: reason }, scope);
    fireEvent.click(panel.getByRole("button", { name: "Refresh offers" }));
    const entry = await panel.findByText("Synthetic Ari · Offered");
    expect(within(entry.closest("li")).getByText(reason)).toBeInTheDocument();
    expect(panel.getByText("Synthetic Zoe · Waiting")).toBeInTheDocument();
    expect(panel.getByText("Places free: 0")).toBeInTheDocument();
    expect(api.get).toHaveBeenLastCalledWith(path, scope);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a refused exception clears the action and the entered reason", async () => {
    const { panel } = await openExceptions({ refused: true });
    await confirmException(panel);
    expect(await panel.findByRole("alert")).toHaveTextContent("This opening is unavailable.");
    expect(panel.queryByRole("button", { name: chooseLater })).toBeNull();
    expect(panel.queryByDisplayValue(reason, { exact: false })).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test.each([true, false])("lost exception response requires same-opening readback, persisted = %s", async persists => {
    const { panel, path } = await openExceptions({ lost: true, persists });
    await confirmException(panel);
    expect(await panel.findByRole("alert")).toHaveTextContent(/could not confirm/i);
    expect(panel.queryByRole("button", { name: chooseLater })).toBeNull();
    expect(api.get.mock.calls.map(([url]) => url)).toEqual([list, path]);
    await refresh(panel);
    if (persists) {
      const row = await panel.findByText("Synthetic Ari · Offered");
      expect(within(row.closest("li")).getByText(reason)).toBeInTheDocument();
    } else {
      expect(await panel.findByRole("button", { name: chooseLater })).toBeEnabled();
      expect(panel.queryByRole("button", { name: "Confirm out-of-order offer" })).toBeNull();
    }
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("offering again after an offer expired", () => {
  const again = "Offer again to Synthetic Zoe";
  const reason = "Away when the first offer was made";
  const past = "2026-01-16T18:30:00.000Z";

  async function openExpired({ opening = board, queue = [later], free = 1, status = "open", state = "expired", post } = {}) {
    const path = list + "/" + opening.id;
    let row = { ...first, opening_id: opening.id, state, offer: { deadline: past } };
    api.get.mockImplementation(async url => {
      if (url === list) return { data: { items: [opening] } };
      if (url !== path) throw new Error("Unexpected opening");
      const held = row.state === "offered" ? 1 : 0;
      return { data: { ...opening, status, places_held: held, places_free: free - held,
        queue: queue.map(item => ({ ...item, opening_id: opening.id })), others: [row] } };
    });
    api.post.mockImplementation(post || (async (url, body) => {
      row = { ...row, state: "offered", offer: { deadline: body.deadline || null, exception_reason: body.exception_reason } };
      return { data: row };
    }));
    render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "View offers for " + opening.label }));
    const panel = within(screen.getByRole("region", { name: "Offers for " + opening.label }));
    await panel.findByText(/Synthetic Zoe · /);
    return { panel, route: path + "/interests/" + first.id + "/offer" };
  }

  test.each([["someone else waiting", [later]], ["nobody waiting", []]])("with %s, an expired contact is offered the place again once, with a reason", async (_name, queue) => {
    const { panel, route } = await openExpired({ queue });
    fireEvent.click(panel.getByRole("button", { name: again }));
    expect(api.post).not.toHaveBeenCalled();
    const confirm = panel.getByRole("button", { name: "Confirm new offer" });
    expect(confirm).toBeDisabled();
    fireEvent.change(panel.getByLabelText("Reason for offering again"), { target: { value: " " + reason + " " } });
    const deadline = "2090-01-16T12:30";
    fireEvent.change(panel.getByLabelText(/offer deadline/i), { target: { value: deadline } });
    fireEvent.click(confirm);
    expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
    expect(api.post.mock.calls).toEqual([[route, { exception_reason: reason, deadline: new Date(deadline).toISOString() }, scope]]);
    fireEvent.click(panel.getByRole("button", { name: "Refresh offers" }));
    const entry = await panel.findByText("Synthetic Zoe · Offered");
    expect(within(entry.closest("li")).getByText(reason)).toBeInTheDocument();
    expect(panel.queryByRole("button", { name: again })).toBeNull();
  });

  test("cancelling goes back to the next waiting contact and sends nothing", async () => {
    const { panel } = await openExpired();
    fireEvent.click(panel.getByRole("button", { name: again }));
    expect(panel.getByLabelText("Reason for offering again")).toHaveFocus();
    expect(panel.queryByRole("button", { name: "Offer place to Synthetic Ari" })).toBeNull();
    fireEvent.click(panel.getByRole("button", { name: "Cancel" }));
    expect(panel.getByRole("heading", { name: "Place offers" })).toHaveFocus();
    expect(panel.getByRole("button", { name: "Offer place to Synthetic Ari" })).toBeEnabled();
    expect(panel.getByRole("button", { name: again })).toBeEnabled();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([["no place is free", { free: 0 }], ["the opening is closed", { status: "closed" }],
    ["the contact declined", { state: "declined" }]])("there is no second offer when %s", async (_name, over) => {
    const { panel } = await openExpired(over);
    expect(panel.queryByRole("button", { name: again })).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("an offer the server won't take as sent keeps the reason and deadline, with the server's words", async () => {
    const words = "The deadline must be in the future.";
    let calls = 0;
    const { panel, route } = await openExpired({ post: async (_url, body) => {
      calls += 1;
      if (calls === 1) throw Object.assign(new Error("422"), { response: { status: 422, data: { detail: words } } });
      return { data: { ...first, state: "offered", offer: { exception_reason: body.exception_reason } } };
    } });
    fireEvent.click(panel.getByRole("button", { name: again }));
    fireEvent.change(panel.getByLabelText("Reason for offering again"), { target: { value: reason } });
    fireEvent.change(panel.getByLabelText(/offer deadline/i), { target: { value: "2090-01-16T12:30" } });
    fireEvent.click(panel.getByRole("button", { name: "Confirm new offer" }));
    expect((await panel.findByRole("alert")).textContent).toBe(words);
    expect(panel.getByLabelText("Reason for offering again")).toHaveValue(reason);
    expect(panel.getByLabelText(/offer deadline/i)).toHaveValue("2090-01-16T12:30");
    fireEvent.change(panel.getByLabelText(/offer deadline/i), { target: { value: "" } });
    fireEvent.click(panel.getByRole("button", { name: "Confirm new offer" }));
    expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenLastCalledWith(route, { exception_reason: reason }, scope);
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  test("an ordinary offer refused because the queue moved says to refresh, and refreshing shows who is first", async () => {
    const words = "This is not the next interest in the queue; record why you are offering it.";
    const queue = [later];
    const { panel } = await openExpired({ queue, post: async () => {
      queue.unshift({ ...first, id: "n3", contact_name: "Synthetic Noor" });
      throw Object.assign(new Error("422"), { response: { status: 422, data: { detail: words } } });
    } });
    fireEvent.click(panel.getByRole("button", { name: "Offer place to Synthetic Ari" }));
    expect((await panel.findByRole("alert")).textContent).toBe(`${words} If the queue has changed, refresh offers to see it.`);
    expect(panel.getByRole("button", { name: "Offer place to Synthetic Ari" })).toBeEnabled();
    fireEvent.click(panel.getByRole("button", { name: "Refresh offers" }));
    expect(await panel.findByRole("button", { name: "Offer place to Synthetic Noor" })).toBeEnabled();
    expect(panel.queryByRole("button", { name: "Offer place to Synthetic Ari" })).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});
