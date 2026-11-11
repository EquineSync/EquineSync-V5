// FF-46-R008-F1: what an owner shares has to reach a barn screen. The rows are what the real route returns
// (__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { HistorySection } from "./CareLedgerTab";
import routes from "./__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

const visits = routes.ledger_history.items.filter((row) => row.entry_type === "provider_visit");
const shared = visits.find((row) => row.shared_words);
const unshared = visits.find((row) => !row.shared_words);
const show = () => render(<MemoryRouter><HistorySection horseId="pvs-h1" /></MemoryRouter>);

beforeEach(() => { api.get.mockReset(); api.get.mockResolvedValue({ data: routes.ledger_history }); });

test("barn staff read the words an owner shared, and who shared them", async () => {
  show();
  const words = await screen.findByTestId(`history-shared-words-${shared.id}`);
  expect(words).toHaveTextContent(shared.shared_words.service_performed);
  expect(words).toHaveTextContent(shared.shared_words.notes);
  expect(within(words).getByText("Shared by the owner")).toBeInTheDocument();
});

test("a visit nobody shared shows none", async () => {
  expect(unshared).toBeTruthy();
  show();
  await screen.findByTestId(`history-entry-provider_visit-${unshared.id}`);
  expect(screen.queryByTestId(`history-shared-words-${unshared.id}`)).toBeNull();
});

test("older history stays reachable, so a shared visit a page of daily checks pushed back can be read", async () => {
  const check = (n) => ({ entry_type: "daily_check", id: `check-${n}`, ts: `2026-10-${String(30 - (n % 28)).padStart(2, "0")}T0${n % 10}:00:00+00:00`, check_type: "water", status: "ok" });
  const page = Array.from({ length: 50 }, (_, n) => check(n));
  api.get.mockResolvedValueOnce({ data: { items: page } }).mockResolvedValueOnce({ data: { items: [shared] } });
  show();
  fireEvent.click(await screen.findByTestId("history-show-more"));
  expect(await screen.findByTestId(`history-shared-words-${shared.id}`)).toBeInTheDocument();
  expect(api.get.mock.calls[1][1].params).toEqual({ limit: 50, before: page[49].ts });
  expect(screen.queryByTestId("history-show-more")).toBeNull();
  expect(screen.getByTestId("history-entry-daily_check-check-0")).toBeInTheDocument();
});

test("a failed page says so and can be tried again; a short history offers no more", async () => {
  const page = Array.from({ length: 50 }, (_, n) => ({ entry_type: "audit", id: `a-${n}`, ts: `2026-10-01T00:00:${String(59 - n).padStart(2, "0")}+00:00`, section: "s", action: "a" }));
  api.get.mockResolvedValueOnce({ data: { items: page } }).mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: { items: [] } });
  const { unmount } = show();
  fireEvent.click(await screen.findByTestId("history-show-more"));
  expect(await screen.findByTestId("history-more-error")).toHaveTextContent("Could not load more history.");
  fireEvent.click(screen.getByTestId("history-show-more"));
  await waitFor(() => expect(screen.queryByTestId("history-show-more")).toBeNull());
  unmount();
  show();
  await screen.findByTestId(`history-shared-words-${shared.id}`);
  expect(screen.queryByTestId("history-show-more")).toBeNull();
});

test("a guardian's share says so", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...shared, shared_words: { ...shared.shared_words, acting_for_minor: true } }] } });
  show();
  expect(await screen.findByTestId(`history-shared-words-${shared.id}`)).toHaveTextContent("Shared by the owner's guardian");
});

// Founder 14a: with visit_attribution on, the barn's history names who made each visit and their practice.
test("with attribution on, a visit names who made it and their practice, or says it wasn't recorded", async () => {
  const visit = routes.ledger_history_attributed.items.find((row) => row.entry_type === "provider_visit" && row.attribution);
  expect(visit).toBeTruthy();
  api.get.mockResolvedValue({ data: { items: [{ ...visit, attribution: { name: visit.attribution.name, practice: null } }] } });
  show();
  const row = await screen.findByTestId(`history-entry-provider_visit-${visit.id}`);
  expect(row).toHaveTextContent(`${visit.attribution.name} · Practice not recorded`);
});
