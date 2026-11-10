// FF-10-R003 / founder C59: a medication entry with an outcome is a dose record. Changing or archiving it asks for a
// reason and sends it; a plan changes as before; every earlier version stays readable on the card.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import HealthCareLogs from "./HealthCareLogs";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn(), delete: jest.fn(), post: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);

const { toast } = jest.requireMock("sonner");

const dose = (id, status, extra = {}) => ({
  id, data: { horse_name: "Comet", medication_name: `Bute ${id}`, dosage: "1 g", status }, ...extra,
});

const show = (meds) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: { records: url.endsWith("medication-logs") ? meds : [] } }));
  render(<HealthCareLogs />);
  return screen.findByText(`Bute ${meds[0].id}`);
};

const card = (id) => screen.getByText(`Bute ${id}`).closest("div.rounded-xl");

beforeEach(() => { jest.clearAllMocks(); api.patch.mockResolvedValue({ data: {} }); api.delete.mockResolvedValue({ data: {} }); });

test("a planned dose is marked administered without a reason, as before", async () => {
  await show([dose("plan", "scheduled")]);
  fireEvent.click(screen.getByRole("button", { name: "Administered" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/feature-modules/medication-logs/records/plan",
    { data: { status: "administered" } }));
  expect(screen.queryByTestId("dose-correction-form-plan")).toBeNull();
});

test("an administered dose offers no second Administered", async () => {
  await show([dose("given", "administered")]);
  expect(screen.queryByRole("button", { name: "Administered" })).toBeNull();
});

test("changing a held dose to administered asks why and sends the reason", async () => {
  await show([dose("held", "held")]);
  fireEvent.click(screen.getByRole("button", { name: "Administered" }));
  expect(api.patch).not.toHaveBeenCalled();
  const save = screen.getByRole("button", { name: "Save change" });
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Why is this dose record being changed?"), { target: { value: "given late" } });
  fireEvent.click(save);
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/feature-modules/medication-logs/records/held",
    { data: { status: "administered" }, reason: "given late" }));
});

test("archiving a dose record asks why and sends the reason in the body", async () => {
  await show([dose("given", "administered")]);
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "entered twice" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/feature-modules/medication-logs/records/given",
    { data: { reason: "entered twice" } }));
});

test("archiving a plan needs no reason", async () => {
  await show([dose("plan", "scheduled")]);
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/feature-modules/medication-logs/records/plan", undefined));
});

test("the server's refusal is shown in its own words and the reason stays", async () => {
  api.delete.mockRejectedValue({ response: { status: 403, data: { detail:
    "The 24 hours to correct your own record have passed. Ask barn management to correct it." } } });
  await show([dose("given", "administered")]);
  fireEvent.click(screen.getByRole("button", { name: "Archive" }));
  fireEvent.change(screen.getByLabelText("Why is this dose record being archived?"), { target: { value: "mine" } });
  fireEvent.click(screen.getByRole("button", { name: "Archive record" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "The 24 hours to correct your own record have passed. Ask barn management to correct it."));
  expect(screen.getByLabelText("Why is this dose record being archived?")).toHaveValue("mine");
});

test("every correction stays readable on the card, oldest first", async () => {
  await show([dose("fixed", "held", { corrections: [
    { id: "c1", action: "corrected", reason: "wrong amount", at: "2026-11-09T08:00:00Z", before: { dosage: "1 g" }, after: { dosage: "2 g" } },
    { id: "c2", action: "corrected", reason: "not given", at: "2026-11-09T09:00:00Z", before: { status: "administered" }, after: { status: "held" } },
  ] })]);
  const within = card("fixed");
  expect(within).toHaveTextContent("Corrected 2 times");
  fireEvent.click(screen.getByRole("button", { name: "Show changes" }));
  const items = screen.getByTestId("dose-corrections-fixed").querySelectorAll("li");
  expect(items[0]).toHaveTextContent("dosage: 1 g to 2 g");
  expect(items[0]).toHaveTextContent("Reason: wrong amount");
  expect(items[1]).toHaveTextContent("status: administered to held");
});

test("a dose record set back to a plan, or with a status in another case, still asks why", async () => {
  await show([dose("back", "scheduled", { recorded_by: "u1", recorded_at: "2026-11-09T08:00:00Z" }), dose("upper", "Administered")]);
  const [backArchive, upperArchive] = screen.getAllByRole("button", { name: "Archive" });
  fireEvent.click(backArchive);
  expect(screen.getByTestId("dose-correction-form-back")).toBeInTheDocument();
  fireEvent.click(upperArchive);
  expect(screen.getByTestId("dose-correction-form-upper")).toBeInTheDocument();
  expect(api.delete).not.toHaveBeenCalled();
});
