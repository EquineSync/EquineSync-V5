// FF-01-R006 (R006-1c-5): the payout panel says what its read did, on the cards' rules.
// The lead's R006-1c rulings (28 Nov 2026): "B: keep the page and its cards, marked "Not refreshed since <time>", as
// ruling B says for a card's rows. "Trainer center unavailable" only when there is nothing yet to show (a first load
// that fails). A 401 still clears everything, as always."
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states".
// The cards' rules (the lead, 23 and 24 Nov 2026): a refused read (403/404) hides the card; a 401 clears what was shown
// and says "Sign in again to see this."; a failed read never replaces an ended sign-in or a refusal; a decision's own
// 401/403/404 feeds the read.
// The panel reads once, when it is shown, and has no later read of its own (the onboarding link leaves the page; a
// return from it loads the page again). Its failed read is said in place, with Try again, in place of the toast.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import ConnectStatusPanel from "./ConnectStatusPanel";

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const STATUS = { status: "onboarding", stripe_connect_account_id: "acct_1",
  payout_eligibility: { status: "onboarding", reasons: [], next_action: "finish_onboarding", onboarding_link_available: true } };
// The status the panel shows, from its own attribute (StatusPill passes its `testid` through as a plain attribute).
const shown = () => document.querySelector("[data-connect-status]")?.getAttribute("data-connect-status") ?? null;

beforeEach(() => { jest.resetAllMocks(); });

test("a failed read is said in place with Try again, never a toast, and Try again shows the panel", async () => {
  let answer;
  api.get.mockRejectedValueOnce(fail(503)).mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  render(<ConnectStatusPanel surface="provider" testid="provider-connect-status" />);
  const said = await screen.findByTestId("provider-connect-status-read-failed");
  expect(said).toHaveTextContent("Could not load payout status.");
  expect(screen.getByTestId("provider-connect-status")).toHaveTextContent("Payouts");
  expect(toast.error).not.toHaveBeenCalled();
  expect(shown()).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByRole("button", { name: "Trying again…" })).toBeDisabled();
  await act(async () => { answer({ data: STATUS }); });
  await waitFor(() => expect(shown()).toBe("onboarding"));
  expect(screen.queryByTestId("provider-connect-status-read-failed")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.get).toHaveBeenLastCalledWith("/service-provider/connect/status");
});

test("once Try again has answered, the onboarding link's 403 shows nothing while the panel reads again", async () => {
  api.get.mockRejectedValueOnce(fail(503)).mockResolvedValueOnce({ data: STATUS }).mockImplementation(() => new Promise(() => {}));
  api.post.mockRejectedValue(fail(403));
  const { container } = render(<ConnectStatusPanel surface="provider" testid="provider-connect-status" />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  fireEvent.click(await screen.findByTestId("provider-connect-status-onboard"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  expect(container).toBeEmptyDOMElement();
});

test("the onboarding link's plain failure is the toast alone: the status stays shown and is not read again", async () => {
  api.get.mockResolvedValue({ data: STATUS });
  api.post.mockRejectedValue(fail(503));
  render(<ConnectStatusPanel surface="provider" testid="provider-connect-status" />);
  fireEvent.click(await screen.findByTestId("provider-connect-status-onboard"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not start onboarding."));
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  expect(shown()).toBe("onboarding");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("provider-connect-status-read-signed-out")).toBeNull();
});

test.each([[403], [404]])("a refused read (%s) hides the panel and says nothing", async (status) => {
  api.get.mockRejectedValue(fail(status));
  const { container } = render(<ConnectStatusPanel surface="barn" testid="barn-connect-status" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/billing/connect/status"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
  expect(toast.error).not.toHaveBeenCalled();
});

test("a 401 says to sign in again, with no Try again and no toast", async () => {
  api.get.mockRejectedValue(fail(401));
  render(<ConnectStatusPanel surface="trainer" testid="trainer-connect-status" />);
  expect(await screen.findByTestId("trainer-connect-status-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(shown()).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
});

test("the onboarding link's own 401 clears the panel and says to sign in again, with no toast", async () => {
  api.get.mockResolvedValue({ data: STATUS });
  api.post.mockRejectedValue(fail(401));
  render(<ConnectStatusPanel surface="provider" testid="provider-connect-status" />);
  fireEvent.click(await screen.findByTestId("provider-connect-status-onboard"));
  expect(await screen.findByTestId("provider-connect-status-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(shown()).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("the onboarding link's own 403 removes the status at once and reads again; a refused read then hides it", async () => {
  let refuse;
  api.get.mockResolvedValueOnce({ data: STATUS }).mockImplementation(() => new Promise((_, reject) => { refuse = reject; }));
  api.post.mockRejectedValue(Object.assign(fail(403), { response: { status: 403, data: { detail: "Not allowed" } } }));
  const { container } = render(<ConnectStatusPanel surface="provider" testid="provider-connect-status" />);
  fireEvent.click(await screen.findByTestId("provider-connect-status-onboard"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(shown()).toBeNull();
  expect(toast.error).toHaveBeenCalledWith("Not allowed");
  await act(async () => { refuse(fail(403)); });
  expect(container).toBeEmptyDOMElement();
});

test("the onboarding link's own 404 removes the status at once and reads again; an answer shows it again", async () => {
  let answer;
  api.get.mockResolvedValueOnce({ data: STATUS }).mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  api.post.mockRejectedValue(fail(404));
  render(<ConnectStatusPanel surface="trainer" testid="trainer-connect-status" />);
  fireEvent.click(await screen.findByTestId("trainer-connect-status-onboard"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(shown()).toBeNull();
  expect(toast.error).toHaveBeenCalledWith("Could not start onboarding.");
  answer({ data: { ...STATUS, status: "active", payout_eligibility: { ...STATUS.payout_eligibility, status: "eligible", next_action: "none" } } });
  await waitFor(() => expect(shown()).toBe("eligible"));
});
