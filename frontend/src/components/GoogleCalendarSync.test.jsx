import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../lib/api";
import GoogleCalendarSync from "./GoogleCalendarSync";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));

const connectionPath = "/calendar-sync/google/connection";
const consent = "https://accounts.google.com/o/oauth2/v2/auth?state=synthetic";
const requestConfig = { _expectedUser: "synthetic_trainer", _expectedBarn: "synthetic_barn" };
const scope = { capture: () => () => true, requestConfig };

beforeEach(() => jest.resetAllMocks());

test("a disabled pilot offers no provider action", async () => {
  api.get.mockResolvedValue({ data: { available: false, connection: null } });
  const { container } = render(<GoogleCalendarSync scope={scope} />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(connectionPath, requestConfig));
  expect(container).toBeEmptyDOMElement();
  expect(api.post).not.toHaveBeenCalled();
});

test("a trainer explicitly opens the returned Google consent page", async () => {
  api.get.mockResolvedValue({ data: { available: true, connection: null } });
  api.post.mockResolvedValue({ data: { authorize_url: consent } });
  const openConsent = jest.fn();
  render(<GoogleCalendarSync scope={scope} openConsent={openConsent} />);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Google Calendar" }));
  await waitFor(() => expect(openConsent).toHaveBeenCalledWith(consent));
  expect(api.post).toHaveBeenCalledWith("/calendar-sync/google/connect/start", {}, requestConfig);
});

test("a non-Google return address is refused", async () => {
  api.get.mockResolvedValue({ data: { available: true, connection: null } });
  api.post.mockResolvedValue({ data: { authorize_url: "https://accounts.google.com.example.test/o/oauth2/v2/auth" } });
  const openConsent = jest.fn();
  render(<GoogleCalendarSync scope={scope} openConsent={openConsent} />);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Google Calendar" }));
  await screen.findByText("Could not start Google Calendar consent. Try again.");
  expect(openConsent).not.toHaveBeenCalled();
});

