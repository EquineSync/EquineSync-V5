// A rider who owns a horse has the list, from the server's owned mark; one who owns nothing is sent home, as before.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import OwnerHorses from "./OwnerHorses";

let mockUser = { id: "r", role: "rider", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: () => null }));
jest.mock("../components/EquipmentComparisonCard", () => () => null);
jest.mock("../components/TackLoansCard", () => () => null);
jest.mock("../components/OwnerTackCard", () => () => null);
jest.mock("../components/TackRecommendationsCard", () => ({ MyTackRecommendations: () => null }));
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: () => null }));

const mount = () => render(
  <MemoryRouter initialEntries={["/my-horses"]}>
    <Routes><Route path="/my-horses" element={<OwnerHorses />} /><Route path="*" element={<div data-testid="home" />} /></Routes>
  </MemoryRouter>,
);
beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "r", role: "rider", barn_id: "barn" }; });

test("a rider sees the horses they own, not the ones they ride", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "a", name: "Mine", owned: true }, { id: "b", name: "Ridden" }] } });
  mount();
  expect(await screen.findByText("Mine")).toBeInTheDocument();
  expect(screen.queryByText("Ridden")).toBeNull();
});

test("a rider who owns nothing goes home", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "b", name: "Ridden" }] } });
  mount();
  await waitFor(() => expect(screen.getByTestId("home")).toBeInTheDocument());
});

test("a horse owner keeps every horse on the list", async () => {
  mockUser = { id: "o", role: "horse_owner", barn_id: "barn" };
  api.get.mockResolvedValue({ data: { items: [{ id: "a", name: "Mine", owned: true }, { id: "b", name: "Leased" }] } });
  mount();
  expect(await screen.findByText("Leased")).toBeInTheDocument();
});
