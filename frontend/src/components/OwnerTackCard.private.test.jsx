// A private workspace (FD-44) is not a barn, so its owner is not offered "Kept at this barn".
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner", barn_id: "ws-o1", workspace: "private" } }) }));
import { api } from "../lib/api";
import { OwnerTackCard } from "./OwnerTackCard";

test("a private workspace keeps tack with the owner only", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, categories: ["saddle"], conditions: ["good"] } : [] }));
  api.post.mockResolvedValue({ data: {} });
  render(<OwnerTackCard />);
  const kept = await screen.findByRole("checkbox");
  expect(kept).toBeDisabled();
  expect(kept).not.toBeChecked();
  fireEvent.change(screen.getByLabelText("Tack item name"), { target: { value: "My saddle" } });
  fireEvent.click(screen.getByTestId("owner-tack-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-tack", expect.objectContaining({ kept_at_barn_id: null })));
});
