import React from "react";
import { render, screen } from "@testing-library/react";
import Competitions from "./Competitions";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (v) => String(v) }));
jest.mock("../components/QuickAddSheet", () => () => null);

const record = (id, entry_status, extra = {}) => ({ id, data: { show_name: `Show ${id}`, start_date: "2026-11-14", entry_status, ...extra } });

// FF-17-R012: the page holds the barn's own records; nothing may read as if EquineSync sent or received an entry.
test("entry states read as the barn's own marks, never as a submission EquineSync made", async () => {
  api.get.mockResolvedValue({ data: { records: [record("a", "planning", { results: "2nd of 9" }), record("b", "submitted")] } });
  render(<Competitions />);
  expect(await screen.findByText("Show b")).toBeInTheDocument();
  expect(screen.getByText(/EquineSync does not send entries to a show office/)).toBeInTheDocument();
  expect(screen.getAllByText("Marked submitted").length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: "Submit" })).toBeNull();
  expect(screen.getAllByRole("button", { name: "Mark submitted" })).toHaveLength(1);
  expect(screen.getAllByText(/Result notes \(unverified\)/).length).toBeGreaterThan(0);
});
