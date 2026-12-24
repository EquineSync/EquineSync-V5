// FF-06-R010 (a): the horse page offers Edit Details to whoever the server lets save the profile, and the link opens
// the editor's own page. The server's own answer (the photo block's can_edit) wins over the role where the horse carries
// it; a merged profile offers nothing.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

let mockUser = { id: "tr-1", role: "trainer", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
  activeBarn: { get: () => null },
  fmtDate: (v) => String(v),
  money: (v) => String(v),
}));
const stub = (name) => () => <div data-testid={`stub-${name}`} />;
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: stub("tack") }));
jest.mock("../components/EquipmentComparisonCard", () => stub("equipment"));
jest.mock("../components/TackRecommendationsCard", () => ({ TrainerTackCard: stub("trainer-tack") }));
jest.mock("../components/RecurringSuppliesCard", () => ({ StaffSuppliesCard: stub("supplies") }));
jest.mock("./HorseStays", () => ({ ArrivalEntryLink: stub("arrival") }));
jest.mock("../components/BackLink", () => stub("back"));
jest.mock("../components/HorsePhotoControl", () => stub("photo"));
jest.mock("../components/CuratedTimeline", () => stub("timeline"));
jest.mock("../components/HorseOwnerUpdates", () => stub("updates"));
jest.mock("../components/LeaseeGrantsPanel", () => stub("leasee"));
jest.mock("../components/HorseLedgerAccessPanel", () => stub("ledger"));
jest.mock("../components/HorseRelationshipsPanel", () => stub("relationships"));
jest.mock("../components/StallRestPanel", () => stub("stall-rest"));
jest.mock("../components/HorseFeedPanel", () => stub("feed"));
jest.mock("../components/HorseIdentityPanel", () => stub("identity-panel"));
jest.mock("../components/HorseIdentityEdit", () => stub("identity-edit"));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
const mount = (horse = HORSE) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? horse : url.endsWith("/identity/authority") ? {} : [] }));
  return render(
    <MemoryRouter initialEntries={["/horses/h-1"]}>
      <Routes>
        <Route path="/horses/:id" element={<HorseProfile />} />
        <Route path="/horses/:id/details" element={<div data-testid="editor-page" />} />
      </Routes>
    </MemoryRouter>,
  );
};

beforeEach(() => { api.get.mockReset(); });

test.each(["trainer", "barn_manager", "barn_owner", "admin"])("%s is offered Edit Details, and it opens the editor's page", async (role) => {
  mockUser = { id: "u-1", role, barn_id: "barn-a" };
  mount();
  await screen.findByText("Bella");
  const link = screen.getByTestId("horse-profile-edit-link");
  expect(link).toHaveTextContent(/^Edit Details$/);
  expect(link).toHaveAttribute("href", "/horses/h-1/details");
  fireEvent.click(link);
  expect(await screen.findByTestId("editor-page")).toBeInTheDocument();
});

test.each(["groom", "working_student"])("%s, who reads the horse but doesn't edit it, is not offered it", async (role) => {
  mockUser = { id: "u-1", role, barn_id: "barn-a" };
  mount();
  await screen.findByText("Bella");
  expect(screen.queryByTestId("horse-profile-edit-link")).not.toBeInTheDocument();
});

test("the server's own answer wins over the role", async () => {
  mockUser = { id: "u-1", role: "barn_manager", barn_id: "barn-a" };
  const { unmount } = mount({ ...HORSE, photo: { can_edit: false } });
  await screen.findByText("Bella");
  expect(screen.queryByTestId("horse-profile-edit-link")).not.toBeInTheDocument();
  unmount();
  mockUser = { id: "u-2", role: "groom", barn_id: "barn-a" };
  mount({ ...HORSE, photo: { can_edit: true } });
  await screen.findByText("Bella");
  expect(screen.getByTestId("horse-profile-edit-link")).toBeInTheDocument();
});

test("a merged profile offers nothing, even to management", async () => {
  mockUser = { id: "u-1", role: "barn_manager", barn_id: "barn-a" };
  mount({ ...HORSE, lifecycle_state: "merged", photo: { can_edit: true } });
  await screen.findByText("Bella");
  expect(screen.queryByTestId("horse-profile-edit-link")).not.toBeInTheDocument();
});
