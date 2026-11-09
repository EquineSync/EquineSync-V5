// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): the sign-up page asks every role for a date of birth
// when the server's profile-type catalog says the switch is on; with it off only riders are asked, as on main.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup, { SignupError } from "./Signup";
import { CHILD_REFUSAL, GUARDIAN_SIGNUP, TEEN_REFUSAL } from "../lib/signupBirthdate";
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

test("switch on: a date under 18 is refused on the first step, naming who can act, and Continue stays off", async () => {
  jest.useFakeTimers("modern");
  jest.setSystemTime(new Date(2026, 10, 9));          // 9 Nov 2026: 2011-06-01 is 15, 2018-05-01 is 8
  try {
    serve(true);
    show();
    const field = await screen.findByTestId("signup-birthdate");
    fireEvent.change(field, { target: { value: "2011-06-01" } });
    expect(screen.getByTestId("signup-age-refusal")).toHaveTextContent(TEEN_REFUSAL);
    expect(screen.getByTestId("signup-age-refusal-next")).toHaveAttribute("href", GUARDIAN_SIGNUP.path);
    expect(screen.getByTestId("signup-step-next")).toBeDisabled();
    fireEvent.change(field, { target: { value: "2018-05-01" } });
    expect(screen.getByTestId("signup-age-refusal")).toHaveTextContent(CHILD_REFUSAL);
    fireEvent.change(field, { target: { value: "1985-03-04" } });
    expect(screen.queryByTestId("signup-age-refusal")).toBeNull();
  } finally {
    jest.useRealTimers();
  }
});

test("a refusal from the server shows its words and the next step it names", () => {
  render(<SignupError err={TEEN_REFUSAL} next={GUARDIAN_SIGNUP} />);
  expect(screen.getByTestId("signup-error")).toHaveTextContent(TEEN_REFUSAL);
  expect(screen.getByTestId("signup-error-next")).toHaveAttribute("href", GUARDIAN_SIGNUP.path);
});
