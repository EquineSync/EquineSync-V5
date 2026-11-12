import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import VerifyEmail from "./VerifyEmail";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
jest.mock("../components/Logo", () => ({ Logo: () => <span>Logo</span> }));
const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"), useNavigate: () => mockNavigate,
}));

const accepted = "Request accepted. If an account exists and is unverified, check your inbox for verification instructions.";
const failed = "We couldn't confirm your verification request. Please try again.";
const failures = [
  ["transport", new TypeError("synthetic private transport detail")],
  ["timeout", { code: "ECONNABORTED", message: "synthetic private timeout" }],
  ["429", { response: { status: 429, data: { detail: "synthetic private rate detail" } } }],
  ["503", { response: { status: 503, data: { detail: "synthetic private server detail" } } }],
];

function openResend(email = "known@example.test") {
  render(<MemoryRouter initialEntries={["/verify-email"]}><VerifyEmail /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("verify-resend-email"), { target: { value: email } });
  return screen.getByTestId("verify-resend-form");
}

let network;
beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockReset();
  network = jest.spyOn(XMLHttpRequest.prototype, "open").mockImplementation(() => {
    throw new Error("Unexpected network request in mocked verification test");
  });
});
afterEach(() => {
  expect(network).not.toHaveBeenCalled();
  network.mockRestore();
});

test.each(["known-unverified", "known-verified", "unknown"])("accepted %s request uses generic acceptance, not a delivery guarantee", async (account) => {
  api.post.mockResolvedValue({ status: 202, data: { detail: `private ${account} response` } });
  const form = openResend(`${account}@example.test`);
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByTestId("verify-resent")).toHaveTextContent(accepted);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByText(/on its way|private .* response/i)).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/auth/resend-verification", { email: `${account}@example.test` });
  expect(screen.getByTestId("verify-error")).toHaveTextContent("This verification link is missing its token.");
  expect(screen.queryByTestId("verify-success")).not.toBeInTheDocument();
});

describe.each(["known", "unknown"])("%s account failure", (account) => {
  test.each(failures)("%s rejection retains input and settles loading without claiming sent or automatically retrying", async (_name, error) => {
    api.post.mockRejectedValue(error);
    const form = openResend(`${account}@example.test`);
    await act(async () => { fireEvent.submit(form); });
    expect(screen.queryByTestId("verify-resent")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(failed);
    expect(screen.getByTestId("verify-resend-email")).toHaveValue(`${account}@example.test`);
    expect(screen.getByTestId("verify-resend-submit")).toBeEnabled();
    expect(screen.queryByText(/synthetic private/)).not.toBeInTheDocument();
    expect(screen.getByTestId("verify-error")).toHaveTextContent("This verification link is missing its token.");
    await act(async () => {});
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

test("pending resend prevents synchronous duplicate submits until it settles", async () => {
  let resolve;
  api.post.mockImplementation(() => new Promise((done) => { resolve = done; }));
  const form = openResend();
  act(() => { fireEvent.submit(form); fireEvent.submit(form); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("verify-resend-submit")).toBeDisabled();
  expect(screen.getByTestId("verify-resend-submit")).toHaveTextContent("Sending…");
  expect(screen.queryByTestId("verify-resent")).not.toBeInTheDocument();
  await act(async () => { resolve({ status: 202 }); });
  expect(screen.getByTestId("verify-resent")).toHaveTextContent(accepted);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a deliberate corrected retry clears the generic failure and can be accepted", async () => {
  let resolve;
  api.post.mockRejectedValueOnce(failures[0][1])
    .mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  const form = openResend();
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByRole("alert")).toHaveTextContent(failed);
  fireEvent.change(screen.getByTestId("verify-resend-email"), { target: { value: "corrected@example.test" } });
  fireEvent.click(screen.getByTestId("verify-resend-submit"));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByTestId("verify-resend-submit")).toBeDisabled();
  expect(api.post).toHaveBeenNthCalledWith(2, "/auth/resend-verification", { email: "corrected@example.test" });
  await act(async () => { resolve({ status: 202 }); });
  expect(screen.getByTestId("verify-resent")).toHaveTextContent(accepted);
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("token verification still runs once in StrictMode and navigates to sign in on success", async () => {
  api.post.mockResolvedValue({ status: 200 });
  await act(async () => {
    render(<React.StrictMode><MemoryRouter initialEntries={["/verify-email?token=synthetic-token"]}><VerifyEmail /></MemoryRouter></React.StrictMode>);
  });
  expect(screen.getByTestId("verify-success")).toBeInTheDocument();
  expect(screen.queryByTestId("verify-resend-form")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/auth/verify-email", { token: "synthetic-token" });
  fireEvent.click(screen.getByTestId("verify-goto-login"));
  expect(mockNavigate).toHaveBeenCalledWith("/login");
});

test("resend failure leaves the rejected token status and back-to-login action intact", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { detail: "Synthetic expired verification link." } } })
    .mockRejectedValueOnce(failures[0][1]);
  await act(async () => {
    render(<MemoryRouter initialEntries={["/verify-email?token=synthetic-expired-token"]}><VerifyEmail /></MemoryRouter>);
  });
  fireEvent.change(screen.getByTestId("verify-resend-email"), { target: { value: "known@example.test" } });
  await act(async () => { fireEvent.submit(screen.getByTestId("verify-resend-form")); });
  expect(screen.getByTestId("verify-error")).toHaveTextContent("Synthetic expired verification link.");
  expect(screen.queryByTestId("verify-success")).not.toBeInTheDocument();
  expect(screen.queryByTestId("verify-resent")).not.toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(failed);
  expect(api.post).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByTestId("verify-back-login"));
  expect(mockNavigate).toHaveBeenCalledWith("/login");
});

// FF-03-R007: a limit that names its wait says so, known or unknown address alike; the address stays in the box.
test.each([
  ["the server's words", { response: { status: 429, data: { detail: "Too many recovery requests for this address. Try again in 12 minutes." } } },
   "Too many recovery requests for this address. Try again in 12 minutes."],
  ["Retry-After alone", { response: { status: 429, headers: { "retry-after": "45" }, data: {} } }, "Too many requests. Try again in 45 seconds."],
])("a limited request names the wait from %s", async (_how, error, words) => {
  api.post.mockRejectedValue(error);
  const form = openResend("someone@example.test");
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByRole("alert")).toHaveTextContent(words);
  expect(screen.getByTestId("verify-resend-email")).toHaveValue("someone@example.test");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("with the server's link lifetime, the sent words add which email to use and how long a link lasts", async () => {
  api.post.mockResolvedValue({ status: 200, data: { ok: true, message: "server words", link_lasts_hours: 48 } });
  const form = openResend("anyone@example.test");
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByTestId("verify-resent").textContent.trim()).toBe(
    `${accepted} Use the most recent email from us: a verification link lasts 48 hours.`);
  expect(screen.queryByText(/server words/)).not.toBeInTheDocument();
});

test("without it (the server's switch off), the sent words are exactly today's", async () => {
  api.post.mockResolvedValue({ status: 200, data: { ok: true, message: "server words" } });
  const form = openResend("anyone@example.test");
  await act(async () => { fireEvent.submit(form); });
  expect(screen.getByTestId("verify-resent").textContent.trim()).toBe(accepted);
});
