// FF-46-R010: a click that gives its control no focus, as in Safari, on a visit's complaint form. There the browser has
// already dropped focus when Cancel is pressed, so nothing that had it goes away with the form: only Cancel itself can
// say where focus goes. (VisitComplaints.test.jsx presses as a keyboard does.)
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../lib/api";
import OwnerProviderVisitsPanel from "../../components/OwnerProviderVisitsPanel";

jest.mock("../../lib/api", () => {
  const actual = jest.requireActual("../../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
const mockContext = {
  capture: mockCapture, requestConfig: { _expectedUser: "owner-1", _expectedBarn: "barn-1" }, locked: false, user: { id: "owner-1" },
};
jest.mock("../../hooks/useOperationalRecovery", () => ({
  ...jest.requireActual("../../hooks/useOperationalRecovery"),
  useOperationalContext: () => mockContext,
}));

const visit = {
  id: "pv-1", horse_id: "h1", barn_id: "barn-1", provider_user_id: "prov-1", provider_name: "Dr. Vet", category: "vet",
  service: "Re-shoe", timing: { mode: "day", day: "2026-12-01" }, created_at: "2026-11-20T10:00:00Z", state: "completed",
  result: null, result_history: [], request_id: null, can_complain: true,
};
const click = (control) => { act(() => document.activeElement.blur()); fireEvent.click(control); };

test("a click on Cancel that has no focus of its own still puts it back on the button that opened the form", async () => {
  api.get.mockImplementation((url) => Promise.resolve({
    data: url === "/disputes" ? { items: [], kinds: ["service_complaint"] } : { items: [visit] },
  }));
  render(<MemoryRouter><OwnerProviderVisitsPanel horseId="h1" /></MemoryRouter>);
  click(await screen.findByTestId("owner-visit-complain-pv-1"));
  expect(screen.getByTestId("dispute-intake-summary-pv-1")).toHaveFocus();
  click(within(screen.getByTestId("dispute-intake-form-pv-1")).getByText("Cancel"));
  expect(screen.queryByTestId("dispute-intake-form-pv-1")).toBeNull();
  expect(screen.getByTestId("owner-visit-complain-pv-1")).toHaveFocus();
  expect(api.post).not.toHaveBeenCalled();
});
