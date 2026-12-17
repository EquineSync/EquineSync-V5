// FF-04-R001 (#1616): an invitation revoked after it was emailed stays revoked, and the invitee is told a safe way on:
// sign in if they already joined, or ask the person who invited them for a new invitation. The page never offers a
// way to reopen the old link itself.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import AcceptInvite from "./AcceptInvite";
import { api, tokens } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: (s) => s }));

const ASK = "If you've already joined, sign in. If not, ask the person who invited you to send a new invitation.";
const NO_LONGER_VALID = { code: "invitation_no_longer_valid",
  message: "This invitation can't be used now. If you've already joined, sign in. If not, ask the person who invited you to send a new one." };   // as backend/core/invite_acceptance.py sends it
const show = () => render(<MemoryRouter initialEntries={["/accept-invite?token=t1"]}><AcceptInvite /></MemoryRouter>);
const refused = (status, detail) => Promise.reject({ response: { status, data: { detail } } });

beforeEach(() => jest.clearAllMocks());

test("a revoked link says so and how to ask for a new invitation", async () => {
  api.get.mockImplementation(() => refused(410, "This invitation is revoked"));
  show();
  expect(await screen.findByText("This invitation is revoked")).toBeTruthy();
  expect(screen.getByTestId("invite-ask-again").textContent).toBe(ASK);
  expect(screen.queryByTestId("accept-form")).toBeNull();
});

test("a link that was never valid does not suggest asking again", async () => {
  api.get.mockImplementation(() => refused(404, "Invalid invitation link"));
  show();
  expect(await screen.findByText("Invalid invitation link")).toBeTruthy();
  expect(screen.queryByTestId("invite-ask-again")).toBeNull();
});

test("revoked while the form was open: the form gives way to the no-longer-valid answer", async () => {
  api.get.mockResolvedValue({ data: { email: "new@example.com", role: "horse_owner", full_name: "New",
    invited_by_name: "Admin", expires_at: "2026-12-01", barn: { name: "Barn" } } });
  api.post.mockImplementation(() => refused(410, NO_LONGER_VALID));
  show();
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(await screen.findByText(NO_LONGER_VALID.message)).toBeTruthy();
  expect(screen.queryByTestId("accept-form")).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
});

test("a link being accepted right now says to try again shortly, not to ask for a new invitation", async () => {
  api.get.mockImplementation(() => refused(409, "This invitation is being accepted right now. Try again in a few minutes."));
  show();
  expect(await screen.findByText("This invitation is being accepted right now. Try again in a few minutes.")).toBeTruthy();
  expect(screen.queryByTestId("invite-ask-again")).toBeNull();
});

test("opening a new link on the same page clears the old link's refusal", async () => {
  // The refusal belongs to the link that earned it: a replacement link, opened without leaving the page, shows its
  // own invitation, and a late answer for the old link can't bring the refusal back.
  let resolveOld;
  api.get.mockImplementation((url) => (url.includes("token=old")
    ? new Promise((_, reject) => { resolveOld = () => reject({ response: { status: 410, data: { detail: "This invitation is revoked" } } }); })
    : Promise.resolve({ data: { email: "new@example.com", role: "horse_owner", full_name: "New",
        invited_by_name: "Admin", expires_at: "2026-12-01", barn: { name: "Barn" } } })));
  function Open() { const go = useNavigate(); return <button onClick={() => go("/accept-invite?token=new")}>open new</button>; }
  render(<MemoryRouter initialEntries={["/accept-invite?token=old"]}><Routes>
    <Route path="/accept-invite" element={<><Open /><AcceptInvite /></>} />
  </Routes></MemoryRouter>);
  fireEvent.click(screen.getByText("open new"));
  expect(await screen.findByTestId("accept-form")).toBeTruthy();
  await act(async () => { resolveOld(); });
  expect(screen.queryByTestId("invite-error")).toBeNull();
  expect(screen.getByTestId("accept-form")).toBeTruthy();
});

const OPEN_INVITE = { data: { email: "new@example.com", role: "horse_owner", full_name: "New",
  invited_by_name: "Admin", expires_at: "2026-12-01", barn: { name: "Barn" } } };
function OpenNew() { const go = useNavigate(); return <button onClick={() => go("/accept-invite?token=new")}>open new</button>; }
const showOldThenNew = () => render(<MemoryRouter initialEntries={["/accept-invite?token=old"]}><Routes>
  <Route path="/accept-invite" element={<><OpenNew /><AcceptInvite /></>} />
</Routes></MemoryRouter>);

test("a refusal already on screen, and its guidance, are cleared when a new link opens", async () => {
  api.get.mockImplementation((url) => (url.includes("token=old") ? refused(410, "This invitation is revoked") : Promise.resolve(OPEN_INVITE)));
  showOldThenNew();
  expect(await screen.findByText("This invitation is revoked")).toBeTruthy();
  expect(screen.getByTestId("invite-ask-again")).toBeTruthy();
  fireEvent.click(screen.getByText("open new"));
  expect(await screen.findByTestId("accept-form")).toBeTruthy();
  expect(screen.queryByTestId("invite-error")).toBeNull();
  expect(screen.queryByTestId("invite-ask-again")).toBeNull();
});

