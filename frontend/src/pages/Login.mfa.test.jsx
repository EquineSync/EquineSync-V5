// G1 WS-E (ES-FEAT-IDENTITY-004): the sign-in page asks for the code when the account has a second factor.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { get: jest.fn(), set: jest.fn() } }));
const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ ...jest.requireActual("react-router-dom"), useNavigate: () => mockNavigate }));
const mockLogin = jest.fn();
const mockVerifyMfa = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ login: mockLogin, verifyMfa: mockVerifyMfa, user: null }) }));
import Login from "./Login";

test("a challenge turns the form into the code step, then the code signs in", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal" });
  mockVerifyMfa.mockResolvedValue({ id: "u1", role: "barn_manager" });
  render(<MemoryRouter><Login /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  expect(await screen.findByTestId("login-mfa")).toBeInTheDocument();
  expect(mockNavigate).not.toHaveBeenCalled();
  expect(screen.getByTestId("login-submit")).toBeDisabled();
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal", "123456", true));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalled());
});


test("unticking remember-this-device sends false", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal" });
  mockVerifyMfa.mockResolvedValue({ id: "u1", role: "barn_manager" });
  render(<MemoryRouter><Login /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  expect(await screen.findByTestId("login-mfa-remember")).toBeChecked();
  fireEvent.click(screen.getByTestId("login-mfa-remember"));
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "654321" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal", "654321", false));
});

// Sitting 15: a platform role is never remembered (P01-D), and the challenge now says so (can_remember_device).
// The box is hidden when it says no; it shows, ticked, when it says yes or when an older server sends nothing.
async function toCodeStep(challenge) {
  mockLogin.mockClear(); mockVerifyMfa.mockClear(); mockNavigate.mockClear();
  mockLogin.mockResolvedValue(challenge);
  mockVerifyMfa.mockResolvedValue({ id: "u1", role: "barn_manager" });
  render(<MemoryRouter><Login /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  expect(await screen.findByTestId("login-mfa")).toBeInTheDocument();
}

test("an account the server never remembers gets no remember-this-device box, and the code goes with false", async () => {
  await toCodeStep({ mfa_required: true, challenge: "chal", can_remember_device: false });
  expect(screen.queryByTestId("login-mfa-remember")).toBeNull();
  expect(screen.queryByText("Remember this device for 30 days")).toBeNull();
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "111222" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal", "111222", false));
});

test.each([["says it can", { can_remember_device: true }], ["sends no field (an older server)", {}]])(
  "the remember-this-device box shows, ticked, when the server %s", async (_name, field) => {
    await toCodeStep({ mfa_required: true, challenge: "chal", ...field });
    expect(screen.getByTestId("login-mfa-remember")).toBeChecked();
    expect(screen.getByText("Remember this device for 30 days")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "333444" } });
    fireEvent.click(screen.getByTestId("login-submit"));
    await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal", "333444", true));
  });
