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

  async function openAnswers({
    state = "offered", steps = ["agreement", "guardian", "payer"], lost = false, persists = true, refusalStatus = null, opening = board,
  } = {}) {
    const path = list + "/" + opening.id;
    let row = { ...offered, opening_id: opening.id, state };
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
    fireEvent.click(await panel.findByRole("button", { name: accept }));
    expect(await panel.findByText("Answer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(answerPath, { accepted: true }, scope);
    await refresh(panel);
    const entry = await panel.findByText("Synthetic Zoe · Accepted, pending steps");
    const pending = within(entry.closest("li")).getByRole("list", { name: "Pending steps" });
    expect(within(pending).getAllByRole("listitem").map(item => item.textContent.toLowerCase())).toEqual(steps);
    expect(panel.getByText("Places held: 1")).toBeInTheDocument();
    expect(panel.getByText("Places free: 0")).toBeInTheDocument();
    expect(panel.queryByRole("button", { name: accept })).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("decline releases the place on readback", async () => {
    const panel = await openAnswers();
    fireEvent.click(await panel.findByRole("button", { name: decline }));
    expect(await panel.findByText("Answer recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(answerPath, { accepted: false }, scope);
    await refresh(panel);
    expect(await panel.findByText("Synthetic Zoe · Declined")).toBeInTheDocument();
    expect(panel.getByText("Places held: 0")).toBeInTheDocument();
    expect(panel.getByText("Places free: 1")).toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Offer place to Synthetic Ari" })).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a trainer records a response on the training opening they manage", async () => {
    mockUser.role = "trainer";
    const panel = await openAnswers({ opening: training });
    fireEvent.click(await panel.findByRole("button", { name: decline }));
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
    fireEvent.click(await panel.findByRole("button", { name: decline }));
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
