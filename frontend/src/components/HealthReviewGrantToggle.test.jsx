// FF-10-R007 slice 3: the owner's grant of document review. Hidden while the lane is off, and a withdrawal that
// fails says so: it is the owner's only control over a barn owner.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() }, fmtDate: (s) => s }));
const mockScope = { requestConfig: { _expectedUser: "o1" }, capture: () => () => true };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockScope }));
jest.mock("../hooks/useCareRead", () => () => {
  const { api } = require("../lib/api");
  return api.get;
});

import { api } from "../lib/api";
import HealthReviewGrantToggle from "./HealthReviewGrantToggle";

const OFF = { horse_id: "h1", granted: false, lapsed: null, version: 0, set_at: null, can_set: true };
const ON = { ...OFF, granted: true, version: 1, set_at: "2026-11-04T01:00:00Z" };
const toggle = () => screen.findByTestId("health-review-grant-toggle");

beforeEach(() => {
  api.get.mockReset();
  api.put.mockReset();
});

test("closed by default, and turning it on sends the version it read", async () => {
  api.get.mockResolvedValue({ data: OFF });
  api.put.mockResolvedValue({ data: ON });
  render(<HealthReviewGrantToggle horseId="h1" />);
  expect((await toggle()).checked).toBe(false);
  await userEvent.click(await toggle());
  expect(api.put).toHaveBeenCalledWith("/horses/h1/health-review-grant", { granted: true, version: 0 }, mockScope.requestConfig);
  expect(await screen.findByTestId("health-review-grant-since")).toHaveTextContent("2026-11-04");
  expect((await toggle()).checked).toBe(true);
});

test.each([[403], [404]])("hidden on %i: the lane is off or this viewer may not set it", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  const { container } = render(<HealthReviewGrantToggle horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("an owner signed in elsewhere sees a standing grant, can only turn it off, and is told it went", async () => {
  const away = { ...ON, can_set: false, can_withdraw: true };
  api.get.mockResolvedValue({ data: away });
  api.put.mockResolvedValue({ data: { ...away, granted: false, version: 2 } });
  render(<HealthReviewGrantToggle horseId="h1" />);
  expect((await toggle()).checked).toBe(true);
  await userEvent.click(await toggle());
  expect(api.put).toHaveBeenCalledWith("/horses/h1/health-review-grant", { granted: false, version: 1 }, mockScope.requestConfig);
  expect(await screen.findByTestId("health-review-grant-withdrawn")).toBeInTheDocument();
  expect(screen.queryByTestId("health-review-grant-toggle")).toBeNull();
});

test("hidden from an owner signed in elsewhere while nothing is granted", async () => {
  api.get.mockResolvedValue({ data: { ...OFF, can_set: false, can_withdraw: true } });
  const { container } = render(<HealthReviewGrantToggle horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("hidden from someone who reads it but cannot set it", async () => {
  api.get.mockResolvedValue({ data: { ...ON, can_set: false } });
  const { container } = render(<HealthReviewGrantToggle horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a read that fails says so instead of hiding the owner's control", async () => {
  api.get.mockRejectedValue({ response: { status: 500 } });
  render(<HealthReviewGrantToggle horseId="h1" />);
  expect(await screen.findByTestId("health-review-grant-unread")).toHaveAttribute("role", "alert");
});

test("a withdrawal that fails says so and shows what is saved", async () => {
  api.get.mockResolvedValue({ data: ON });
  api.put.mockRejectedValue({ response: { status: 500 } });
  render(<HealthReviewGrantToggle horseId="h1" />);
  await userEvent.click(await toggle());
  expect(await screen.findByTestId("health-review-grant-error")).toHaveTextContent("Could not turn this off");
  expect(api.get).toHaveBeenCalledTimes(2);
  expect((await toggle()).checked).toBe(true);
});

test.each([[500], [403]])("a withdrawal that fails still says so when reading it back fails with %i", async (status) => {
  api.get.mockResolvedValueOnce({ data: ON }).mockRejectedValue({ response: { status } });
  api.put.mockRejectedValue({ response: { status: 500 } });
  render(<HealthReviewGrantToggle horseId="h1" />);
  await userEvent.click(await toggle());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(await screen.findByTestId("health-review-grant-error")).toHaveTextContent("Could not turn this off");
});

test("a grant refused as out of date shows its message and reloads", async () => {
  api.get.mockResolvedValueOnce({ data: OFF }).mockResolvedValue({ data: { ...OFF, version: 2 } });
  api.put.mockRejectedValue({ response: { status: 409, data: { detail: { code: "grant_changed", message: "This changed since you opened it." } } } });
  render(<HealthReviewGrantToggle horseId="h1" />);
  await userEvent.click(await toggle());
  expect(await screen.findByTestId("health-review-grant-error")).toHaveTextContent("This changed since you opened it.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test.each([["moved", "the horse moved"], ["owner_changed", "owner changed"], ["granter_ended", "account"], ["granter_cannot_act", "no longer act"]])("a grant that ended reads as ended: %s", async (lapsed, words) => {
  api.get.mockResolvedValue({ data: { ...OFF, lapsed, version: 3 } });
  render(<HealthReviewGrantToggle horseId="h1" />);
  expect(await screen.findByTestId("health-review-grant-ended")).toHaveTextContent(words);
  expect((await toggle()).checked).toBe(false);
});
