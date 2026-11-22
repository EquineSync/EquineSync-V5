import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../lib/api";
import AcceptInvite from "./AcceptInvite";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: () => "November 21",
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn() }) }));

beforeEach(() => {
  api.get.mockResolvedValue({ data: { role: "trainer", email: "trainer@example.com", full_name: "Trainer" } });
  api.post.mockResolvedValue({ data: { user: {}, token: "synthetic", refresh_token: "synthetic" } });
});

test("invitees see both versioned texts, and each choice is sent to the server", async () => {
  render(<MemoryRouter initialEntries={["/accept-invite?token=synthetic"]}><AcceptInvite /></MemoryRouter>);
  const submit = await screen.findByTestId("accept-submit");
  expect(submit).toBeDisabled();
  expect(screen.getByTestId("invite-accept-privacy")).toBeRequired();
  expect(screen.getByTestId("invite-accept-terms")).toBeRequired();
  expect(screen.getByTestId("invite-terms-link")).toHaveAttribute("href", "/terms");
  expect(screen.getByTestId("invite-privacy-link")).toHaveAttribute("href", "/privacy");
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "synthetic-password" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByTestId("invite-accept-privacy"));
  expect(submit).toBeDisabled();
  fireEvent.click(screen.getByTestId("invite-accept-terms"));
  fireEvent.submit(screen.getByTestId("accept-form"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites/accept", expect.objectContaining({
    accept_privacy: true, accept_terms: true, token: "synthetic", terms_version: "2026-09-14", privacy_version: "2026-09-14",
  })));
});

test("a rider can use the guardian's recorded agreement without signing for the guardian", async () => {
  render(<MemoryRouter initialEntries={["/accept-invite?token=synthetic"]}><AcceptInvite /></MemoryRouter>);
  await screen.findByTestId("accept-submit");
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "synthetic-password" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /my guardian/ }));
  fireEvent.submit(screen.getByTestId("accept-form"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites/accept", {
    password: "synthetic-password", token: "synthetic", full_name: "Trainer",
  }));
});

test("an existing rider can supply a missing birthdate after signing in to a non-rider invitation", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { detail: {
    code: "invite_birthdate_required", message: "Enter your date of birth.",
  } } } });
  render(<MemoryRouter initialEntries={["/accept-invite?token=synthetic"]}><AcceptInvite /></MemoryRouter>);
  await screen.findByTestId("accept-submit");
  expect(screen.queryByTestId("accept-birthdate")).toBeNull();
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "synthetic-password" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByTestId("invite-accept-terms"));
  fireEvent.click(screen.getByTestId("invite-accept-privacy"));
  fireEvent.submit(screen.getByTestId("accept-form"));
  fireEvent.change(await screen.findByTestId("accept-birthdate"), { target: { value: "1988-07-09" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/invites/accept", expect.objectContaining({
    accept_terms: true, accept_privacy: true, birthdate: "1988-07-09",
  })));
});


test("an invitation keeps its retry instructions visible and clears choices after a new publication", async () => {
  const message = "Reload to review the newly published documents.";
  api.post.mockRejectedValueOnce({ response: { data: { detail: { code: "legal_versions_changed", message } } } });
  render(<MemoryRouter initialEntries={["/accept-invite?token=synthetic"]}><AcceptInvite /></MemoryRouter>);
  const submit = await screen.findByTestId("accept-submit");
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "synthetic-password" } });
  fireEvent.change(screen.getByTestId("accept-confirm"), { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByTestId("invite-accept-terms"));
  fireEvent.click(screen.getByTestId("invite-accept-privacy"));
  fireEvent.submit(screen.getByTestId("accept-form"));
  expect(await screen.findByRole("status")).toHaveTextContent(message);
  expect(screen.getByTestId("invite-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("invite-accept-privacy")).not.toBeChecked();
  expect(submit).toBeDisabled();
});
