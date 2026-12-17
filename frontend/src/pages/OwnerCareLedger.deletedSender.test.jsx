// Account deletion, owner side: what an owner's care page shows of a care message another owner of the horse sent, and
// of a lessee's request relayed to them, once that person deleted their account. Rows as the server returns them
// afterward (backend/core/service_request_deletion.py; core/care_owner_requests.py _forget, _project).
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
const mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "account", ready: true, update: jest.fn(), preserve: jest.fn().mockResolvedValue(true),
  complete: jest.fn().mockResolvedValue(true), guardLeave: (leave) => leave() }) }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/HealthReviewGrantToggle", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

const REMOVED = "The message was removed when its sender's account was deleted.";
const ASKED = "2026-11-01T10:00:00+00:00", CLOSED = "2026-11-20T10:00:00+00:00";
const request = (over = {}) => ({ id: "cor_1", horse_id: "horse", category: "care_change", details: "Half ration while on box rest", duration: "ongoing",
  temporary: null, service: null, visibility: null, price: null, attachments: [], status: "submitted", requested_by: { user_id: "owner", name: "Olive Owner" },
  created_at: ASKED, closed: null, status_history: [{ status: "submitted", at: ASKED, by: "owner" }], temporary_state: null, ...over });

const show = ({ recent = [], requests = [] }) => {
  const answers = {
    "/horse-ledger/horse/owner-summary": { horse_id: "horse", care_status: "all_clear", summary_cards: [], training_summary: {},
      visible_sections: { identity: { name: "Synthetic Juniper" } }, recent_owner_requests: recent },
    "/horses/horse/care-requests": { items: requests },
    "/horses/horse/care-requests/services": { items: [], asking_as: "owner" },
  };
  api.get.mockImplementation(async (path) => {
    if (answers[path]) return { data: answers[path] };
    throw Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not Found" } } });
  });
  return render(<MemoryRouter initialEntries={["/my-horses/requests/horse"]}><Routes>
    <Route path="/my-horses/requests/:horseId" element={<OwnerCareLedger purpose="requests" />} /></Routes></MemoryRouter>);
};

beforeEach(() => { jest.clearAllMocks(); });

test("a care message says it was removed, or keeps its service type line; the barn's note and other messages stay", async () => {
  show({ recent: [
    { id: "r-mine", message: "Any update on her coat?", status: "new", created_at: ASKED },
    { id: "r-gone", message: "", status: "resolved", created_at: ASKED, sender_deleted_at: CLOSED, staff_note: "Friday is free." },
    { id: "r-type", message: "Service type: grooming", status: "resolved", created_at: ASKED, sender_deleted_at: CLOSED }] });
  const gone = await screen.findByTestId("owner-request-row-r-gone");
  expect(within(gone).getByText(REMOVED)).toBeInTheDocument();
  expect(within(gone).getByText("Friday is free.")).toBeInTheDocument();
  expect(within(screen.getByTestId("owner-request-row-r-type")).getByText("Service type: grooming")).toBeInTheDocument();
  expect(within(screen.getByTestId("owner-request-row-r-mine")).getByText("Any update on her coat?")).toBeInTheDocument();
  expect(screen.getAllByText(REMOVED)).toHaveLength(1);
});

test("a lessee's request relayed to the owner shows as withdrawn and from a deleted account, with nothing to press", async () => {
  show({ requests: [request(), request({ id: "cor_lessee", requested_as: "lessee", details: null, status: "withdrawn", sender_deleted: true,
    requested_by: { user_id: "lessee-1", name: "Deleted User" },
    closed: { status: "withdrawn", at: CLOSED, by: { user_id: null, name: null }, reason: null } })] });
  const cleared = await screen.findByTestId("owner-change-request-cor_lessee"), own = screen.getByTestId("owner-change-request-cor_1");
  expect(within(cleared).getByTestId("care-request-sender-deleted-cor_lessee")).toHaveTextContent(
    "The account that sent this request was deleted. Anything they wrote on it was removed.");
  expect(within(cleared).getByText(/by Deleted User, as the horse's lessee/)).toBeInTheDocument();
  expect(within(cleared).getByText(/^Withdrawn /)).toBeInTheDocument();
  expect(within(cleared).queryByRole("button")).not.toBeInTheDocument();
  expect(within(own).queryByTestId("care-request-sender-deleted-cor_1")).not.toBeInTheDocument();
  expect(within(own).getByRole("button", { name: "Withdraw request" })).toBeInTheDocument();
});
