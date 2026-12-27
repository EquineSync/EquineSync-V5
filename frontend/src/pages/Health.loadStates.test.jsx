// FF-10-R009: on Health Overview (once Health & Vet), loading, a failed read and an empty list each say so; a failed read is never "No vet
// records yet.", and Try again repeats the reads only.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import Health from "./Health";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/ownerNeeded", () => ({ withMergedHorses: () => ({}) }));

const down = () => Promise.reject(Object.assign(new Error("Network Error"), { isAxiosError: true }));
// path prefix -> answer; anything else answers an empty list
const serve = (routes) => api.get.mockImplementation((path) => {
  const hit = Object.keys(routes).find((prefix) => path.startsWith(prefix));
  return hit ? routes[hit]() : Promise.resolve({ data: path.startsWith("/tasks") ? { items: [] } : [] });
});
const mount = async () => { await act(async () => { render(<Health />); }); };

test("a failed read says so and never reads as nothing on file", async () => {
  serve({ "/vet-records": down, "/injuries": down, "/tasks": down, "/farrier-history": down });
  await mount();
  expect(screen.getByTestId("health-failed-vet-records")).toHaveTextContent("These vet records could not be loaded");
  expect(screen.getByTestId("health-failed-injuries")).toBeInTheDocument();
  expect(screen.getByTestId("health-failed-farrier-visits")).toBeInTheDocument();
  expect(screen.getByTestId("health-failed-visits")).toBeInTheDocument();
  expect(screen.getByText("Not loaded")).toBeInTheDocument();
  expect(screen.queryByText("No vet records yet.")).toBeNull();
  expect(screen.queryByText("No active injuries.")).toBeNull();
  expect(screen.queryByText(/No vet or farrier visits scheduled/)).toBeNull();
});

