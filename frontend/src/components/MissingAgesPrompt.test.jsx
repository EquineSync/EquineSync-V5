// Founder C47 readiness: management and guardians are asked to record the age of a rider with none on file.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr", role: "barn_manager" } }) }));
import { api } from "../lib/api";
import { toast } from "sonner";
import MissingAgesPrompt from "./MissingAgesPrompt";

const items = [
  { kind: "account", target_id: "acct-1", user_id: "acct-1", name: "Ava Rider", relation: "rider", has_guardian: false },
  { kind: "rider", target_id: "row-2", user_id: "acct-2", name: "Ben Rider", relation: "rider", has_guardian: true },
];
beforeEach(() => {
  jest.clearAllMocks();
  try { sessionStorage.clear(); } catch { /* jsdom */ }
  api.get.mockResolvedValue({ data: { items } });
  api.put.mockResolvedValue({ data: { ok: true } });
});

test("shows nothing while the list is closed off (404)", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  render(<MissingAgesPrompt />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/me/ages-to-record"));
  expect(screen.queryByTestId("missing-ages-prompt")).toBeNull();
});

test("counts the riders and records an account's age through the new route", async () => {
  render(<MissingAgesPrompt />);
  expect(await screen.findByTestId("missing-ages-prompt")).toHaveTextContent("2 riders have no age on file");
  fireEvent.click(screen.getByTestId("missing-ages-toggle"));
  expect(screen.getByTestId("missing-age-row-acct-1")).toHaveTextContent("Ava Rider · no guardian linked");
  fireEvent.change(screen.getByTestId("missing-age-input-acct-1"), { target: { value: "2012-04-03" } });
  fireEvent.click(screen.getByTestId("missing-age-save-acct-1"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/me/ages-to-record/account/acct-1", { birthdate: "2012-04-03" }));
  expect(toast.success).toHaveBeenCalledWith("Saved Ava Rider's date of birth.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a rider record's age goes through the rider record's own route", async () => {
  render(<MissingAgesPrompt />);
  fireEvent.click(await screen.findByTestId("missing-ages-toggle"));
  fireEvent.change(screen.getByTestId("missing-age-input-row-2"), { target: { value: "1990-01-01" } });
  fireEvent.click(screen.getByTestId("missing-age-save-row-2"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/riders/row-2/age", { birthdate: "1990-01-01" }));
});

test("a guardian is asked for their own child by name", async () => {
  api.get.mockResolvedValue({ data: { items: [{ kind: "student_profile", target_id: "sp-1", user_id: null, name: "Cara", relation: "guardian", has_guardian: true }] } });
  render(<MissingAgesPrompt />);
  expect(await screen.findByTestId("missing-ages-prompt")).toHaveTextContent("Add Cara's date of birth");
});

test("a refused save says why, and Later hides the prompt", async () => {
  api.put.mockRejectedValue({ response: { data: { detail: "An age is already on file for this rider. Correct it from the rider's record." } } });
  render(<MissingAgesPrompt />);
  fireEvent.click(await screen.findByTestId("missing-ages-toggle"));
  fireEvent.change(screen.getByTestId("missing-age-input-acct-1"), { target: { value: "2012-04-03" } });
  fireEvent.click(screen.getByTestId("missing-age-save-acct-1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("An age is already on file for this rider. Correct it from the rider's record."));
  fireEvent.click(screen.getByTestId("missing-ages-later"));
  expect(screen.queryByTestId("missing-ages-prompt")).toBeNull();
});


// Founder item 14 (9 Nov 2026): "under 13" without a date, where the list allows it.
test("a profile the list allows is recorded as under 13 with no date", async () => {
  api.get.mockResolvedValue({ data: { items: [
    { kind: "student_profile", target_id: "sp-9", user_id: null, name: "Dot", relation: "rider", has_guardian: false, can_record_under_13: true },
    { kind: "account", target_id: "acct-1", user_id: "acct-1", name: "Ava Rider", relation: "rider", has_guardian: false },
  ] } });
  render(<MissingAgesPrompt />);
  fireEvent.click(await screen.findByTestId("missing-ages-toggle"));
  expect(screen.queryByTestId("missing-age-under13-acct-1")).toBeNull();          // an account never offers the band
  fireEvent.click(screen.getByTestId("missing-age-under13-sp-9"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/me/ages-to-record/student_profile/sp-9/under-13"));
  expect(toast.success).toHaveBeenCalledWith("Recorded Dot as under 13.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("without the switch the list carries no flag and no Under 13 button shows", async () => {
  api.get.mockResolvedValue({ data: { items: [{ kind: "student_profile", target_id: "sp-1", user_id: null, name: "Cara", relation: "guardian", has_guardian: true }] } });
  render(<MissingAgesPrompt />);
  fireEvent.click(await screen.findByTestId("missing-ages-toggle"));
  expect(screen.queryByTestId("missing-age-under13-sp-1")).toBeNull();
  expect(screen.getByTestId("missing-age-row-sp-1")).not.toHaveTextContent("under 13");
});

test("a guardian is asked for the date of a child recorded as under 13, and the refusal reason shows", async () => {
  api.get.mockResolvedValue({ data: { items: [{ kind: "student_profile", target_id: "sp-2", user_id: null, name: "Eli", relation: "guardian",
    has_guardian: true, under_13_without_date: true, can_record_under_13: false }] } });
  api.put.mockRejectedValue({ response: { data: { detail: "This rider's profile is linked to a login." } } });
  render(<MissingAgesPrompt />);
  fireEvent.click(await screen.findByTestId("missing-ages-toggle"));
  expect(screen.getByTestId("missing-age-row-sp-2")).toHaveTextContent("Eli · recorded as under 13, date of birth needed");
  expect(screen.queryByTestId("missing-age-under13-sp-2")).toBeNull();
  fireEvent.change(screen.getByTestId("missing-age-input-sp-2"), { target: { value: "2016-02-02" } });
  fireEvent.click(screen.getByTestId("missing-age-save-sp-2"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/me/ages-to-record/student_profile/sp-2", { birthdate: "2016-02-02" }));
  expect(toast.error).toHaveBeenCalledWith("This rider's profile is linked to a login.");
});
