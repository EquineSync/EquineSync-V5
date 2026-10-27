// FF-25-R007: a private AI comparison of equipment you may use; it reserves and orders nothing.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import EquipmentComparisonCard from "./EquipmentComparisonCard";

beforeEach(() => jest.resetAllMocks());

const CONTEXT = { source_version: "v1", configured: true, horse: { id: "h1", name: "Comet" }, sources: [
  { id: "item:eq_jump", item_id: "eq_jump", label: "Jump saddle", owner: "barn", values: { condition: "good", location: "Rack 3" },
    loan_status: { on_loan: false } },
  { id: "item:eq_gp", item_id: "eq_gp", label: "GP saddle", owner: "barn", values: { condition: "fair" },
    loan_status: { on_loan: true, due_back: null } },
] };
const VIEW = { job: { status: "draft_ready" }, source_current: true, comparison: { dropped_uncited_points: 1, points: [
  { text: "The jump saddle is free; the GP saddle is out.", fit_checks: ["Check the tree width"], source_ids: ["item:eq_jump", "item:eq_gp"],
    items: [{ item_id: "eq_jump", name: "Jump saddle", condition: "good", location: "Rack 3", loan_status: { on_loan: false } },
            { item_id: "eq_gp", name: "GP saddle", condition: "fair", location: null, loan_status: { on_loan: true } }] }] } };

const reply = (caps) => (url) => Promise.resolve({ data: url.endsWith("/capabilities") ? caps
  : url.endsWith("/context") ? CONTEXT : VIEW });

test.each([
  ["the switch is off", { enabled: false, configured: false, may_compare: false }],
  ["the person may not compare for this horse", { enabled: true, configured: true, may_compare: false }],
])("renders nothing when %s", async (_label, caps) => {
  api.get.mockImplementation(reply(caps));
  const { container } = render(<EquipmentComparisonCard horseId="h1" />);
  await act(async () => {});  // let the capabilities answer land
  expect(api.get).toHaveBeenCalledWith("/ai/equipment-comparison/capabilities", { params: { horse_id: "h1" } });
  expect(container).toBeEmptyDOMElement();
});

test("says when the list of equipment is cut", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, configured: true, may_compare: true }
    : { ...CONTEXT, total: 700, truncated: true } }));
  render(<EquipmentComparisonCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("comparison-open"));
  expect(await screen.findByTestId("comparison-truncated")).toHaveTextContent("Showing 2 of 700 items");
});

test("compares chosen items for a stated need and shows today's facts beside each point", async () => {
  api.get.mockImplementation(reply({ enabled: true, configured: true, may_compare: true }));
  api.post.mockResolvedValue({ data: { job: { status: "draft_ready" } } });
  render(<EquipmentComparisonCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("comparison-open"));
  expect(api.get).toHaveBeenCalledWith("/ai/equipment-comparison/context", { params: { horse_id: "h1" } });
  expect(await screen.findByText("GP saddle")).toBeInTheDocument();
  expect(screen.getByText(/fair · on loan/)).toBeInTheDocument();
  expect(screen.getByTestId("comparison-prepare")).toBeDisabled();  // needs a choice and a need
  fireEvent.click(screen.getByTestId("comparison-source-eq_jump"));
  fireEvent.click(screen.getByTestId("comparison-source-eq_gp"));
  fireEvent.change(screen.getByLabelText("What the equipment is for"), { target: { value: "A jumping saddle" } });
  fireEvent.click(screen.getByTestId("comparison-prepare"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/ai/equipment-comparison/prepare", expect.objectContaining({
    horse_id: "h1", source_version: "v1", source_ids: ["item:eq_jump", "item:eq_gp"], need: "A jumping saddle" })));
  const points = await screen.findByTestId("comparison-points");
  expect(points).toHaveTextContent("The jump saddle is free; the GP saddle is out.");
  expect(points).toHaveTextContent("Jump saddle: good · Rack 3 · not on loan");
  expect(points).toHaveTextContent("GP saddle: fair · location not recorded · on loan");
  expect(points).toHaveTextContent("Check: Check the tree width");
  expect(points).toHaveTextContent("1 point(s) left out");
});

test("says so when AI drafting is not configured", async () => {
  api.get.mockImplementation(reply({ enabled: true, configured: false, may_compare: true }));
  render(<EquipmentComparisonCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("comparison-open"));
  expect(await screen.findByText("AI drafting is not configured here.")).toBeInTheDocument();
  expect(screen.getByTestId("comparison-prepare")).toBeDisabled();
});
