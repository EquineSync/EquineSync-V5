// FF-10-R007 slice 3: the barn owner names who reviews horse documents. Hidden while the lane is off, and a failed change says so.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() }, fmtDate: (s) => s }));
const mockScope = { requestConfig: { _expectedUser: "b1" }, capture: () => () => true };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockScope }));
jest.mock("../hooks/useCareRead", () => () => {
  const { api } = require("../lib/api");
  return api.get;
});

import { api } from "../lib/api";
import ReviewDelegatesCard from "./ReviewDelegatesCard";

const PERSON = { user_id: "m1", name: "Mia", role: "barn_manager", delegated: false, lapsed: null, version: 0, set_at: null };

beforeEach(() => {
  api.get.mockReset();
  api.put.mockReset();
});

test("turning someone on sends the version it read and reads the list again", async () => {
  api.get.mockResolvedValue({ data: { people: [PERSON] } });
  api.put.mockResolvedValue({ data: {} });
  render(<ReviewDelegatesCard />);
  await userEvent.click(await screen.findByTestId("review-delegate-m1"));
  expect(api.put).toHaveBeenCalledWith("/care/review-delegates/m1", { delegated: true, version: 0 }, mockScope.requestConfig);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test.each([[403], [404]])("hidden on %i: the lane is off or this viewer doesn't delegate", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  const { container } = render(<ReviewDelegatesCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a failed read says so rather than going quiet", async () => {
  api.get.mockRejectedValue({ response: { status: 500 } });
  render(<ReviewDelegatesCard />);
  expect(await screen.findByTestId("review-delegates-unread")).toBeInTheDocument();
});

test("a failed change says so and the list reads again", async () => {
  api.get.mockResolvedValue({ data: { people: [{ ...PERSON, delegated: true, version: 1 }] } });
  api.put.mockRejectedValue({ response: { data: { detail: { message: "This changed." } } } });
  render(<ReviewDelegatesCard />);
  await userEvent.click(await screen.findByTestId("review-delegate-m1"));
  expect(await screen.findByTestId("review-delegates-error")).toHaveTextContent("This changed.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("says when the person who gave it has left", async () => {
  api.get.mockResolvedValue({ data: { people: [{ ...PERSON, lapsed: "delegator_left", version: 1 }] } });
  render(<ReviewDelegatesCard />);
  expect(await screen.findByTestId("review-delegate-lapsed-m1")).toBeInTheDocument();
  expect((await screen.findByTestId("review-delegate-m1")).checked).toBe(false);
});

test("says so when the barn has nobody to name", async () => {
  api.get.mockResolvedValue({ data: { people: [] } });
  render(<ReviewDelegatesCard />);
  expect(await screen.findByTestId("review-delegates-empty")).toBeInTheDocument();
});
