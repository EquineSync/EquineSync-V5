// G1 A11: the card asks once, calls logout-all, then signs this device out.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import SessionsCard from "./SessionsCard";

test("confirms, calls logout-all, then logs this device out", async () => {
  const logout = jest.fn().mockResolvedValue(undefined);
  useAuth.mockReturnValue({ logout });
  api.post.mockResolvedValue({ data: { ok: true } });
  render(<SessionsCard />);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("sessions-sign-out-everywhere"));
  fireEvent.click(screen.getByTestId("sessions-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/logout-all"));
  await waitFor(() => expect(logout).toHaveBeenCalled());
});

test("cancel backs out without a request", () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  render(<SessionsCard />);
  fireEvent.click(screen.getByTestId("sessions-sign-out-everywhere"));
  fireEvent.click(screen.getByTestId("sessions-cancel"));
  expect(screen.getByTestId("sessions-sign-out-everywhere")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
