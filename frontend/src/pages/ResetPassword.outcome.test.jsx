import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import ResetPassword from "./ResetPassword";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));

beforeEach(() => jest.clearAllMocks());
function open() {
  function View() {
    const navigate = useNavigate();
    return <><button onClick={() => navigate("/reset-password?token=another-link")}>Open another link</button><ResetPassword /></>;
  }
  render(<MemoryRouter initialEntries={["/reset-password?token=synthetic-link"]}><View /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("reset-password-input"), { target: { value: "synthetic-new-password" } });
  fireEvent.change(screen.getByTestId("reset-confirm-input"), { target: { value: "synthetic-new-password" } });
}

test("confirmed success alone states prior sessions ended", async () => {
  api.post.mockResolvedValue({ data: { ok: true } }); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-success")).toHaveTextContent("all existing sessions were signed out");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([new Error("offline"), { response: { status: 503, data: { detail: { code: "password_reset_outcome_unconfirmed" } } } }])("unconfirmed result keeps input, gives sign-in recovery, and cannot repeat POST", async (failure) => {
  api.post.mockRejectedValue(failure); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-error")).toHaveTextContent("could not be confirmed");
  expect(screen.getByTestId("reset-error")).not.toHaveTextContent("invalid or has expired");
  expect(screen.queryByTestId("reset-success")).not.toBeInTheDocument();
  expect(screen.getByTestId("reset-password-input")).toHaveValue("synthetic-new-password");
  expect(screen.getByTestId("reset-confirm-input")).toHaveValue("synthetic-new-password");
  expect(screen.getByTestId("reset-submit")).toBeDisabled();
  expect(screen.getByTestId("reset-back-login")).toBeEnabled();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("pending dispatch is unique even before React settles", async () => {
  let complete;
  api.post.mockImplementation(() => new Promise(resolve => { complete = resolve; })); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(api.post).toHaveBeenCalledTimes(1);
  complete({ data: { ok: true } });
  expect(await screen.findByTestId("reset-success")).toBeInTheDocument();
});

test.each([{}, { ok: "true" }, null])("an unproven HTTP200 response is held without claiming completion", async data => {
  api.post.mockResolvedValue({ data }); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-error")).toHaveTextContent("could not be confirmed");
  expect(screen.getByTestId("reset-submit")).toBeDisabled();
  expect(screen.queryByTestId("reset-success")).not.toBeInTheDocument();
});

test("definite rejection reports only safe string detail with no success", async () => {
  api.post.mockRejectedValue({ response: { status: 400, data: { detail: "Invalid or expired reset token" } } }); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-error")).toHaveTextContent("Invalid or expired reset token");
  expect(screen.queryByTestId("reset-success")).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("reset-submit")).toBeEnabled());
});

test("rate-limit refusal preserves input and permits only a deliberate retry", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 429, data: { detail: "untrusted provider detail" } } }); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-error")).toHaveTextContent("Too many reset attempts. Wait a moment, then try again.");
  expect(screen.getByTestId("reset-error")).not.toHaveTextContent("could not be confirmed");
  expect(screen.getByTestId("reset-error")).not.toHaveTextContent("untrusted provider detail");
  expect(screen.queryByTestId("reset-success")).not.toBeInTheDocument();
  expect(screen.getByTestId("reset-password-input")).toHaveValue("synthetic-new-password");
  expect(screen.getByTestId("reset-confirm-input")).toHaveValue("synthetic-new-password");
  await waitFor(() => expect(screen.getByTestId("reset-submit")).toBeEnabled());
  expect(api.post).toHaveBeenCalledTimes(1);
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-success")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
});

test("an old link response cannot claim completion for a newly opened link or auto-submit it", async () => {
  let finish;
  api.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; })); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  fireEvent.click(screen.getByText("Open another link"));
  finish({ data: { ok: true } });
  await waitFor(() => expect(screen.getByTestId("reset-submit")).toBeEnabled());
  expect(screen.queryByTestId("reset-success")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-success")).toBeInTheDocument();
  expect(api.post.mock.calls[1][1].token).toBe("another-link");
});

// FF-03-R007: a limit that names its wait says so; the new password stays in the box.
test.each([
  ["the server's words", { response: { status: 429, data: { detail: "Too many requests. Try again in 3 minutes." } } },
   "Too many requests. Try again in 3 minutes."],
  ["Retry-After alone", { response: { status: 429, headers: { "retry-after": "30" }, data: {} } }, "Too many requests. Try again in 30 seconds."],
])("a limited reset names the wait from %s", async (_how, error, words) => {
  api.post.mockRejectedValueOnce(error); open();
  fireEvent.submit(screen.getByTestId("reset-form"));
  expect(await screen.findByTestId("reset-error")).toHaveTextContent(words);
  expect(screen.queryByTestId("reset-success")).not.toBeInTheDocument();
  expect(screen.getByTestId("reset-password-input")).toHaveValue("synthetic-new-password");
});
