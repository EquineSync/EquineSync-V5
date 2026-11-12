import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import Login from "./Login";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
const mockLogin = jest.fn();
const mockVerifyMfa = jest.fn();
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ login: mockLogin, verifyMfa: mockVerifyMfa, user: null }),
}));
jest.mock("../components/Logo", () => ({ Logo: () => <span>Logo</span> }));

const accepted = "Request accepted. If an account exists for that email, check your inbox for password reset instructions.";
const failed = "We couldn't confirm your reset request. Please try again.";
const failures = [
  ["transport", new TypeError("synthetic private transport detail")],
  ["timeout", { code: "ECONNABORTED", message: "synthetic private timeout" }],
  ["429", { response: { status: 429, data: { detail: "synthetic private rate detail" } } }],
  ["503", { response: { status: 503, data: { detail: "synthetic private server detail" } } }],
];

function openRecovery(email = "known@example.test") {
  render(<MemoryRouter><Login /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: email } });
  fireEvent.click(screen.getByTestId("forgot-password-link"));
  return screen.getByTestId("forgot-email").closest("form");
}

let network;
beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockReset();
  network = jest.spyOn(XMLHttpRequest.prototype, "open").mockImplementation(() => {
    throw new Error("Unexpected network request in mocked recovery test");
  });
});
afterEach(() => {
  expect(network).not.toHaveBeenCalled();
  network.mockRestore();
  expect(mockLogin).not.toHaveBeenCalled();
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

test.each(["known", "unknown"])("accepted %s account request uses generic acceptance, not a delivery guarantee", async (account) => {
  api.post.mockResolvedValue({ status: 202, data: { detail: `private ${account} response` } });
  const form = openRecovery(`${account}@example.test`);
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByTestId("forgot-sent")).toHaveTextContent(accepted);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByText(/on its way|private .* response/i)).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/auth/forgot-password", { email: `${account}@example.test` });
});

describe.each(["known", "unknown"])("%s account failure", (account) => {
  test.each(failures)("%s rejection retains input and settles loading without claiming sent or automatically retrying", async (_name, error) => {
    api.post.mockRejectedValue(error);
    const form = openRecovery(`${account}@example.test`);
    await act(async () => { fireEvent.submit(form); });
    expect(screen.queryByTestId("forgot-sent")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(failed);
    expect(screen.getByTestId("forgot-email")).toHaveValue(`${account}@example.test`);
    expect(screen.getByTestId("forgot-submit")).toBeEnabled();
    expect(screen.queryByText(/synthetic private/)).not.toBeInTheDocument();
    await act(async () => {});
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

test("pending recovery prevents synchronous duplicate submits and panel resets until it settles", async () => {
  let resolve;
  api.post.mockImplementation(() => new Promise((done) => { resolve = done; }));
  const form = openRecovery();
  act(() => { fireEvent.submit(form); fireEvent.submit(form); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("forgot-submit")).toBeDisabled();
  expect(screen.getByTestId("forgot-submit")).toHaveTextContent("Sending…");
  expect(screen.getByTestId("forgot-password-link")).toBeDisabled();
  fireEvent.click(screen.getByTestId("forgot-password-link"));
  expect(screen.getByTestId("forgot-email")).toHaveValue("known@example.test");
  expect(screen.queryByTestId("forgot-sent")).not.toBeInTheDocument();
  await act(async () => { resolve({ status: 202 }); });
  expect(screen.getByTestId("forgot-sent")).toHaveTextContent(accepted);
  expect(screen.getByTestId("forgot-password-link")).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a deliberate corrected retry clears the generic failure and can be accepted", async () => {
  let resolve;
  api.post.mockRejectedValueOnce(failures[0][1])
    .mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  const form = openRecovery();
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByRole("alert")).toHaveTextContent(failed);
  fireEvent.change(screen.getByTestId("forgot-email"), { target: { value: "corrected@example.test" } });
  fireEvent.click(screen.getByTestId("forgot-submit"));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByTestId("forgot-submit")).toBeDisabled();
  expect(api.post).toHaveBeenNthCalledWith(2, "/auth/forgot-password", { email: "corrected@example.test" });
  await act(async () => { resolve({ status: 202 }); });
  expect(screen.getByTestId("forgot-sent")).toHaveTextContent(accepted);
  expect(api.post).toHaveBeenCalledTimes(2);
});

// FF-03-R007: a limit that names its wait says so, known or unknown address alike; the address stays in the box.
test.each([
  ["the server's words", { response: { status: 429, data: { detail: "Too many recovery requests for this address. Try again in 12 minutes." } } },
   "Too many recovery requests for this address. Try again in 12 minutes."],
  ["Retry-After alone", { response: { status: 429, headers: { "retry-after": "45" }, data: {} } }, "Too many requests. Try again in 45 seconds."],
])("a limited request names the wait from %s", async (_how, error, words) => {
  api.post.mockRejectedValue(error);
  const form = openRecovery("someone@example.test");
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByRole("alert")).toHaveTextContent(words);
  expect(screen.getByTestId("forgot-email")).toHaveValue("someone@example.test");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("with the server's link lifetime, the sent words add which email to use and how long a link lasts", async () => {
  api.post.mockResolvedValue({ status: 200, data: { ok: true, message: "server words", link_lasts_hours: 1 } });
  const form = openRecovery("anyone@example.test");
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByTestId("forgot-sent").textContent.trim()).toBe(
    `${accepted} Use the most recent email from us: a reset link lasts 1 hour.`);
  expect(screen.queryByText(/server words/)).not.toBeInTheDocument();
});

test("without it (the server's switch off), the sent words are exactly today's", async () => {
  api.post.mockResolvedValue({ status: 200, data: { ok: true, message: "server words" } });
  const form = openRecovery("anyone@example.test");
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByTestId("forgot-sent").textContent.trim()).toBe(accepted);
});
