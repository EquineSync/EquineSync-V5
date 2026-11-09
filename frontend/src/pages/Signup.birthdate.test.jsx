// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): the sign-up page asks every role for a date of birth
// when the server's profile-type catalog says the switch is on; with it off only riders are asked, as on main.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const serve = (required) => api.get.mockImplementation((url) => Promise.resolve({
  data: url === "/auth/signup/profile-types" ? { profile_types: [], birthdate_required: required } : [] }));
const show = () => render(<MemoryRouter initialEntries={["/signup?role=horse_owner"]}><Signup /></MemoryRouter>);

test("switch on: a horse owner is asked for a date of birth, with the every-account words", async () => {
  serve(true);
  show();
  expect(await screen.findByTestId("signup-birthdate")).toBeInTheDocument();
  expect(screen.getByTestId("signup-birthdate-hint")).toHaveTextContent("Every account gives a date of birth.");
});

test("switch off: a horse owner is not asked, as on main", async () => {
  serve(false);
  show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/auth/signup/profile-types"));
  expect(screen.queryByTestId("signup-birthdate")).toBeNull();
});
