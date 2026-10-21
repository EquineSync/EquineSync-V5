// G1 WS-E (ES-FEAT-IDENTITY-004): enrol, confirm with a code, keep the recovery codes; turn off with a code.
// P01-D (R-465-08, N-465-01): an enrolled account replaces its authenticator from here; a platform-role
// account is asked for a step-up code when the server requires one, and reads platform copy.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import MfaCard, { failureText } from "./MfaCard";
import { toast } from "sonner";

test("enrols and confirms, then shows the recovery codes once", async () => {
  api.get.mockResolvedValueOnce({ data: { enabled: false, recovery_codes_left: 0 } }).mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "ABCDEFGH", otpauth_uri: "otpauth://totp/x", qr_svg: "<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'></svg>" } });
    if (url === "/auth/mfa/confirm") return Promise.resolve({ data: { enabled: true, recovery_codes: ["aaaa-bbbb-cccc", "dddd-eeee-ffff"] } });
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-enrol"));
  expect(await screen.findByTestId("mfa-secret")).toHaveTextContent("ABCDEFGH");
  expect(screen.getByTestId("mfa-qr").querySelector("img").getAttribute("src")).toMatch(/^data:image\/svg\+xml;base64,/);
  fireEvent.change(screen.getByTestId("mfa-confirm-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/confirm", { code: "123456" }));
  expect(await screen.findByTestId("mfa-recovery-codes")).toHaveTextContent("aaaa-bbbb-cccc");
  await waitFor(() => expect(screen.getByTestId("mfa-status")).toHaveTextContent("on · 8 recovery codes left"));
});

test("turning off asks for a code", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  api.post.mockResolvedValue({ data: { enabled: false } });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-disable"));
  expect(screen.getByTestId("mfa-disable-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("mfa-disable-code"), { target: { value: "aaaa-bbbb-cccc" } });
  fireEvent.click(screen.getByTestId("mfa-disable-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/disable", { code: "aaaa-bbbb-cccc" }));
});

function refusal(code, status = 403) {
  const err = new Error(String(status));
  err.response = { status, headers: { "x-privileged-session": code }, data: { detail: "refused" } };
  return err;
}

test("a platform account replaces its authenticator: the server's step-up refusal asks for one code, then the new secret and new codes follow", async () => {
  api.get.mockResolvedValueOnce({ data: { enabled: true, recovery_codes_left: 7 } })
    .mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  let stepUpDone = false;
  api.post.mockImplementation((url, body) => {
    if (url === "/auth/mfa/enroll") return stepUpDone ? Promise.resolve({ data: { secret: "NEWSECRET", otpauth_uri: "otpauth://totp/y", qr_svg: "" } }) : Promise.reject(refusal("step_up_required"));
    if (url === "/auth/mfa/step-up") { stepUpDone = true; return Promise.resolve({ data: { verified: true, valid_until: "2026-10-19T15:10:00+00:00" } }); }
    if (url === "/auth/mfa/confirm") return Promise.resolve({ data: { enabled: true, recovery_codes: ["1111-2222-3333"], sign_in_again: false } });
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard platformRole />);
  expect(await screen.findByTestId("mfa-policy-copy")).toHaveTextContent("a remembered device never substitutes");
  expect(screen.getByTestId("mfa-policy-copy")).not.toHaveTextContent("skips the code for 30 days");
  fireEvent.click(screen.getByTestId("mfa-replace"));
  expect(await screen.findByTestId("mfa-step-up-form")).toHaveTextContent("Replacing the authenticator needs a code");
  expect(screen.queryByTestId("mfa-enrol-form")).toBeNull();
  fireEvent.change(screen.getByTestId("mfa-step-up-code"), { target: { value: "654321" } });
  fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/step-up", { code: "654321" }));
  const form = await screen.findByTestId("mfa-enrol-form");
  expect(form).toHaveAttribute("data-replacing", "true");
  expect(form).toHaveTextContent("The old app and the old recovery codes keep working until you confirm");
  expect(screen.getByTestId("mfa-secret")).toHaveTextContent("NEWSECRET");
  fireEvent.change(screen.getByTestId("mfa-confirm-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/confirm", { code: "123456" }));
  expect(await screen.findByTestId("mfa-recovery-codes")).toHaveTextContent("1111-2222-3333");
  expect(screen.queryByTestId("mfa-sign-in-again")).toBeNull();
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/mfa/enroll")).toHaveLength(2);
});

test("an ended sign-in cannot replace the factor from here: the card says to sign in again", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  api.post.mockRejectedValue(refusal("expired_idle"));
  render(<MfaCard platformRole />);
  fireEvent.click(await screen.findByTestId("mfa-replace"));
  const ended = await screen.findByTestId("mfa-session-ended");
  expect(ended).toHaveAttribute("data-code", "expired_idle");
  expect(ended).toHaveTextContent("Sign in again with your password and a code");
  expect(screen.queryByTestId("mfa-step-up-form")).toBeNull();
});

test("a customer reads the remembered-device copy and replaces without a step-up", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 5 } });
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "CUSTSECRET", otpauth_uri: "otpauth://totp/z", qr_svg: "" } });
    if (url === "/auth/mfa/confirm") return Promise.resolve({ data: { enabled: true, recovery_codes: ["aaaa-0000-1111"], sign_in_again: false } });
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard />);
  expect(await screen.findByTestId("mfa-policy-copy")).toHaveTextContent("skips the code for 30 days");
  fireEvent.click(screen.getByTestId("mfa-replace"));
  expect(await screen.findByTestId("mfa-secret")).toHaveTextContent("CUSTSECRET");
  expect(screen.queryByTestId("mfa-step-up-form")).toBeNull();
});