test("a read that succeeded and found nothing says there is nothing", async () => {
  serve({});
  await mount();
  expect(screen.getByText("No vet records yet.")).toBeInTheDocument();
  expect(screen.getByText("No active injuries.")).toBeInTheDocument();
  expect(screen.getByText(/No vet or farrier visits scheduled/)).toBeInTheDocument();
  expect(screen.getByText("0 scheduled")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("Try again reads again and shows what it finds", async () => {
  let vetDown = true;
  serve({ "/vet-records": () => (vetDown ? down() : Promise.resolve({ data: [{ id: "v1", horse_id: "h1", title: "Coggins", date: "2026-11-01" }] })) });
  await mount();
  expect(screen.getByTestId("health-failed-vet-records")).toBeInTheDocument();
  vetDown = false;
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Try again" })[0]); });
  expect(screen.queryByTestId("health-failed-vet-records")).toBeNull();
  expect(screen.getByText(/Coggins/)).toBeInTheDocument();
});

test("horse names that could not be loaded are said, not hidden", async () => {
  serve({ "/horses": down });
  await mount();
  expect(screen.getByTestId("health-failed-horses")).toHaveTextContent("Horse names could not be loaded");
});

test("while a read is out the section says Loading, never that there is nothing", async () => {
  serve({ "/vet-records": () => new Promise(() => {}) });
  await mount();
  expect(screen.getAllByRole("status").some((el) => el.textContent === "Loading…")).toBe(true);
  expect(screen.queryByText("No vet records yet.")).toBeNull();
});

test("an answer from before Try again never replaces the newer one", async () => {
  let stale;
  let attempt = 0;
  serve({
    "/injuries": () => (++attempt === 1 ? new Promise((resolve) => { stale = resolve; }) : Promise.resolve({ data: [] })),
    "/vet-records": () => (attempt <= 1 ? down() : Promise.resolve({ data: [] })),
  });
  await mount();
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Try again" })[0]); });
  expect(screen.getByText("No active injuries.")).toBeInTheDocument();
  await act(async () => { stale({ data: [{ id: "i-old", horse_name: "Comet", title: "Old cut", status: "active" }] }); });
  expect(screen.queryByText(/Old cut/)).toBeNull();
});

test("a refusal is said in neutral words: no connection hint, no reason, nothing to try again", async () => {
  const refused = () => Promise.reject({ response: { status: 403, data: { detail: "Health records are for barn staff" } } });
  serve({ "/vet-records": refused, "/tasks": refused, "/horses": refused });
  await mount();
  expect(screen.getByTestId("health-refused-vet-records")).toHaveTextContent(/^These vet records aren't available to you\.$/);
  expect(screen.getByTestId("health-refused-visits")).toBeInTheDocument();
  expect(screen.getByText("Not available")).toBeInTheDocument();
  expect(screen.getByTestId("health-refused-horses")).toHaveTextContent("Horse names aren't available to you");
  expect(screen.queryByText(/connection/)).toBeNull();
  expect(screen.queryByText(/barn staff/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByText("No vet records yet.")).toBeNull();
});

test("each section says its own: one refused, another failed", async () => {
  serve({ "/vet-records": () => Promise.reject({ response: { status: 403 } }), "/injuries": down });
  await mount();
  expect(screen.getByTestId("health-refused-vet-records")).toBeInTheDocument();
  expect(screen.queryByTestId("health-failed-vet-records")).toBeNull();
  expect(screen.getByTestId("health-failed-injuries")).toHaveTextContent("Check your connection");
  expect(screen.queryByTestId("health-refused-injuries")).toBeNull();
  expect(screen.getAllByRole("button", { name: "Try again" })).toHaveLength(1);   // only the failed read offers one
});

test("FF-06-R008-A: a corrected vet record shows its label, its history and Correct where the server allows it", async () => {
  serve({
    "/vet-records": () => Promise.resolve({ data: [{ id: "v1", horse_id: "h1", title: "Lameness re-check", date: "2026-11-03",
      correction_state: "corrected", can_correct: true,
      corrections: [{ kind: "corrected", corrected_at: "2026-11-03", before: { title: "Lameness exam" }, after: { title: "Lameness re-check" }, reason: "Typo", corrected_by_name: "Mia" }] }] }),
    "/injuries": () => Promise.resolve({ data: [{ id: "i1", horse_id: "h1", title: "Kicked rail", status: "active",
      correction_state: "entered_in_error", can_correct: false, corrections: [{ kind: "entered_in_error", corrected_at: "2026-11-04", reason: "No injury" }] }] }),
  });
  await mount();
  expect(screen.getByTestId("correction-label-v1")).toHaveTextContent("Corrected");
  expect(screen.getByTestId("correct-v1")).toBeInTheDocument();
  expect(screen.getByTestId("correction-history-toggle-v1")).toBeInTheDocument();
  expect(screen.getByTestId("correction-label-i1")).toHaveTextContent("Entered in error");
  expect(screen.getByTestId("correction-history-toggle-i1")).toBeInTheDocument();
  expect(screen.queryByTestId("correct-i1")).toBeNull();   // the server said this person may not
});

test("FF-06-R008-A: an entry the server sends as removed reads as one line, with nothing of it", async () => {
  serve({
    "/vet-records": () => Promise.resolve({ data: [{ id: "w1", horse_id: "h1", correction_state: "wrong_horse" }] }),
    "/injuries": () => Promise.resolve({ data: [{ id: "w2", horse_id: "h1", correction_state: "wrong_horse" }] }),
  });
  await mount();
  expect(screen.getAllByText("An entry was removed: recorded on the wrong horse.")).toHaveLength(2);
  expect(screen.queryByTestId("correction-label-w1")).toBeNull();
});

test("FF-06-R008-B: an entry's open correction request shows beside it, for staff the server sends it to", async () => {
  serve({
    "/vet-records": () => Promise.resolve({ data: [{ id: "v1", horse_id: "h1", title: "Lameness exam", date: "2026-11-02", can_correct: true }] }),
    "/injuries": () => Promise.resolve({ data: [{ id: "i1", horse_id: "h1", title: "Heel cut", status: "active", can_correct: true }] }),
    "/clinical-correction-requests": () => Promise.resolve({ data: { requests: [
      { id: "ccr_1", collection: "vet_records", record_id: "v1", kind: "typed_wrong", changes: { title: "Lameness re-check" }, reason: "The invoice",
        status: "pending", can_decide: true, requested_by_name: "Owner O", requested_as: "owner", attachments: [] },
      { id: "ccr_2", collection: "injuries", record_id: "i1", kind: "marking", state: "duplicate", reason: "Entered twice",
        status: "pending", can_decide: true, requested_by_name: "Owner O", requested_as: "owner", attachments: [] }] } }),
  });
  await mount();
  expect(await screen.findByTestId("correction-requests-v1")).toHaveTextContent("Title: Lameness re-check");
  expect(screen.getByTestId("correction-requests-i1")).toHaveTextContent("Mark it as duplicate");
});
