// A rider who owns a horse has the list, from the server's owned mark; one who owns nothing is sent home, as before.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import OwnerHorses from "./OwnerHorses";

let mockUser = { id: "r", role: "rider", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: ({ horseId }) => <div data-testid={`tack-${horseId}`} /> }));
jest.mock("../components/EquipmentComparisonCard", () => () => null);
jest.mock("../components/TackLoansCard", () => () => null);
jest.mock("../components/OwnerTackCard", () => () => null);
jest.mock("../components/TackRecommendationsCard", () => ({ MyTackRecommendations: () => null }));
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: ({ horses }) => <div data-testid="orders" data-names={horses.map((h) => h.name).join(",")} /> }));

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

test("a rider who guards a ward sees that horse too, not the ones they only ride", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "w", name: "Ward", guarded: true }, { id: "b", name: "Ridden" }] } });
  mount();
  expect(await screen.findByText("Ward")).toBeInTheDocument();
  expect(screen.queryByText("Ridden")).toBeNull();
});

test("a ward's horse opens from the list but offers no action only its owner can take", async () => {
  mockUser = { id: "o1", role: "horse_owner", barn_id: "barn" };
  api.get.mockResolvedValue({ data: { items: [{ id: "a", name: "Mine", owned: true }, { id: "w", name: "Ward", guarded: true }] } });
  mount();
  expect(await screen.findByTestId("tack-a")).toBeInTheDocument();
  expect(screen.queryByTestId("tack-w")).toBeNull();
  expect(screen.getByTestId("orders")).toHaveAttribute("data-names", "Mine");
  expect(screen.getByRole("link", { name: "Ward" })).toHaveAttribute("href", "/owner/horses/w");
});
