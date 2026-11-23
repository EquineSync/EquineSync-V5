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


test("a new provisioned user reviews unchecked documents before continuing to MFA", async () => {
  mockLogin.mockRejectedValueOnce({ response: { data: { detail: {
    code: "legal_acceptance_required", message: "Review both documents.",
  } } } }).mockResolvedValue({ mfa_required: true, challenge: "provisioned" });
  render(<MemoryRouter><Login /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: "admin@example.test" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  expect(await screen.findByTestId("login-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("login-accept-privacy")).not.toBeChecked();
  fireEvent.click(screen.getByTestId("login-accept-terms"));
  fireEvent.click(screen.getByTestId("login-accept-privacy"));
  fireEvent.click(screen.getByTestId("login-submit"));
  await screen.findByTestId("login-mfa");
  expect(mockLogin).toHaveBeenLastCalledWith("admin@example.test", "securepass1",
    { accept_terms: true, accept_privacy: true, terms_version: "2026-09-14", privacy_version: "2026-09-14" });
});

test("published documents changing during MFA returns to both unchecked choices", async () => {
  const changed = { response: { data: { detail: { code: "legal_acceptance_required", message: "Review both documents again." } } } };
  mockLogin.mockRejectedValueOnce(changed).mockResolvedValueOnce({ mfa_required: true, challenge: "stale" })
    .mockResolvedValueOnce({ mfa_required: true, challenge: "fresh" });
  mockVerifyMfa.mockRejectedValueOnce(changed).mockResolvedValueOnce({ id: "u1", role: "barn_manager" });
  render(<MemoryRouter><Login /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  fireEvent.click(await screen.findByTestId("login-accept-terms"));
  fireEvent.click(screen.getByTestId("login-accept-privacy"));
  fireEvent.click(screen.getByTestId("login-submit"));
  fireEvent.change(await screen.findByTestId("login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  expect(await screen.findByTestId("login-accept-terms")).not.toBeChecked();
  expect(screen.getByTestId("login-accept-privacy")).not.toBeChecked();
  expect(screen.queryByTestId("login-mfa-code")).toBeNull();
  expect(screen.getByTestId("login-submit")).toBeDisabled();
  fireEvent.click(screen.getByTestId("login-accept-terms"));
  fireEvent.click(screen.getByTestId("login-accept-privacy"));
  fireEvent.click(screen.getByTestId("login-submit"));
  const freshCode = await screen.findByTestId("login-mfa-code");
  expect(freshCode).toHaveValue("");
  fireEvent.change(freshCode, { target: { value: "654321" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenLastCalledWith("fresh", "654321", true));
});
