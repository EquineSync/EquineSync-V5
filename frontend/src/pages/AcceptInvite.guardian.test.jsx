// Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): a rider under 18 with a login joins another barn only once
// a parent or guardian agrees. A waiting accept answers 409 with a sentence (an older page shows it as a refusal); this
// page reads the link again and shows the wait instead of the form, and a link already waiting opens on the wait.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AcceptInvite, { guardianWaitWords } from "./AcceptInvite";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: (s) => s }));

const INVITE = { email: "robin@example.com", role: "rider", full_name: "Robin", invited_by_name: "Admin",
  expires_at: "2026-12-31", status: "pending", barn: { name: "Willow Creek" } };
const WAITING = guardianWaitWords("Willow Creek");   // as core/guardian_first_joins.py waiting_sentence words it
const show = () => render(<MemoryRouter initialEntries={["/accept-invite?token=t1"]}><AcceptInvite /></MemoryRouter>);
const refused = (status, detail) => Promise.reject({ response: { status, data: { detail } } });
const submit = async () => {
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
};

beforeEach(() => jest.clearAllMocks());

test("the page's words match the server's", () => {
  expect(WAITING).toBe("We've asked your parent or guardian to agree before you join Willow Creek. "
    + "You'll join as soon as one of them agrees.");
});

test("an accept that waits for a guardian gives way to the wait", async () => {
  api.get.mockResolvedValueOnce({ data: INVITE }).mockResolvedValueOnce({ data: { ...INVITE, awaiting_guardian: true } });
  api.post.mockImplementation(() => refused(409, WAITING));
  show();
  await submit();
  const wait = await screen.findByTestId("invite-awaiting-guardian");
  expect(wait).toHaveTextContent("Awaiting Guardian");
  expect(wait).toHaveTextContent(WAITING);
  expect(screen.queryByTestId("accept-form")).toBeNull();
  expect(api.get).toHaveBeenLastCalledWith("/invites/verify?token=t1");
  expect(toast.error).not.toHaveBeenCalled();
});

test("a link already waiting opens on the wait", async () => {
  api.get.mockResolvedValue({ data: { ...INVITE, awaiting_guardian: true } });
  show();
  expect(await screen.findByTestId("invite-awaiting-guardian")).toHaveTextContent(WAITING);
  expect(screen.queryByTestId("accept-form")).toBeNull();
});

test("any other 409 is shown as before, and the form stays", async () => {
  api.get.mockResolvedValue({ data: INVITE });
  api.post.mockImplementation(() => refused(409, "Your age was recorded meanwhile. Accept the invitation again."));
  show();
  await submit();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Your age was recorded meanwhile. Accept the invitation again."));
  await waitFor(() => expect(screen.getByTestId("accept-form")).toBeTruthy());
  expect(screen.queryByTestId("invite-awaiting-guardian")).toBeNull();
});

test("with no guardian linked, the refusal says what to do", async () => {
  const none = "A parent or guardian needs to agree before you join Willow Creek, and none is linked to your account "
    + "yet. Ask the barn to link your parent or guardian, then accept the invitation again.";
  api.get.mockResolvedValue({ data: INVITE });
  api.post.mockImplementation(() => refused(403, none));
  show();
  await submit();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(none));
});
