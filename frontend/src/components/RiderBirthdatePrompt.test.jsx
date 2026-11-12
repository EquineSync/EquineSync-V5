import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import RiderBirthdatePrompt from "./RiderBirthdatePrompt";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

test("nothing shows unless /auth/me asks for a date of birth", () => {
  useAuth.mockReturnValue({ user: { id: "u1", role: "rider" }, refreshMe: jest.fn() });
  render(<RiderBirthdatePrompt />);
  expect(screen.queryByTestId("rider-birthdate-prompt")).not.toBeInTheDocument();
});

test("a rider with no age saves a date of birth and the account is re-read", async () => {
  const refreshMe = jest.fn();
  useAuth.mockReturnValue({ user: { id: "u1", role: "rider", needs_birthdate: true }, refreshMe });
  api.post.mockResolvedValue({ data: { ok: true, minor_status: "adult" } });
  render(<RiderBirthdatePrompt />);
  expect(screen.getByTestId("rider-birthdate-prompt")).toHaveTextContent("Add your date of birth");
  fireEvent.change(screen.getByTestId("rider-birthdate-input"), { target: { value: "1990-05-06" } });
  fireEvent.click(screen.getByTestId("rider-birthdate-save"));
  await waitFor(() => expect(refreshMe).toHaveBeenCalled());
  expect(api.post).toHaveBeenCalledWith("/me/birthdate", { birthdate: "1990-05-06" });
});
