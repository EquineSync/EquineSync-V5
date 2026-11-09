// Founder, 8 Nov 2026 (item 9): Help on a horse's profile lists who to turn to, owner first for anyone but the owner.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
import { api } from "../lib/api";
import HorseHelp from "./HorseHelp";

const list = { horse_id: "h1", horse_name: "Bella", items: [
  { kind: "owner", label: "Owner", name: "Olive Owner", company: null },
  { kind: "trainer", label: "Trainer", name: "Terry Trainer", company: null },
  { kind: "farrier", label: "Farrier", name: "Fay Farrier", company: "Fay's Forge" },
  { kind: "vet", label: "Vet", name: { not: "text" }, company: null }] };
beforeEach(() => api.get.mockReset());

test("Help opens the list, owner first, with each person's role and company", async () => {
  api.get.mockResolvedValue({ data: list });
  render(<HorseHelp horseId="h1" />);
  const button = await screen.findByTestId("horse-help-button");
  expect(button).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByTestId("horse-help-list")).toBeNull();
  await userEvent.click(button);
  const rows = screen.getAllByRole("listitem");
  expect(rows.map((r) => r.textContent)).toEqual(["Olive OwnerOwner",
    "Terry TrainerTrainer", "Fay FarrierFarrier · Fay's Forge"]);
  expect(screen.getByText("Who to turn to for Bella")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/help");
});

test.each([404, 403, 500])("nothing shows when the server does not offer Help (%s)", async (status) => {
  api.get.mockRejectedValue(Object.assign(new Error("x"), { response: { status } }));
  const { container } = render(<HorseHelp horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test("an empty list says so", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", horse_name: "Bella", items: [] } });
  render(<HorseHelp horseId="h1" />);
  await userEvent.click(await screen.findByTestId("horse-help-button"));
  expect(screen.getByRole("status")).toHaveTextContent("No care providers are recorded for this horse yet.");
});

test("with no owner who may be named, the fixed line says to contact the barn", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", horse_name: "Bella", owner_note: "Contact the barn to reach this horse's owner.",
    items: [{ kind: "trainer", label: "Trainer", name: "Terry Trainer", company: null }] } });
  render(<HorseHelp horseId="h1" />);
  await userEvent.click(await screen.findByTestId("horse-help-button"));
  expect(screen.getByTestId("horse-help-owner-note")).toHaveTextContent("Contact the barn to reach this horse's owner.");
  expect(screen.queryByRole("status")).toBeNull();
});

test("a note with nobody else listed still says no providers are recorded", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", horse_name: "Bella", owner_note: "Contact the barn to reach this horse's owner.", items: [] } });
  render(<HorseHelp horseId="h1" />);
  await userEvent.click(await screen.findByTestId("horse-help-button"));
  expect(screen.getByTestId("horse-help-owner-note")).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("No care providers are recorded for this horse yet.");
  expect(screen.queryByRole("list")).toBeNull();
});