test("a step-up asked at confirm time keeps the secret already scanned and resubmits the confirm", async () => {
  api.get.mockResolvedValueOnce({ data: { enabled: true, recovery_codes_left: 7 } })
    .mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  let stepUpDone = false;
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "SCANNEDSECRET", otpauth_uri: "otpauth://totp/y", qr_svg: "" } });
    if (url === "/auth/mfa/confirm") return stepUpDone ? Promise.resolve({ data: { enabled: true, recovery_codes: ["9999-8888-7777"], sign_in_again: false } }) : Promise.reject(refusal("step_up_required"));
    if (url === "/auth/mfa/step-up") { stepUpDone = true; return Promise.resolve({ data: { verified: true } }); }
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard platformRole />);
  fireEvent.click(await screen.findByTestId("mfa-replace"));
  expect(await screen.findByTestId("mfa-secret")).toHaveTextContent("SCANNEDSECRET");
  fireEvent.change(screen.getByTestId("mfa-confirm-code"), { target: { value: "246810" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  const form = await screen.findByTestId("mfa-step-up-form");
  expect(form).toHaveTextContent("the new app you just scanned is kept");
  expect(screen.queryByTestId("mfa-enrol-form")).toBeNull();
  fireEvent.change(screen.getByTestId("mfa-step-up-code"), { target: { value: "135791" } });
  fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
  expect(await screen.findByTestId("mfa-recovery-codes")).toHaveTextContent("9999-8888-7777");
  // One enrol call only: the scanned secret was never replaced; the pending confirm was resubmitted with its code.
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/mfa/enroll")).toHaveLength(1);
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/mfa/confirm")).toEqual([["/auth/mfa/confirm", { code: "246810" }], ["/auth/mfa/confirm", { code: "246810" }]]);
});

test("failures are worded by what happened: no response, a server error, or the server's own words", () => {
  expect(failureText(new Error("Network Error"), "That code did not match")).toMatch(/Could not reach the server/);
  expect(failureText({ response: { status: 500, data: "Internal Server Error" } }, "That code did not match")).toMatch(/could not complete this/);
  expect(failureText({ response: { status: 422, data: { detail: "That code did not match; check the app" } } }, "x")).toBe("That code did not match; check the app");
  expect(failureText({ response: { status: 401, data: {} } }, "That code did not match")).toBe("That code did not match");
});

test("a network failure on the step-up form is never reported as a wrong code", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.reject(refusal("step_up_required"));
    if (url === "/auth/mfa/step-up") return Promise.reject(new Error("Network Error"));
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard platformRole />);
  fireEvent.click(await screen.findByTestId("mfa-replace"));
  fireEvent.change(await screen.findByTestId("mfa-step-up-code"), { target: { value: "aaaa-bbbb-cccc" } });
  fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/Could not reach the server/)));
  expect(toast.error).not.toHaveBeenCalledWith("That code did not match");
});

test("a status reload that fails after a confirm keeps the card and the codes on screen", async () => {
  api.get.mockResolvedValueOnce({ data: { enabled: false, recovery_codes_left: 0 } }).mockRejectedValue(new Error("Network Error"));
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "ABCDEFGH", otpauth_uri: "otpauth://totp/x", qr_svg: "" } });
    if (url === "/auth/mfa/confirm") return Promise.resolve({ data: { enabled: true, recovery_codes: ["keep-these-ones"] } });
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-enrol"));
  fireEvent.change(await screen.findByTestId("mfa-confirm-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  expect(await screen.findByTestId("mfa-recovery-codes")).toHaveTextContent("keep-these-ones");
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not refresh the second-factor status"));
  expect(screen.getByTestId("mfa-recovery-codes")).toBeInTheDocument();
});

