// G-180: a horse's Owner tab names the owner, never a raw id. Only a barn lead asks for the owner list; the horse's own
// owner reads "Me"; management reads "Owner needed" on a horse with no owner; anyone else reads "Not shown here." (Q66).
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

let mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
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
jest.mock("../components/IdentityCapabilitiesCard", () => stub("capabilities"));

const BASE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
// The owner list as horse_owner_options gives it: the caller as "Me", members by name, unlinked owner records marked.
const OPTIONS = [
  { id: "mgr-1", label: "Me" },
  { id: "u-owner", label: "Olivia Owner" },
  { id: "rec-9", label: "Pat Doe (owner record)" },
];
const LIST = "/horses/owner-options";

const open = (horse, { list = () => Promise.resolve({ data: OPTIONS }) } = {}) => {
  api.get.mockImplementation((url) => {
    if (url === "/horses/h-1") return Promise.resolve({ data: { ...BASE, ...horse } });
    if (url === LIST) return list();
    if (url.endsWith("/identity/authority")) return Promise.reject({ response: { status: 404 } });
    return Promise.resolve({ data: [] });
  });
  render(<MemoryRouter initialEntries={["/horses/h-1?tab=owner"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes>
  </MemoryRouter>);
};
const ownerLine = async (words) => {
  const line = await screen.findByTestId("horse-owner-name");
  await waitFor(() => expect(line.textContent).toBe(words));
  return line;
};
const askedForTheList = () => api.get.mock.calls.some(([url]) => url === LIST);

beforeEach(() => { api.get.mockReset(); });

test.each(["horse_owner", "rider", "parent", "groom"])(
  "a %s, who isn't a barn lead, never asks for the owner list and reads Not shown here.", async (role) => {
    mockUser = { id: "u-reader", role, barn_id: "barn-a" };
    open({ owner_id: "u-owner" });
    await ownerLine("Not shown here.");
    expect(askedForTheList()).toBe(false);
    expect(screen.queryByText("u-owner")).toBeNull();
  });

test.each(["owner_id", "primary_owner_id", "owner_user_id"])(
  "the horse's own owner, who isn't a lead, reads Me when %s names them, without the owner list", async (field) => {
    mockUser = { id: "u-owner", role: "horse_owner", barn_id: "barn-a" };
    open({ [field]: "u-owner" });
    await ownerLine("Me");
    expect(askedForTheList()).toBe(false);
  });

test.each(["admin", "barn_owner", "barn_manager", "trainer"])(
  "%s, a barn lead, reads the owner's name from the owner list, under the heading Owner, and not the id", async (role) => {
    mockUser = { id: "mgr-1", role, barn_id: "barn-a" };
    open({ owner_id: "u-owner" });
    await ownerLine("Olivia Owner");
    expect(screen.getByText("Owner", { selector: ".label-eyebrow" })).toBeInTheDocument();
    expect(screen.queryByText("Owner ID")).toBeNull();
    expect(screen.queryByText("u-owner")).toBeNull();
    expect(api.get.mock.calls.filter(([url]) => url === LIST)).toHaveLength(1);
  });

test("a lead: an owner record linked to a member is named by the member, from owner_user_id", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  open({ owner_id: "rec-linked", owner_user_id: "u-owner" });   // the record is listed under its member, not by its own id
  await ownerLine("Olivia Owner");
});

test("a lead: the first owner field with a label in the list names the owner", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  open({ owner_id: "rec-9", owner_user_id: "u-owner" });
  await ownerLine("Pat Doe (owner record)");
});

test("a lead who owns the horse reads the list's own word for them: Me", async () => {
  mockUser = { id: "mgr-1", role: "trainer", barn_id: "barn-a" };
  open({ owner_id: "mgr-1" });
  await ownerLine("Me");
});

test.each(["admin", "barn_owner", "barn_manager"])("%s reads Owner needed on a horse with no owner set", async (role) => {
  mockUser = { id: "mgr-1", role, barn_id: "barn-a" };
  open({});
  await ownerLine("Owner needed");
});

test("a trainer on a horse with no owner set reads Not shown here.: Owner needed is management's", async () => {
  mockUser = { id: "tr-1", role: "trainer", barn_id: "barn-a" };
  open({});
  await waitFor(() => expect(askedForTheList()).toBe(true));
  await ownerLine("Not shown here.");
});

test("a lead whose owner list fails reads Not shown here., and no error", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  open({ owner_id: "u-owner" }, { list: () => Promise.reject({ response: { status: 500, data: { detail: "Owner list failed" } } }) });
  await waitFor(() => expect(askedForTheList()).toBe(true));
  await ownerLine("Not shown here.");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/Owner list failed/)).toBeNull();
});

test("a lead whose owner list doesn't name the owner reads Not shown here.", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  open({ owner_id: "u-gone" });
  await waitFor(() => expect(askedForTheList()).toBe(true));
  await ownerLine("Not shown here.");
  expect(screen.queryByText("u-gone")).toBeNull();
});
