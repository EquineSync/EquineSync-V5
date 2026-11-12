// The legal page promises in-app deletion; an owner who decides not to pay can leave from a screen (lead, 12 Nov 2026).
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, tokens } from "../lib/api";
import DeleteAccount from "./DeleteAccount";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() }, tokens: { clear: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const show = (logout = jest.fn().mockResolvedValue(true)) => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", payment_required: true }, logout });
  render(
    <MemoryRouter initialEntries={["/settings/delete-account"]}>
      <Routes>
        <Route path="/settings/delete-account" element={<DeleteAccount />} />
        <Route path="/login" element={<div>Sign in page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  return logout;
};

beforeEach(() => { jest.clearAllMocks(); });

test("delete stays disabled until the person types DELETE", () => {
  show();
  const button = screen.getByRole("button", { name: /Delete my account/ });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Type DELETE to confirm"), { target: { value: "delete" } });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Type DELETE to confirm"), { target: { value: "DELETE" } });
  expect(button).toBeEnabled();
});

test("deleting confirms to the server, signs out on this device and goes to sign in", async () => {
  api.post.mockResolvedValue({ data: { ok: true } });
  const logout = show();
  fireEvent.change(screen.getByLabelText("Type DELETE to confirm"), { target: { value: "DELETE" } });
  fireEvent.click(screen.getByRole("button", { name: /Delete my account/ }));
  expect(await screen.findByText("Sign in page")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/account/delete", { confirm: true });
  expect(logout).toHaveBeenCalledTimes(1);
  expect(tokens.clear).toHaveBeenCalled();
});

test("a sign-out that fails after deletion still clears this device and leaves", async () => {
  api.post.mockResolvedValue({ data: { ok: true } });
  show(jest.fn().mockRejectedValue(new Error("gone")));
  fireEvent.change(screen.getByLabelText("Type DELETE to confirm"), { target: { value: "DELETE" } });
  fireEvent.click(screen.getByRole("button", { name: /Delete my account/ }));
  expect(await screen.findByText("Sign in page")).toBeInTheDocument();
  expect(tokens.clear).toHaveBeenCalled();
});

test("a refusal is shown in the server's words and the person stays signed in", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "sole_barn_admin", message: "This account is the only admin/owner on its barn." } } } });
  const logout = show();
  fireEvent.change(screen.getByLabelText("Type DELETE to confirm"), { target: { value: "DELETE" } });
  fireEvent.click(screen.getByRole("button", { name: /Delete my account/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This account is the only admin/owner on its barn.");
  expect(logout).not.toHaveBeenCalled();
  expect(tokens.clear).not.toHaveBeenCalled();
  expect(screen.queryByText("Sign in page")).not.toBeInTheDocument();
});
