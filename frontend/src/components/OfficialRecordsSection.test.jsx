// G1 A15: reviewed official records are listed with their provenance.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s, fmtQuantity: (q, u) => `${q} ${u}` }));
import { api } from "../lib/api";
import OfficialRecordsSection, { provenanceText } from "./OfficialRecordsSection";

test("tickets and inventory rows carry their provenance; an empty lane says so", async () => {
  api.get.mockImplementation((url) => {
    if (url.includes("lane=work_task_repair")) return Promise.resolve({ data: { records: [{ id: "t1", name: "Fix stall 4 latch", type: "repair", priority: "high", due_date: "2026-10-01", status: "open",
      provenance: { source_type: "training_note", source_draft_job_id: "ai_job_9", reviewer_role: "barn_manager", source_hash: "abcdef1234567890" } }] } });
    return Promise.resolve({ data: { records: [] } });
  });
  render(<OfficialRecordsSection refreshKey="x" />);
  expect(await screen.findByTestId("ai-official-record-t1")).toHaveTextContent("Fix stall 4 latch");
  expect(screen.getByTestId("ai-official-record-provenance-t1")).toHaveTextContent("from training note · draft ai_job_9 · reviewed by barn manager · source abcdef123456…");
  expect(screen.getByTestId("ai-official-records-empty-inventory_supply")).toBeInTheDocument();
});

test("provenanceText leaves out what is missing", () => {
  expect(provenanceText({ source_type: "invoice" })).toBe("from invoice");
  expect(provenanceText(null)).toBe("");
});


test("official readback distinguishes unknown stock from confirmed zero", async () => {
  api.get.mockImplementation(async (url) => ({ data: { records: url.includes("lane=inventory_supply") ? [
    { id: "unknown", name: "Hay", quantity: null, unit: "bales" },
    { id: "zero", name: "Sponge", quantity: 0, unit: "pieces" },
  ] : [] } }));
  render(<OfficialRecordsSection refreshKey="quantity" />);
  expect(await screen.findByTestId("ai-official-record-unknown")).toHaveTextContent("Current quantity unknown");
  expect(screen.getByTestId("ai-official-record-zero")).toHaveTextContent("0 pieces");
  expect(screen.getByTestId("ai-official-record-zero")).not.toHaveTextContent("Current quantity unknown");
});
