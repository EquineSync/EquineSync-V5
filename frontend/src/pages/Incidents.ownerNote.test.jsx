// Owner notices PR 1 (FF-41-R003, #1700 7904421907): once a horse is chosen on the report form, the reporter is told
// that its owner can read the report. Today nothing says so.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const mockSheet = { form: {} };
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: (props) => (props.open
  ? <div data-testid="sheet">{props.renderTop?.(mockSheet.form, { fill: () => {} })}</div> : null) }));
jest.mock("../components/IncidentDraft", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/PendingWrites", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/SyncConflictsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/ProtectedReportCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/IncidentDetail", () => ({ __esModule: true, default: () => null }));
jest.mock("../lib/writeQueue", () => ({ subscribe: () => () => {}, prepareQueueKey: async () => {} }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
import { api } from "../lib/api";
import Incidents from "./Incidents";

beforeEach(() => {
  api.get.mockImplementation((url) => Promise.resolve({
    data: url === "/horses" ? [{ id: "h1", name: "Comet" }] : [] }));
});

async function openForm(form) {
  mockSheet.form = form;
  render(<MemoryRouter><Incidents /></MemoryRouter>);
  await screen.findByText("No incidents reported");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses"));
  fireEvent.click(screen.getByTestId("incidents-add-btn"));
  return screen.findByTestId("sheet");
}

test("a chosen horse's owner can read the report, and the form says so", async () => {
  const sheet = await openForm({ horse_id: "h1" });
  await waitFor(() => expect(screen.queryByText("Comet's owner can read this report.")).toBeInTheDocument());
  expect(sheet).toContainElement(screen.getByTestId("incidents-add-owner-note"));
});

test.each([[{}], [{ horse_id: "__none__" }]])("with no horse chosen it says nothing about an owner (%j)",
  async (form) => {
  await openForm(form);
  expect(screen.queryByTestId("incidents-add-owner-note")).not.toBeInTheDocument();
  expect(screen.queryByText(/owner can read/)).not.toBeInTheDocument();
  });
