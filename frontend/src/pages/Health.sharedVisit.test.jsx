// G-071: a vet visit for several horses reaches a reader who may not read every one of them with its cost held (null).
// A held cost is no cost line, never "$0.00"; a recorded cost, zero included, shows as before.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import Health from "./Health";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/ownerNeeded", () => ({ withMergedHorses: () => ({}) }));

const VISIT = { id: "v-shared", horse_id: "h1", title: "Vet visit", date: "2026-12-20", vet_name: "Dr Vale", type: "dental" };
const serve = (vet) => api.get.mockImplementation((path) => Promise.resolve({
  data: path.startsWith("/vet-records") ? vet : path.startsWith("/tasks") ? { items: [] } : [],
}));
const mount = async () => { await act(async () => { render(<Health />); }); };

test("a held cost shows no cost line", async () => {
  serve([{ ...VISIT, cost: null }]);
  await mount();
  expect(screen.getByText(/Vet visit/)).toBeInTheDocument();
  expect(screen.queryByTestId("vet-cost-v-shared")).toBeNull();
  expect(screen.queryByText("$0.00")).toBeNull();
});

test("a recorded cost shows, zero included", async () => {
  serve([{ ...VISIT, id: "v-paid", cost: 120 }, { ...VISIT, id: "v-free", cost: 0 }]);
  await mount();
  expect(screen.getByTestId("vet-cost-v-paid")).toHaveTextContent("$120.00");
  expect(screen.getByTestId("vet-cost-v-free")).toHaveTextContent("$0.00");
});