test("disconnect requires confirmation and distinguishes the provider revocation result", async () => {
  api.get.mockResolvedValueOnce({ data: { available: true, connection: { id: "connection", status: "connected" } } })
    .mockResolvedValueOnce({ data: { available: true, connection: { id: "connection", status: "cleanup_unconfirmed" } } });
  api.delete.mockResolvedValue({ data: { disconnected: true, revocation_confirmed: false } });
  render(<GoogleCalendarSync scope={scope} />);
  fireEvent.click(await screen.findByRole("button", { name: "Disconnect Google Calendar" }));
  expect(api.delete).not.toHaveBeenCalled();
  expect(screen.getByText(/Your Google calendar and its events will stay/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Confirm disconnect" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Google’s revocation could not be confirmed.");
  expect(api.delete).toHaveBeenCalledWith(connectionPath, {
    ...requestConfig, headers: { "If-Match": "connection" },
  });
  expect(screen.queryByRole("button", { name: "Connect Google Calendar" })).not.toBeInTheDocument();
});

test("a lost start response recovers the server's pending attempt before offering another connect", async () => {
  api.get.mockResolvedValueOnce({ data: { available: true, connection: null } })
    .mockRejectedValueOnce(new Error("Read unavailable"))
    .mockResolvedValueOnce({ data: { available: true, connection: { id: "attempt", status: "pending" } } });
  api.post.mockRejectedValueOnce(new Error("Start acknowledgement lost"));
  render(<GoogleCalendarSync scope={scope} />);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Google Calendar" }));
  const check = await screen.findByRole("button", { name: "Check connection" });
  expect(screen.queryByRole("button", { name: "Connect Google Calendar" })).not.toBeInTheDocument();
  fireEvent.click(check);
  await screen.findByRole("button", { name: "Cancel Google Calendar setup" });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("Account can remove a retained connection after trainer eligibility is lost", async () => {
  api.get.mockResolvedValueOnce({ data: { available: false, connection: { id: "former-trainer", status: "connected" } } })
    .mockResolvedValueOnce({ data: { available: false, connection: null } });
  api.delete.mockResolvedValueOnce({ data: { disconnected: true, revocation_confirmed: true } });
  render(<GoogleCalendarSync scope={scope} cleanupOnly />);
  fireEvent.click(await screen.findByRole("button", { name: "Disconnect Google Calendar" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm disconnect" }));
  expect(api.delete).toHaveBeenCalledWith(connectionPath, {
    ...requestConfig, headers: { "If-Match": "former-trainer" },
  });
  expect(screen.queryByRole("button", { name: "Connect Google Calendar" })).not.toBeInTheDocument();
});

test("an in-progress disconnect must be checked before the same connection can be retried", async () => {
  const connection = { id: "connection", status: "disconnecting" };
  api.get.mockResolvedValueOnce({ data: { available: true, connection } })
    .mockResolvedValueOnce({ data: { available: true, connection: { ...connection, can_retry_disconnect: true } } });
  render(<GoogleCalendarSync scope={scope} />);
  fireEvent.click(await screen.findByRole("button", { name: "Check connection" }));
  await screen.findByRole("button", { name: "Disconnect Google Calendar" });
  expect(api.delete).not.toHaveBeenCalled();
});

test("a consent response after leaving the workspace cannot navigate", async () => {
  let current = true;
  let endConsentRequest;
  const openConsent = jest.fn();
  api.get.mockResolvedValue({ data: { available: true, connection: null } });
  api.post.mockReturnValue(new Promise(resolve => { endConsentRequest = resolve; }));
  render(<GoogleCalendarSync scope={{ ...scope, capture: () => () => current }} openConsent={openConsent} />);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Google Calendar" }));
  current = false;
  await endConsentRequest({ data: { authorize_url: consent } });
  expect(openConsent).not.toHaveBeenCalled();
});

test("canceling pending consent reports the unexchanged setup without a Google revocation warning", async () => {
  api.get.mockResolvedValueOnce({ data: { available: true, connection: { id: "pending", status: "pending" } } })
    .mockResolvedValueOnce({ data: { available: true, connection: null } });
  api.delete.mockResolvedValueOnce({ data: { disconnected: true, revocation_confirmed: false, cancelled_before_exchange: true } });
  render(<GoogleCalendarSync scope={scope} />);
  fireEvent.click(await screen.findByRole("button", { name: "Cancel Google Calendar setup" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  expect(await screen.findByText("Google Calendar setup canceled before connection.")).toBeInTheDocument();
  expect(screen.queryByText(/could not be confirmed|check the app in your google account/i)).not.toBeInTheDocument();
});

test.each([
  ["https://equine-sync-v5-git-main-equine-sync.vercel.app", true],
  ["https://app.equine-sync.com", false],
  ["https://other-preview.vercel.app", false],
])("initial transient errors only offer recovery on staging (%s)", async (origin, staging) => {
  const original = window.location;
  delete window.location;
  window.location = {...original, origin};
  try {
    api.get.mockRejectedValueOnce({response: {status: 503}}).mockResolvedValueOnce({data: {available: true, connection: null}});
    const {container} = render(<GoogleCalendarSync scope={scope} />);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
    if (staging) {
      fireEvent.click(await screen.findByRole("button", {name: "Check connection"}));
      await screen.findByRole("button", {name: "Connect Google Calendar"});
    } else {
      expect(container).toBeEmptyDOMElement();
    }
    expect(api.post).not.toHaveBeenCalled();
  } finally { window.location = original; }
});

test("only the displayed settled creation acknowledgment accompanies the explicit clear action", async () => {
  api.get.mockResolvedValueOnce({data: {available: true, connection: {
    id: "generation", status: "needs_disconnect", calendar_may_exist: true, acknowledgement_id: "settled-receipt",
  }}}).mockResolvedValueOnce({data: {available: true, connection: null}});
  api.delete.mockResolvedValueOnce({data: {disconnected: true, revocation_confirmed: true}});
  render(<GoogleCalendarSync scope={scope} />);
  await screen.findByText(/Google may have created a calendar/);
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Acknowledge calendar result"}));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith(connectionPath, {
    ...requestConfig, headers: {"If-Match": "generation", "X-Calendar-Acknowledgement": "settled-receipt"},
  }));
});

test.each([false, true])("an unsettled revoke also shows the possible calendar (retryable %s)", async retry => {
  api.get.mockResolvedValue({data: {available: false, connection: {
    id: "generation", status: "cleanup_unconfirmed", calendar_may_exist: true, can_retry_disconnect: retry,
  }}});
  render(<GoogleCalendarSync scope={scope} cleanupOnly />);
  expect(await screen.findByText(/Google may have created a calendar/)).toBeVisible();
  expect(screen.getByText(/revocation could not be confirmed|retry disconnect to ask google to revoke/i)).toBeVisible();
  expect(screen.queryByRole("button", {name: /^(acknowledge calendar result|connect google calendar)$/i})).toBeNull();
  expect(screen.getByRole("button", {name: retry ? "Disconnect Google Calendar" : "Check connection"})).toBeVisible();
});