test("a late no-longer-valid answer for the old link never replaces the new link's form", async () => {
  // Submitted on the old link, then a new link opened before the answer came back: the refusal was the old link's.
  api.get.mockImplementation(() => Promise.resolve(OPEN_INVITE));
  let refuseOld;
  api.post.mockImplementation(() => new Promise((_, reject) => {
    refuseOld = () => reject({ response: { status: 410, data: { detail: NO_LONGER_VALID } } }); }));
  showOldThenNew();
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(api.post.mock.calls[0][1].token).toBe("old");
  fireEvent.click(screen.getByText("open new"));
  await screen.findByTestId("accept-form");
  await act(async () => { refuseOld(); });
  expect(screen.queryByTestId("invite-error")).toBeNull();
  expect(screen.getByTestId("accept-form")).toBeTruthy();
});

test("any late answer for the old link shows nothing on the new link's form", async () => {
  // A wrong-password answer for the submitted (old) link, arriving after a new link was opened, is the old link's.
  api.get.mockImplementation(() => Promise.resolve(OPEN_INVITE));
  let refuseOld;
  api.post.mockImplementation(() => new Promise((_, reject) => {
    refuseOld = () => reject({ response: { status: 401, data: { detail: "Invalid email or password" } } }); }));
  showOldThenNew();
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  fireEvent.click(screen.getByText("open new"));
  await screen.findByTestId("accept-form");
  await act(async () => { refuseOld(); });
  expect(toast.error).not.toHaveBeenCalled();
  expect(screen.getByTestId("accept-form")).toBeTruthy();
});

test("a new link opened while the old one is being submitted starts with a fresh, usable form", async () => {
  api.get.mockImplementation(() => Promise.resolve(OPEN_INVITE));
  api.post.mockImplementation(() => new Promise(() => {}));   // the old link's answer never comes back here
  showOldThenNew();
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(screen.getByTestId("accept-submit").disabled).toBe(true);
  fireEvent.click(screen.getByText("open new"));
  await screen.findByTestId("accept-form");
  expect(screen.getByTestId("accept-submit").disabled).toBe(false);
  expect(screen.getByTestId("accept-password").value).toBe("");
  expect(screen.getByTestId("accept-confirm").value).toBe("");
});

test("a late success for the old link never signs this page in or leaves the new link", async () => {
  api.get.mockImplementation(() => Promise.resolve(OPEN_INVITE));
  let acceptOld;
  api.post.mockImplementation(() => new Promise((resolve) => {
    acceptOld = () => resolve({ data: { token: "t", refresh_token: "r", user: { id: "old" } } }); }));
  showOldThenNew();
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  fireEvent.click(screen.getByText("open new"));
  await screen.findByTestId("accept-form");
  await act(async () => { acceptOld(); });
  expect(tokens.set).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByTestId("accept-form")).toBeTruthy();
});

test("a late answer belongs to the opening of the link it was sent from, even when that link is opened again", async () => {
  // Old, then new, then old again while the first submit is still out: its answer was the first opening's. A second
  // submit on the reopened link is still out when it comes back, and the first answer must not end it.
  api.get.mockImplementation(() => Promise.resolve(OPEN_INVITE));
  const refusals = [];
  api.post.mockImplementation(() => new Promise((_, reject) => {
    refusals.push(() => reject({ response: { status: 401, data: { detail: "Invalid email or password" } } })); }));
  const refuseFirst = () => refusals[0]();
  function Open({ to }) { const go = useNavigate(); return <button onClick={() => go(`/accept-invite?token=${to}`)}>{`open ${to}`}</button>; }
  render(<MemoryRouter initialEntries={["/accept-invite?token=old"]}><Routes>
    <Route path="/accept-invite" element={<><Open to="new" /><Open to="old" /><AcceptInvite /></>} />
  </Routes></MemoryRouter>);
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  fireEvent.click(screen.getByText("open new"));
  await screen.findByTestId("accept-form");
  fireEvent.click(screen.getByText("open old"));
  await screen.findByTestId("accept-form");
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(screen.getByTestId("accept-submit").disabled).toBe(true);
  await act(async () => { refuseFirst(); });
  expect(toast.error).not.toHaveBeenCalled();
  expect(screen.getByTestId("accept-submit").disabled).toBe(true);   // the second submit is still out
  await act(async () => { refusals[1](); });
  expect(toast.error).toHaveBeenCalledWith("Invalid email or password");
  expect(screen.getByTestId("accept-submit").disabled).toBe(false);
});

test("a late success after the page was left never signs in or navigates", async () => {
  api.get.mockImplementation(() => Promise.resolve(OPEN_INVITE));
  let acceptLate;
  api.post.mockImplementation(() => new Promise((resolve) => {
    acceptLate = () => resolve({ data: { token: "t", refresh_token: "r", user: { id: "u" } } }); }));
  const { unmount } = show();
  fireEvent.change(await screen.findByTestId("accept-password"), { target: { value: "longenough1" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  unmount();
  await act(async () => { acceptLate(); });
  expect(tokens.set).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
});
