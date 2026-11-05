// FF-46-R009 part C: an accepted handover adds a grant, so the Ledger access the handover panel points to reads again.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

let mockReads = 0;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: jest.fn() } }));
jest.mock("../components/OwnerHandoverPanel", () => {
  const { createElement } = require("react");
  return ({ onDecided }) => createElement("button", { type: "button", onClick: onDecided }, "Decide");
});
jest.mock("../components/HorseLedgerAccessPanel", () => {
  const { useEffect } = require("react");
  return () => { useEffect(() => { mockReads += 1; }, []); return null; };
});
const summary = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [], visible_sections: { identity: { name: "Juniper" } }, recent_owner_requests: [], training_summary: {} };

test("a handover's decision makes Ledger access read again", async () => {
  api.get.mockResolvedValue({ data: summary });
  render(<MemoryRouter initialEntries={["/owner/horses/Juniper"]}><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
  fireEvent.click(await screen.findByText("Decide"));
  await waitFor(() => expect(mockReads).toBe(2));
});
