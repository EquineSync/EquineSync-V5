// C72 slice c: a trainer invites an owner as a client; the owner accepts; either side ends it. The card shows only
// what the server allows each person to do.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import TrainerConnectionsCard from "./TrainerConnectionsCard";

const link = (extra) => ({ id: "tcl_1", trainer_user_id: "t1", trainer_name: "Tess", client_user_id: "o1", client_name: "Olive",
  state: "invited", version: 1, side: "client", can_accept: true, can_decline: true, can_withdraw: false, can_end: false, ...extra });
const serve = ({ on = true, links = [], candidates = [] } = {}) => (url) => Promise.resolve({ data:
  url.endsWith("/capabilities") ? { enabled: on } : url.endsWith("/candidates") ? { candidates } : { links } });

beforeEach(() => {
  jest.resetAllMocks();
  useAuth.mockReturnValue({ user: { id: "o1", role: "horse_owner" } });
});

test("renders nothing when switched off, and on a dashboard nothing for an owner with no connections", async () => {
  api.get.mockImplementation(serve({ on: false }));
  const { container, unmount } = render(<TrainerConnectionsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/capabilities"));
  expect(container).toBeEmptyDOMElement();
  unmount();
  api.get.mockImplementation(serve());
  const full = render(<TrainerConnectionsCard />);                     // the same data, not quiet: the card shows
  expect(await screen.findByText("No trainer connections yet.")).toBeInTheDocument();
  full.unmount();
  const quiet = render(<TrainerConnectionsCard quiet />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(5));      // off: capabilities; then capabilities + clients twice
  await new Promise((r) => setTimeout(r, 0));
  expect(quiet.container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalledWith("/trainer-authority/clients/candidates");
});

// The mutant kit for 1c-5: the test above looks before the switch's answer is applied, so it cannot tell whether a
// switched-off card would go on to show its connections. Here the answer has been applied: nothing shows, on the
// connections page as on a dashboard, and the connections are never read.
test.each([["the connections page", false], ["a dashboard (quiet)", true]])(
  "a switched-off card shows nothing once the switch has answered, and never reads the connections: %s", async (_where, quiet) => {
    api.get.mockImplementation(serve({ on: false, links: [link()] }));
    const { container } = render(<TrainerConnectionsCard quiet={quiet} />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/capabilities"));
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(container).toBeEmptyDOMElement();
    expect(api.get).not.toHaveBeenCalledWith("/trainer-authority/clients");
  });

test("a failed list of people to invite leaves the trainer's connections shown", async () => {
  useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
  api.get.mockImplementation((url) => url.endsWith("/candidates") ? Promise.reject(new Error("offline"))
    : serve({ links: [link({ side: "trainer", can_accept: false, can_decline: false, can_withdraw: true })] })(url));
  render(<TrainerConnectionsCard quiet />);
  expect(await screen.findByTestId("trainer-connection-tcl_1")).toHaveTextContent("Olive");
  expect(screen.getByTestId("trainer-connection-withdraw-tcl_1")).toBeInTheDocument();
});

test("an owner accepts an invitation and sees no trainer tools", async () => {
  let links = [link()];
  api.get.mockImplementation((url) => serve({ links })(url));
  api.post.mockImplementation(() => { links = [link({ state: "active", version: 2, can_accept: false, can_decline: false, can_end: true })];
    return Promise.resolve({ data: {} }); });
  render(<TrainerConnectionsCard quiet />);
  expect(await screen.findByTestId("trainer-connection-tcl_1")).toHaveTextContent("Tess");
  expect(screen.queryByTestId("trainer-connections-invite")).toBeNull();
  expect(screen.queryByTestId("trainer-connection-withdraw-tcl_1")).toBeNull();
  fireEvent.click(screen.getByTestId("trainer-connection-accept-tcl_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer-authority/clients/tcl_1/accept", { version: 1 }));
  expect(await screen.findByTestId("trainer-connection-end-tcl_1")).toBeInTheDocument();
  expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Connected");
});

test("a trainer invites a client; a failed send keeps the same request id, a different person gets a new one", async () => {
  useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
  api.get.mockImplementation(serve({ candidates: [{ user_id: "o1", name: "Olive" }, { user_id: "o2", name: "Quinn" }] }));
  api.post.mockRejectedValueOnce({ response: { data: { detail: { message: "Try again" } } } }).mockResolvedValue({ data: {} });
  render(<TrainerConnectionsCard quiet />);
  const pick = await screen.findByTestId("trainer-connections-pick");
  await screen.findByText("Olive");
  fireEvent.change(pick, { target: { value: "o1" } });
  fireEvent.click(screen.getByTestId("trainer-connections-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Try again"));
  fireEvent.click(screen.getByTestId("trainer-connections-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((c) => c[1]);
  expect(second).toEqual(first);
  fireEvent.change(screen.getByTestId("trainer-connections-pick"), { target: { value: "o2" } });
  fireEvent.click(screen.getByTestId("trainer-connections-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].request_id).not.toEqual(first.request_id);
});

// FF-01-R006 (R006-1c-5): the card's reads on the cards' rules, on every surface that renders it.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states, with your quiet-mode exception on the owner and guardian dashboards (a failed
// first read stays hidden, since nothing says the person has a connection to show; a failed refresh after rows were
// shown keeps them, marked "Not refreshed since <time>")."
// The cards' rules (the lead, 23 and 24 Nov 2026): a failed refresh never wipes the rows shown (they stay, "Not
// refreshed since <time>", with Try again); a refused read (403/404) hides the card; a 401 clears what was shown and
// says "Sign in again to see this."; a failed read never replaces an ended sign-in or a refusal; a decision's own
// 401/403/404 feeds the read.
// Each read answers from its own list, in order; the last answer repeats.
const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const plan = (steps = {}) => {
  const queues = { "/trainer-authority/capabilities": [{ enabled: true }], "/trainer-authority/clients": [{ links: [] }],
    "/trainer-authority/clients/candidates": [{ candidates: [] }], ...steps };
  return (url) => {
    const queue = queues[url];
    const step = queue.length > 1 ? queue.shift() : queue[0];
    if (typeof step === "function") return step();
    return step instanceof Error ? Promise.reject(step) : Promise.resolve({ data: step });
  };
};
const CLIENT_LINK = link({ id: "tcl_2", trainer_name: "Remy" });
const reads = (url) => api.get.mock.calls.filter(([path]) => path === url).length;

describe("the card's reads", () => {
  test.each([["capabilities"], ["clients"]])(
    "a failed first read (%s) says trainer connections could not be loaded, with Try again, and Try again shows them", async (which) => {
      api.get.mockImplementation(plan({ [`/trainer-authority/${which}`]: [fail(503), which === "clients" ? { links: [link()] } : { enabled: true }],
        ...(which === "capabilities" ? { "/trainer-authority/clients": [{ links: [link()] }] } : {}) }));
      render(<TrainerConnectionsCard />);
      expect(await screen.findByTestId("trainer-connections-read-failed")).toHaveTextContent("Trainer connections could not be loaded.");
      expect(screen.queryByText("No trainer connections yet.")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(await screen.findByTestId("trainer-connection-tcl_1")).toHaveTextContent("Tess");
      expect(screen.queryByTestId("trainer-connections-read-failed")).toBeNull();
    });

  test("a refused read shows nothing: at the first read, and when the reload after a decision is refused", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/capabilities": [fail(403)] }));
    const first = render(<TrainerConnectionsCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/capabilities"));
    await new Promise((r) => setTimeout(r, 0));
    expect(first.container).toBeEmptyDOMElement();
    first.unmount();
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link()] }, fail(404)] }));
    api.post.mockResolvedValue({ data: {} });
    const second = render(<TrainerConnectionsCard />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    await waitFor(() => expect(second.container).toBeEmptyDOMElement());
    expect(toast.success).toHaveBeenCalledWith("Connected.");
  });

  test("a 401 says to sign in again: at the first read, and when the reload after a decision is refused so", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/capabilities": [fail(401)] }));
    const first = render(<TrainerConnectionsCard />);
    expect(await screen.findByTestId("trainer-connections-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    first.unmount();
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link()] }, fail(401)] }));
    api.post.mockResolvedValue({ data: {} });
    render(<TrainerConnectionsCard />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("trainer-connection-tcl_1")).toBeNull();
  });

  test("the reload after a decision keeps the connections on a plain failure, marked 'Not refreshed since', with Try again", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link()] }, fail(503),
      { links: [link({ state: "active", can_accept: false, can_decline: false, can_end: true })] }] }));
    api.post.mockResolvedValue({ data: {} });
    render(<TrainerConnectionsCard />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    const stale = await screen.findByTestId("trainer-connections-stale");
    expect(stale).toHaveTextContent("Not refreshed since");
    expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Tess");
    expect(toast.success).toHaveBeenCalledWith("Connected.");
    fireEvent.click(within(stale).getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("trainer-connection-end-tcl_1")).toBeInTheDocument();
    expect(screen.queryByTestId("trainer-connections-stale")).toBeNull();
  });

  test("on a dashboard (quiet), a failed first read shows nothing for someone who is not a trainer", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [fail(503)] }));
    const clients = render(<TrainerConnectionsCard quiet />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/clients"));
    await new Promise((r) => setTimeout(r, 0));
    expect(clients.container).toBeEmptyDOMElement();
    clients.unmount();
    api.get.mockImplementation(plan({ "/trainer-authority/capabilities": [fail(401)] }));
    const caps = render(<TrainerConnectionsCard quiet />);
    await waitFor(() => expect(reads("/trainer-authority/capabilities")).toBe(2));
    await new Promise((r) => setTimeout(r, 0));
    expect(caps.container).toBeEmptyDOMElement();
  });

  test("on a dashboard (quiet), a failed reload after connections were shown keeps them, marked", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link()] }, fail(503)] }));
    api.post.mockResolvedValue({ data: {} });
    render(<TrainerConnectionsCard quiet />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-stale")).toHaveTextContent("Not refreshed since");
    expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Tess");
  });

  test("on a dashboard (quiet), a 401 after connections were shown says to sign in again", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link()] }, fail(401)] }));
    api.post.mockResolvedValue({ data: {} });
    render(<TrainerConnectionsCard quiet />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("trainer-connection-tcl_1")).toBeNull();
  });

  // The delta review of 1c-5: the switch is read again after a decision too, so its 401 after connections were shown is
  // said in the card, as the connections read's is, never a card that quietly vanishes (the lead's ruling 3).
  test("on a dashboard (quiet), a 401 on the switch's re-read after connections were shown says to sign in again", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/capabilities": [{ enabled: true }, fail(401)],
      "/trainer-authority/clients": [{ links: [link()] }] }));
    api.post.mockResolvedValue({ data: {} });
    render(<TrainerConnectionsCard quiet />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  });

  test("each reload after a trainer's decision reads the people to invite again", async () => {
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link({ side: "trainer", can_accept: false,
      can_decline: false, can_withdraw: true })] }], "/trainer-authority/clients/candidates": [{ candidates: [] },
      { candidates: [{ user_id: "o1", name: "Olive" }] }] }));
    api.post.mockResolvedValue({ data: {} });
    render(<TrainerConnectionsCard quiet />);
    await waitFor(() => expect(reads("/trainer-authority/clients/candidates")).toBe(1));
    fireEvent.click(await screen.findByTestId("trainer-connection-withdraw-tcl_1"));
    await waitFor(() => expect(reads("/trainer-authority/clients/candidates")).toBe(2));
    expect(await screen.findByRole("option", { name: "Olive" })).toBeInTheDocument();
  });

  // The lead's ruling 3 on 1c-5 (29 Nov 2026): "With nothing shown yet, the quiet connections card stays hidden on a
  // 401, as on any failed first read."
  test("on a dashboard (quiet), a 401 on the connections read before any were shown shows nothing", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [fail(401)] }));
    const { container } = render(<TrainerConnectionsCard quiet />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/clients"));
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(container).toBeEmptyDOMElement();
  });

  // As main read the switch, the connections and the people to invite again after any decision: a decision's own 403
  // or 404 reads all three (the connections through the read's own rule); its 401 only shows the sign-in line.
  test.each([[403, 2], [404, 2], [401, 1]])(
    "a trainer's decision answered %s reads the switch and the people to invite %s time(s) in all", async (status, times) => {
      useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
      api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link({ side: "trainer", can_accept: false,
        can_decline: false, can_withdraw: true })] }] }));
      api.post.mockRejectedValue(fail(status));
      render(<TrainerConnectionsCard quiet />);
      await waitFor(() => expect(reads("/trainer-authority/clients/candidates")).toBe(1));
      fireEvent.click(await screen.findByTestId("trainer-connection-withdraw-tcl_1"));
      await waitFor(() => expect(reads("/trainer-authority/capabilities")).toBe(times));
      await waitFor(() => expect(reads("/trainer-authority/clients/candidates")).toBe(times));
      await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
      expect(reads("/trainer-authority/capabilities")).toBe(times);
      expect(reads("/trainer-authority/clients/candidates")).toBe(times);
      // The connections are read once more by the read's own rule, never twice.
      expect(reads("/trainer-authority/clients")).toBe(times);
    });

  test("a refused list of the people to invite hides the invitation, and the connections stay shown", async () => {
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link({ side: "trainer" })] }],
      "/trainer-authority/clients/candidates": [fail(403)] }));
    render(<TrainerConnectionsCard quiet />);
    expect(await screen.findByTestId("trainer-connection-tcl_1")).toHaveTextContent("Olive");
    await waitFor(() => expect(reads("/trainer-authority/clients/candidates")).toBe(1));
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(screen.queryByTestId("trainer-connections-invite")).toBeNull();
    expect(screen.queryByTestId("trainer-connections-candidates-read-failed")).toBeNull();
  });

  test("a 401 on the list of people to invite says to sign in again in its place, and the connections stay shown", async () => {
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link({ side: "trainer" })] }],
      "/trainer-authority/clients/candidates": [fail(401)] }));
    render(<TrainerConnectionsCard quiet />);
    expect(await screen.findByTestId("trainer-connections-candidates-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("trainer-connections-invite")).toBeNull();
    expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Olive");
  });

  test("for a trainer on a dashboard (quiet), a failed first read is said", async () => {
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ "/trainer-authority/capabilities": [fail(503)] }));
    render(<TrainerConnectionsCard quiet />);
    expect(await screen.findByTestId("trainer-connections-read-failed")).toHaveTextContent("Trainer connections could not be loaded.");
  });

  test("a decision's own 401 is the sign-in line at once, with no toast and no read", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link()] }] }));
    api.post.mockRejectedValue(fail(401));
    render(<TrainerConnectionsCard />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("trainer-connection-tcl_1")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
    expect(reads("/trainer-authority/clients")).toBe(1);
  });

  test("for a trainer, a decision's own 401 clears the invitation form with the connections", async () => {
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link({ side: "trainer", can_accept: false,
      can_decline: false, can_withdraw: true })] }] }));
    api.post.mockRejectedValue(fail(401));
    render(<TrainerConnectionsCard quiet />);
    expect(await screen.findByTestId("trainer-connections-invite")).toBeInTheDocument();
    fireEvent.click(await screen.findByTestId("trainer-connection-withdraw-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-read-signed-out")).toBeInTheDocument();
    expect(screen.queryByTestId("trainer-connections-invite")).toBeNull();
  });

  test("a decision's own 403 removes the connections at once and reads them again", async () => {
    let answer;
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link(), CLIENT_LINK] },
      () => new Promise((resolve) => { answer = resolve; })] }));
    api.post.mockRejectedValue(fail(403));
    render(<TrainerConnectionsCard />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    await waitFor(() => expect(reads("/trainer-authority/clients")).toBe(2));
    expect(screen.queryByTestId("trainer-connection-tcl_1")).toBeNull();
    expect(screen.queryByTestId("trainer-connection-tcl_2")).toBeNull();
    expect(toast.error).toHaveBeenCalledWith("The change could not be saved.");
    answer({ data: { links: [CLIENT_LINK] } });
    expect(await screen.findByTestId("trainer-connection-tcl_2")).toHaveTextContent("Remy");
  });

  test("a decision's own 404 drops that connection at once and reads again; a failed re-read keeps the others, marked", async () => {
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link(), CLIENT_LINK] }, fail(503)] }));
    api.post.mockRejectedValue(fail(404));
    render(<TrainerConnectionsCard />);
    fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
    expect(await screen.findByTestId("trainer-connections-stale")).toHaveTextContent("Not refreshed since");
    expect(screen.queryByTestId("trainer-connection-tcl_1")).toBeNull();
    expect(screen.getByTestId("trainer-connection-tcl_2")).toHaveTextContent("Remy");
  });

  test("a failed first read of the people to invite says so, with Try again, and the connections stay shown", async () => {
    useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
    api.get.mockImplementation(plan({ "/trainer-authority/clients": [{ links: [link({ side: "trainer" })] }],
      "/trainer-authority/clients/candidates": [fail(503), { candidates: [{ user_id: "o2", name: "Quinn" }] }] }));
    render(<TrainerConnectionsCard quiet />);
    expect(await screen.findByTestId("trainer-connections-candidates-read-failed")).toHaveTextContent("People you can invite could not be loaded.");
    expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Olive");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Quinn")).toBeInTheDocument();
    expect(screen.queryByTestId("trainer-connections-candidates-read-failed")).toBeNull();
  });
});