test("a code that expired while the step-up ran is explained, and the enrol form returns for a fresh code", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  let stepUpDone = false;
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "SCANNEDSECRET", otpauth_uri: "otpauth://totp/y", qr_svg: "" } });
    if (url === "/auth/mfa/confirm") return Promise.reject(stepUpDone ? { response: { status: 422, data: { detail: "That code did not match; check the app and try again" } } } : refusal("step_up_required"));
    if (url === "/auth/mfa/step-up") { stepUpDone = true; return Promise.resolve({ data: { verified: true } }); }
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard platformRole />);
  fireEvent.click(await screen.findByTestId("mfa-replace"));
  fireEvent.change(await screen.findByTestId("mfa-confirm-code"), { target: { value: "246810" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  fireEvent.change(await screen.findByTestId("mfa-step-up-code"), { target: { value: "135791" } });
  fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/longer than a code lasts/)));
  expect(await screen.findByTestId("mfa-enrol-form")).toBeInTheDocument();
  expect(screen.getByTestId("mfa-secret")).toHaveTextContent("SCANNEDSECRET");
});

// Codex R-465-M03: a step-up that succeeds after the flow was cancelled dispatches nothing.
test("cancelling the step-up and abandoning the replacement while the server is slow sends no later confirmation", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  let finishStepUp;
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "SCANNEDSECRET", otpauth_uri: "otpauth://totp/y", qr_svg: "" } });
    if (url === "/auth/mfa/confirm") return Promise.reject(refusal("step_up_required"));
    if (url === "/auth/mfa/step-up") return new Promise((resolve) => { finishStepUp = () => resolve({ data: { verified: true } }); });
    return Promise.resolve({ data: {} });
  });
  const view = render(<MfaCard platformRole />);
  fireEvent.click(await screen.findByTestId("mfa-replace"));
  await screen.findByTestId("mfa-secret");
  fireEvent.change(screen.getByTestId("mfa-confirm-code"), { target: { value: "246810" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  await screen.findByTestId("mfa-step-up-form");
  fireEvent.change(screen.getByTestId("mfa-step-up-code"), { target: { value: "135791" } });
  fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
  // The step-up request is in flight; the person backs out of it and abandons the replacement.
  fireEvent.click(screen.getByTestId("mfa-step-up-cancel"));
  expect(screen.queryByTestId("mfa-step-up-form")).toBeNull();
  fireEvent.click(await screen.findByTestId("mfa-enrol-cancel"));
  expect(screen.queryByTestId("mfa-enrol-form")).toBeNull();
  const confirmsBefore = api.post.mock.calls.filter(([url]) => url === "/auth/mfa/confirm").length;
  finishStepUp();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("the action was cancelled")));
  // No second confirmation was sent after the cancellation, no codes are shown, and the card is idle again.
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/mfa/confirm")).toHaveLength(confirmsBefore);
  expect(screen.queryByTestId("mfa-recovery-codes")).toBeNull();
  expect(await screen.findByTestId("mfa-replace")).not.toBeDisabled();
  view.unmount();
});

test("leaving the card while a step-up is in flight sends no later confirmation either", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  let finishStepUp;
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "SCANNEDSECRET", otpauth_uri: "otpauth://totp/y", qr_svg: "" } });
    if (url === "/auth/mfa/confirm") return Promise.reject(refusal("step_up_required"));
    if (url === "/auth/mfa/step-up") return new Promise((resolve) => { finishStepUp = () => resolve({ data: { verified: true } }); });
    return Promise.resolve({ data: {} });
  });
  const view = render(<MfaCard platformRole />);
  fireEvent.click(await screen.findByTestId("mfa-replace"));
  await screen.findByTestId("mfa-secret");
  fireEvent.change(screen.getByTestId("mfa-confirm-code"), { target: { value: "246810" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  await screen.findByTestId("mfa-step-up-form");
  fireEvent.change(screen.getByTestId("mfa-step-up-code"), { target: { value: "135791" } });
  fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
  const confirmsBefore = api.post.mock.calls.filter(([url]) => url === "/auth/mfa/confirm").length;
  view.unmount();
  finishStepUp();
  await new Promise((r) => setTimeout(r, 20));
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/mfa/confirm")).toHaveLength(confirmsBefore);
});
