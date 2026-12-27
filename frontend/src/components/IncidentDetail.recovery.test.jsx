// FF-39-R001/R002: the incident panel keeps one private copy for its escalation, resolution, evidence and stopped care.
// Recording one of them clears only what it sent.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { InputRecoveryProvider } from "../context/InputRecoveryContext";
import { api } from "../lib/api";
import { emptyStore, kept, settle } from "../testSupport/keptDraftStore";
import IncidentDetail from "./IncidentDetail";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../lib/vetDisclaimer", () => ({ readDisclaimer: () => Promise.resolve({ due: null }), agreeToDisclaimer: jest.fn(), textChanged: () => false }));
jest.mock("../lib/protectedDraftJournal", () => require("../testSupport/keptDraftStore").journal);

const show = () => render(<MemoryRouter><InputRecoveryProvider><IncidentDetail incidentId="i1" /></InputRecoveryProvider></MemoryRouter>);
beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  emptyStore(); api.get.mockReset(); api.post.mockReset();
  api.get.mockImplementation(async (url) => ({ data: url === "/incidents/i1" ? { id: "i1", title: "Loose in the lane", status: "open", escalations: [], evidence: [], escalation_levels: ["manager", "vet"], emergency_contacts: [] }
    : url.startsWith("/editor-sources/") ? { source_version: "source-1" } : [] }));
  api.post.mockImplementation(async (path, body) => { const [, , adapter, action] = path.split("/");
    return { data: { state: "completed", adapter, action, request_id: body.request_id, result: { id: "i1" } } }; });
});

test("recording a statement leaves an unfinished resolution in the draft, and the statement out of it", async () => {
  const view = show();
  await userEvent.type(await screen.findByTestId("incident-resolve-text"), "Gate latch replaced");
  await userEvent.type(screen.getByTestId("incident-evidence-text"), "Saw him jump the gate");
  await waitFor(() => expect(screen.getByTestId("incident-evidence-submit")).toBeEnabled());
  await userEvent.click(screen.getByTestId("incident-evidence-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); await settle();
  const [copy] = [...kept.values()].map((value) => JSON.parse(value));
  expect(copy.form).toEqual(expect.objectContaining({ evText: "", resolution: "Gate latch replaced" }));
  expect(copy.pendingCreate).toBeNull();
  view.unmount(); show(); await settle();
  expect(await screen.findByTestId("incident-resolve-text")).toHaveValue("Gate latch replaced");
  expect(screen.getByTestId("incident-evidence-text")).toHaveValue("");
});
