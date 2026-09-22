// The admin portal topbar signs the platform user out and returns to the admin sign-in.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ ...jest.requireActual("react-router-dom"), useNavigate: () => mockNavigate }));
const mockLogout = jest.fn().mockResolvedValue(undefined);
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ logout: mockLogout }) }));
import AdminTopbar from "./AdminTopbar";

test("sign out ends the session and lands on the admin sign-in", async () => {
  render(<AdminTopbar user={{ full_name: "Rian Ray", email: "rian@equine-sync.com", platform_role: "super_admin" }} />);
  expect(screen.getByTestId("admin-topbar-identity")).toHaveTextContent("super_admin");
  fireEvent.click(screen.getByTestId("admin-topbar-sign-out"));
  await waitFor(() => expect(mockLogout).toHaveBeenCalled());
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/login", { replace: true }));
});
