// C72 slice c: a trainer invites an owner as a client; the owner accepts; either side ends it. The card shows only
// what the server allows each person to do.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
