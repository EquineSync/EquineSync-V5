// FF-01-R006 (R006-1c-5): on the owner and guardian dashboards, the trainer connections card (quiet) keeps connections
// it showed when a reload fails, marked, and stays hidden when its first read fails.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states, with your quiet-mode exception on the owner and guardian dashboards (a failed
// first read stays hidden, since nothing says the person has a connection to show; a failed refresh after rows were
// shown keeps them, marked "Not refreshed since <time>")."
// The real dashboards and the real card; the personal dashboard and the guardian's contact card are stood in for.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import OwnerDashboard from "./OwnerDashboard";
import GuardianDashboard from "./GuardianDashboard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner" } }) }));
jest.mock("./PersonalDashboard", () => () => <div data-testid="personal-dashboard-stand-in" />);
jest.mock("../../components/GuardianContactRestrictions", () => () => null);

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const LINK = { id: "tcl_1", trainer_user_id: "t1", trainer_name: "Tess", client_user_id: "o1", client_name: "Olive", state: "invited",
  version: 1, side: "client", can_accept: true, can_decline: true, can_withdraw: false, can_end: false };
const DASHBOARDS = [["the owner dashboard", OwnerDashboard], ["the guardian dashboard", GuardianDashboard]];

beforeEach(() => { jest.clearAllMocks(); });

test.each(DASHBOARDS)("on %s, a failed reload after connections were shown keeps them, marked 'Not refreshed since', with Try again", async (_name, Dashboard) => {
  let lists = 0;
  api.get.mockImplementation((url) => {
    if (url === "/trainer-authority/capabilities") return Promise.resolve({ data: { enabled: true } });
    if (url === "/trainer-authority/clients") return (lists += 1) === 2 ? Promise.reject(fail(503)) : Promise.resolve({ data: { links: [LINK] } });
    return Promise.reject(fail(404));
  });
  api.post.mockResolvedValue({ data: {} });
  render(<Dashboard />);
  fireEvent.click(await screen.findByTestId("trainer-connection-accept-tcl_1"));
  const stale = await screen.findByTestId("trainer-connections-stale");
  expect(stale).toHaveTextContent("Not refreshed since");
  expect(screen.getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Tess");
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.getByTestId("personal-dashboard-stand-in")).toBeInTheDocument();
});

test.each(DASHBOARDS)("on %s, a failed first read of the connections card stays hidden", async (_name, Dashboard) => {
  api.get.mockImplementation((url) => (url === "/trainer-authority/capabilities" ? Promise.resolve({ data: { enabled: true } })
    : Promise.reject(fail(503))));
  render(<Dashboard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/clients"));
  await new Promise((r) => setTimeout(r, 0));
  expect(screen.getByTestId("personal-dashboard-stand-in")).toBeInTheDocument();
  expect(screen.queryByTestId("trainer-connections-card")).toBeNull();
  expect(screen.queryByTestId("trainer-connections-read-failed")).toBeNull();
  expect(screen.queryByText("Trainer connections")).toBeNull();
});
