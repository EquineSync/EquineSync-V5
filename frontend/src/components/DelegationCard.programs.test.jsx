// FF-13-R001: a delegate holding training:write can't open Training Sessions, so the way to the program editor is their
// own delegation row on this card: "Training Programs", shown only while that delegation is live, names training:write
// and is to the signed-in person, whose session holds the capability (the editor's route guard reads it).
import React from "react";
const mockScope = { _expectedUser: "me", _expectedBarn: "barn" };
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "ready" }, read: require("../lib/api").api.get,
  refreshSource: jest.fn(), capture: () => () => true, sourceReview: null, reviewSource: async () => false,
  acceptReviewedSource: () => {}, requestConfig: mockScope, guardLeave: (action) => action(), execute: async () => null,
}) }));
const mockAuth = { current: null };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth.current }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s,
  sessionIdentity: { get: () => ({ userId: "me", barnId: "barn" }) }, activeBarn: { get: () => null } }));
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import DelegationCard from "./DelegationCard";

const delegate = (extra = {}) => ({ id: "me", role: "groom", barn_id: "barn", delegated_capabilities: ["training:write"], ...extra });
const row = (extra = {}) => ({ id: "d1", from_user_id: "trainer-1", from_name: "Tess Trainer", to_user_id: "me", to_name: "Gus Groom",
  capabilities: ["training:write"], starts_at: "2026-12-01", ends_at: "2026-12-31", reason: "Away at a show", status: "active", live: true, ...extra });
const listing = (delegations) => api.get.mockImplementation((url) => (url === "/delegations"
  ? Promise.resolve({ data: { can_delegate: false, active_for_me: [], delegable_capabilities: [], delegations } })
  : Promise.resolve({ data: [] })));
// A groom gets the full card in Settings (pages/Settings.jsx), the delegations listed under the form they can't use.
const card = () => render(<MemoryRouter><DelegationCard /></MemoryRouter>);

beforeEach(() => { api.get.mockReset(); mockAuth.current = { user: delegate(), refreshMe: jest.fn().mockResolvedValue(null) }; });

test("the delegate's own live delegation naming training:write links to Training Programs", async () => {
  listing([row()]);
  card();
  const link = await screen.findByRole("link", { name: "Training Programs" });
  expect(link).toHaveAttribute("href", "/training/programs");
  expect(screen.getByTestId("delegation-d1")).toContainElement(link);
});

test.each([
  ["a lapsed delegation", row({ live: false, ends_at: "2026-12-02" }), delegate()],
  ["a revoked delegation", row({ live: false, status: "revoked", revoke_reason: "Back from the show" }), delegate()],
  // The session holds training:write from another delegation: this row still isn't the way in.
  ["a delegation without training:write", row({ capabilities: ["incident:resolve"] }), delegate()],
  ["someone else's delegation", row({ to_user_id: "groom-2", to_name: "Gia Groom" }), delegate()],
  ["a session that doesn't hold training:write yet", row(), delegate({ delegated_capabilities: [] })],
])("no Training Programs link on %s", async (_, delegation, user) => {
  mockAuth.current = { user, refreshMe: jest.fn().mockResolvedValue(null) };
  listing([delegation]);
  card();
  expect(await screen.findByTestId("delegation-d1")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Training Programs" })).not.toBeInTheDocument();
});

test("outside a router the link is a plain address, so the card still renders", async () => {
  listing([row()]);
  render(<DelegationCard />);
  expect(await screen.findByRole("link", { name: "Training Programs" })).toHaveAttribute("href", "/training/programs");
});
