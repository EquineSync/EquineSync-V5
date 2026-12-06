// FF-01-R006 (R006-1c-5): on the Trainer connections page, the card keeps its connections when its reload fails,
// marked.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states".
// The cards' rules (the lead, 23 and 24 Nov 2026): a failed refresh never wipes the rows shown (they stay, "Not
// refreshed since <time>", with Try again).
// The real page and the real card.
import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import TrainerConnections from "./TrainerConnections";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner" } }) }));

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const LINK = { id: "tcl_1", trainer_user_id: "t1", trainer_name: "Tess", client_user_id: "o1", client_name: "Olive", state: "invited",
  version: 1, side: "client", can_accept: true, can_decline: true, can_withdraw: false, can_end: false };

beforeEach(() => { jest.clearAllMocks(); });

test("the connections card's failed reload on the Trainer connections page keeps them, marked 'Not refreshed since', with Try again", async () => {
  let lists = 0;
  api.get.mockImplementation((url) => {
    if (url === "/trainer-authority/capabilities") return Promise.resolve({ data: { enabled: true } });
    if (url === "/trainer-authority/clients") return (lists += 1) === 2 ? Promise.reject(fail(503)) : Promise.resolve({ data: { links: [LINK] } });
    return Promise.reject(fail(404));
  });
  api.post.mockResolvedValue({ data: {} });
  render(<TrainerConnections />);
  fireEvent.click(await screen.findByTestId("trainer-connection-decline-tcl_1"));
  const stale = await screen.findByTestId("trainer-connections-stale");
  expect(stale).toHaveTextContent("Not refreshed since");
  expect(within(screen.getByTestId("trainer-connections-page")).getByTestId("trainer-connection-tcl_1")).toHaveTextContent("Tess");
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith("Declined.");
});
