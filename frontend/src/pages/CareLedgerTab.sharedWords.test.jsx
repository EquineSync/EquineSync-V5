// FF-46-R008-F1: what an owner shares has to reach a barn screen. The rows are what the real route returns
// (__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { HistorySection } from "./CareLedgerTab";
import routes from "./__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

const visits = routes.ledger_history.items.filter((row) => row.entry_type === "provider_visit");
const shared = visits.find((row) => row.shared_words);
const unshared = visits.find((row) => !row.shared_words);
const show = () => render(<MemoryRouter><HistorySection horseId="pvs-h1" /></MemoryRouter>);

beforeEach(() => { api.get.mockResolvedValue({ data: routes.ledger_history }); });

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

test("a guardian's share says so", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...shared, shared_words: { ...shared.shared_words, acting_for_minor: true } }] } });
  show();
  expect(await screen.findByTestId(`history-shared-words-${shared.id}`)).toHaveTextContent("Shared by the owner's guardian");
});
