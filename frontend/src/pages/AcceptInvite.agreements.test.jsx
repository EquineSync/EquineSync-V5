import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../lib/api";
import AcceptInvite from "./AcceptInvite";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: () => "November 21",
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));

const invite = () => render(<MemoryRouter initialEntries={["/accept-invite?token=synthetic"]}><AcceptInvite /></MemoryRouter>);
const submit = () => fireEvent.submit(screen.getByTestId("accept-form"));
async function credentials() {
  await screen.findByTestId("accept-password");
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "synthetic-password" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "synthetic-password" } });
}
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue({ data: { role: "trainer", email: "trainer@example.com", full_name: "Trainer" } });
  api.post.mockImplementation((_, body) => Promise.resolve(body.agreement_preview
    ? { data: { agreement_actor: "self" } } : { data: { user: {}, token: "synthetic", refresh_token: "synthetic" } }));
});

test("an adult sees both required editions and no guardian option after the read-only preview", async () => {
  invite(); await credentials();
  expect(screen.queryByTestId("invite-accept-terms")).toBeNull();
  expect(screen.queryByText(/authorized guardian/i)).toBeNull();
  submit();
  const terms = await screen.findByTestId("invite-accept-terms");
  expect(terms).toBeRequired();
  expect(screen.getByTestId("invite-accept-privacy")).toBeRequired();
  expect(screen.getByTestId("invite-terms-link")).toHaveAttribute("href", "/terms");
  expect(screen.getByTestId("invite-privacy-link")).toHaveAttribute("href", "/privacy");
  expect(screen.queryByText(/authorized guardian/i)).toBeNull();
  fireEvent.click(terms); expect(screen.getByTestId("accept-submit")).toBeDisabled();
  fireEvent.click(screen.getByTestId("invite-accept-privacy")); submit();
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/invites/accept", expect.objectContaining({
    accept_terms: true, accept_privacy: true, terms_version: "2026-09-14", privacy_version: "2026-09-14",
  })));
});

test("the protected rider sees the neutral guardian path only after the preview", async () => {
  api.post.mockResolvedValueOnce({ data: { agreement_actor: "guardian" } });
  invite(); await credentials(); submit();
  expect(await screen.findByText(/needs an authorized guardian/)).toBeVisible();
  expect(screen.queryByTestId("invite-accept-terms")).toBeNull();
  expect(screen.getByRole("button", { name: "Request or check guardian review" })).toBeVisible();
  submit();
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/invites/accept", {
    token: "synthetic", password: "synthetic-password", full_name: "Trainer",
  }));
});

test("a missing rider birthdate can be supplied before reviewing the invitation", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { detail: {
    code: "invite_birthdate_required", message: "Enter your date of birth.",
  } } } });
  invite(); await credentials();
  expect(screen.queryByTestId("accept-birthdate")).toBeNull();
  submit();
  fireEvent.change(await screen.findByTestId("accept-birthdate"), { target: { value: "1988-07-09" } });
  submit(); await screen.findByTestId("invite-accept-terms");
  expect(api.post).toHaveBeenLastCalledWith("/invites/accept", expect.objectContaining({
    birthdate: "1988-07-09", agreement_preview: true,
  }));
});

test("newly published documents clear both choices and show a visible retry instruction", async () => {
  invite(); await credentials(); submit();
  fireEvent.click(await screen.findByTestId("invite-accept-terms"));
  fireEvent.click(screen.getByTestId("invite-accept-privacy"));
  const message = "Reload to review the newly published documents.";
  api.post.mockRejectedValueOnce({ response: { data: { detail: { code: "legal_versions_changed", message } } } });
  submit();
  expect(await screen.findByRole("status")).toHaveTextContent(message);
  expect(screen.getByTestId("invite-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("invite-accept-privacy")).not.toBeChecked();
  expect(screen.getByTestId("accept-submit")).toBeDisabled();
});
