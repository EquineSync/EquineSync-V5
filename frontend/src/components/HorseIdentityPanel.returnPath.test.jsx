// The lead, 14 Nov 2026: in the native shell the urgent change's "Open the other profile's care plan" link navigates
// in-app (never a WebView's new tab), so the person must find the form as they left it when they come back. The
// editor's draft is kept by useCareEditor (useRegisteredEditor -> useProtectedDraft: the form's registered fields are
// written on every change and handed back through setForm when the editor opens again). The stand-in below does
// exactly that, keeping the last form per editor across unmount, so this pins the panel's side of the contract: the
// profile picked and the reason come back, and the tick, which is not part of the form, does not.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";

const mockSaved = {};
jest.mock("../hooks/useCareRead", () => ({ __esModule: true, default: () => require("../lib/api").api.get }));
jest.mock("../hooks/useCareEditor", () => {
  const React = require("react");
  return { __esModule: true, default: (options) => {
    React.useEffect(() => { const saved = mockSaved[options.name]; if (saved) options.setForm(saved); }, []);   // restore on open
    React.useEffect(() => { mockSaved[options.name] = options.form; });                                       // written on change
    return { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
             capture: () => () => true, guardLeave: (action) => action(), execute: jest.fn() };
  } };
});
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => true }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import HorseIdentityPanel from "./HorseIdentityPanel";

const urgent = { change_id: "cic_1", change_version: 3, what: "feeding", reason: "Colic watch", changed_at: "2026-11-13" };

function OtherProfile() {
  const navigate = useNavigate();
  return <button type="button" onClick={() => navigate(-1)} data-testid="back-from-other-profile">Back</button>;
}

test("in the native shell the link goes in-app, and coming back finds the profile and reason, unticked", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1/identity") return Promise.resolve({ data: {
      horse: { id: "h1", name: "Comet", lifecycle_state: null }, identity_fields: ["name"], passport: null, corrections: [],
      merged_from: [], merged_into: null, duplicate_candidates: [{ id: "h2", name: "Comet", match: "name" }] } });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }, { id: "h2", name: "Comet" }] });
    if (url.includes("merge-preview")) return Promise.resolve({ data: { moves: {}, refused: [], version: "v9", own_care_plan_stays: true, other_urgent_change: urgent } });
    return Promise.resolve({ data: [] });
  });
  render(<MemoryRouter initialEntries={["/horses/h1"]}><Routes>
    <Route path="/horses/h1" element={<HorseIdentityPanel horseId="h1" />} />
    <Route path="/horses/h2" element={<OtherProfile />} />
  </Routes></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-duplicate-candidate-h2"));
  await screen.findByTestId("merge-urgent-change");
  await userEvent.type(screen.getByTestId("horse-reconcile-reason"), "Twice");
  await userEvent.click(screen.getByTestId("merge-urgent-change-read"));
  const link = screen.getByTestId("merge-urgent-change-open-plan");
  expect(link).not.toHaveAttribute("target");                         // never a new tab in the shell
  expect(link).toHaveAttribute("href", "/horses/h2?tab=care#care-plan-changes");
  await userEvent.click(link);
  await userEvent.click(await screen.findByTestId("back-from-other-profile"));
  await waitFor(() => expect(screen.getByTestId("horse-reconcile-source")).toHaveValue("h2"));
  expect(screen.getByTestId("horse-reconcile-reason")).toHaveValue("Twice");
  expect(await screen.findByTestId("merge-urgent-change-read")).not.toBeChecked();   // the preview is read again
  expect(screen.getByTestId("horse-reconcile-submit")).toBeDisabled();
});
