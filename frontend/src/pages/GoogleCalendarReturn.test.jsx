import React, { StrictMode } from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import GoogleCalendarReturn from "./GoogleCalendarReturn";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { captureGoogleCalendarReturn, CALLBACK_PATH, takeGoogleCalendarReturn } from "../lib/googleCalendarReturn";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => "pilot-barn" }, api: { post: jest.fn() } }));
jest.mock("../lib/googleCalendarReturn", () => ({
  ...jest.requireActual("../lib/googleCalendarReturn"), takeGoogleCalendarReturn: jest.fn(),
}));

const trainer = { user: { id: "pilot-trainer", role: "trainer" }, loading: false };
const payload = { state: "synthetic-state-long", code: "synthetic-code" };
const page = () => <StrictMode><MemoryRouter><GoogleCalendarReturn /></MemoryRouter></StrictMode>;

beforeEach(() => { jest.resetAllMocks(); useAuth.mockReturnValue(trainer); });

test("removes the query and fragment while retaining only one code and state for the fixed staging callback", () => {
  const location = { origin: "https://equine-sync-v5-git-main-equine-sync.vercel.app", pathname: CALLBACK_PATH,
    search: "?code=synthetic-code&state=synthetic-state-long&extra=unused" };
  const history = { replaceState: jest.fn(), state: {} };
  expect(captureGoogleCalendarReturn(location, history)).toEqual(payload);
  expect(history.replaceState).toHaveBeenCalledWith({}, "", CALLBACK_PATH);
  expect(captureGoogleCalendarReturn({ ...location, search: location.search + "&code=again" }, history)).toBeNull();
  expect(captureGoogleCalendarReturn({ ...location, origin: "https://other.example" }, history)).toBeNull();
});

test("waits for sign-in and submits one scoped completion across strict effects", async () => {
  takeGoogleCalendarReturn.mockReturnValueOnce(payload);
  api.post.mockResolvedValue({ data: { connection: { id: "pilot", status: "connected" } } });
  useAuth.mockReturnValue({ loading: true });
  const { rerender } = render(page());
  expect(api.post).not.toHaveBeenCalled();
  useAuth.mockReturnValue(trainer);
  rerender(page());
  expect(await screen.findByText("Your EquineSync Google calendar is connected.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/calendar-sync/google/connect/complete", payload,
    { _expectedUser: "pilot-trainer", _expectedBarn: "pilot-barn" });
});

test.each([[null, payload, "trainer workspace"], [{ role: "parent", id: "p" }, payload, "trainer workspace"],
  [trainer.user, { denied: true }, "declined"]])("refuses an unsuitable return", async (user, result, text) => {
  useAuth.mockReturnValue({ loading: false, user });
  takeGoogleCalendarReturn.mockReturnValueOnce(result);
  render(page());
  expect(await screen.findByText(new RegExp(text))).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByText("synthetic-code")).toBeNull();
});

test("failed or conflicting completion shows a neutral readback and no provider error body", async () => {
  takeGoogleCalendarReturn.mockReturnValueOnce(payload);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "private-error" } } });
  render(page());
  expect(await screen.findByText(/setup was not confirmed/)).toBeInTheDocument();
  expect(screen.queryByText(/private-error/)).toBeNull();
});

test("an unconfirmed provider revoke directs the trainer to Google without echoing provider data", async () => {
  takeGoogleCalendarReturn.mockReturnValueOnce(payload);
  api.post.mockRejectedValue({ response: { data: { detail: { code: "calendar_revocation_unconfirmed", message: "private error" } } } });
  render(page());
  expect(await screen.findByText(/Check your Google Account permissions/)).toBeInTheDocument();
  expect(screen.queryByText(/private error/)).not.toBeInTheDocument();
});

test("an unresolved consent response asks for a Google permissions check", async () => {
  takeGoogleCalendarReturn.mockReturnValueOnce(payload);
  api.post.mockRejectedValue({ response: { data: { detail: { code: "calendar_grant_unconfirmed" } } } });
  render(page());
  expect(await screen.findByText(/Google consent could not be confirmed/)).toBeInTheDocument();
});
