import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
import { api } from "../lib/api";
import OwnerUpdateEmailCard from "./OwnerUpdateEmailCard";

beforeEach(() => jest.clearAllMocks());
const view = (cadence = "daily") => ({ cadence, changed_at: null, options: ["daily", "each", "off"] });

test("renders nothing while the server does not offer the choice", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  let container;
  await act(async () => { ({ container } = render(<OwnerUpdateEmailCard />)); });
  expect(container).toBeEmptyDOMElement();
});

test("daily is chosen by default and each says earlier updates are not resent", async () => {
  api.get.mockResolvedValue({ data: view() });
  await act(async () => { render(<OwnerUpdateEmailCard />); });
  expect(screen.getByLabelText(/One daily email/)).toBeChecked();
  expect(screen.getByText(/Earlier updates are not resent/)).toBeInTheDocument();
  expect(screen.getByText(/Invoices, messages and urgent alerts are not affected/)).toBeInTheDocument();
});

test("choosing an option saves it; choosing the current one sends nothing", async () => {
  api.get.mockResolvedValue({ data: view() });
  await act(async () => { render(<OwnerUpdateEmailCard />); });
  await act(async () => { fireEvent.click(screen.getByLabelText(/One daily email/)); });
  expect(api.put).not.toHaveBeenCalled();
  api.put.mockResolvedValue({ data: { ...view("each"), changed_at: "2026-10-28T00:00:00+00:00" } });
  await act(async () => { fireEvent.click(screen.getByLabelText(/An email for each update/)); });
  expect(api.put).toHaveBeenCalledWith("/notifications/owner-update-email", { cadence: "each" });
  expect(screen.getByLabelText(/An email for each update/)).toBeChecked();
});

test("a failed save says so and keeps the stored choice", async () => {
  api.get.mockResolvedValue({ data: view() });
  await act(async () => { render(<OwnerUpdateEmailCard />); });
  api.put.mockRejectedValue({ response: { status: 500 } });
  await act(async () => { fireEvent.click(screen.getByLabelText(/No routine emails/)); });
  expect(screen.getByRole("alert")).toHaveTextContent("Your choice was not saved.");
  expect(screen.getByLabelText(/One daily email/)).toBeChecked();
});

test("while the daily email is not ready, Daily says it sends nothing yet", async () => {
  api.get.mockResolvedValue({ data: { ...view(), daily_digest_available: false } });
  await act(async () => { render(<OwnerUpdateEmailCard />); });
  expect(screen.getByText("The daily email is not ready yet; until it is, this sends no routine email.")).toBeInTheDocument();
  expect(screen.queryByText(/arrive together once a day/)).toBeNull();
});
