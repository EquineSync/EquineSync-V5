// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): accepting an invitation as a new account asks every
// role for a date of birth when the invite says the switch is on; with it off only a rider invite asks, as on main.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AcceptInvite from "./AcceptInvite";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: (...a) => mockCalls.push(["setSession", ...a]), refreshMe: () => mockCalls.push(["refreshMe"]) }) }));
const mockCalls = [];
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() }, fmtDate: (s) => s }));

const invite = (birthdate_required) => ({ data: { email: "new@example.com", role: "horse_owner", full_name: "New",
  invited_by_name: "Admin", expires_at: "2026-12-01", barn: { name: "Barn" }, birthdate_required } });
const show = () => render(<MemoryRouter initialEntries={["/accept-invite?token=t1"]}><AcceptInvite /></MemoryRouter>);

test("switch on: an owner invitation asks for the date and sends it", async () => {
  api.get.mockResolvedValue(invite(true));
  api.post.mockResolvedValue({ data: { token: "a", refresh_token: "r", user: {} } });
  show();
  const field = await screen.findByTestId("accept-birthdate");
  fireEvent.change(field, { target: { value: "1985-03-04" } });
  fireEvent.change(screen.getByTestId("accept-password"), { target: { value: "longenough1" } });
  const confirm = screen.getAllByDisplayValue("").find((el) => el.type === "password");
  fireEvent.change(confirm, { target: { value: "longenough1" } });
  fireEvent.submit(screen.getByTestId("accept-form"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({ birthdate: "1985-03-04" });
  // The account is read in full once the person is signed in: the answer to the invitation leaves out what the app asks first.
  await waitFor(() => expect(mockCalls).toEqual([["setSession", {}], ["refreshMe"]]));
});

test("switch off: an owner invitation does not ask, as on main", async () => {
  api.get.mockResolvedValue(invite(false));
  show();
  await screen.findByTestId("accept-form");
  expect(screen.queryByTestId("accept-birthdate")).toBeNull();
});
