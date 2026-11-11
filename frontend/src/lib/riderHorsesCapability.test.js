import { RIDER_NAVIGATION, GUARDIAN_NAVIGATION } from "./roleNavigation";
import { RIDER_HORSES_ITEM, resetRiderOwnsHorse, riderOwnsHorse, withRiderHorses } from "./riderHorsesCapability";
import { api } from "./api";
import { canAccessRole, OWNER_HORSE_LIST_ROLES, OWNER_HORSE_ROLES } from "./permissions";

jest.mock("./api", () => ({ ...jest.requireActual("./api"), api: { get: jest.fn() } }));
const items = (nav) => nav.flatMap((section) => section.items);
beforeEach(() => { jest.clearAllMocks(); resetRiderOwnsHorse(); });

test("a rider's menu has My Horses only when they own a horse", () => {
  expect(items(RIDER_NAVIGATION).some((i) => i.to === "/my-horses")).toBe(false);
  expect(items(withRiderHorses(RIDER_NAVIGATION, false))).toEqual(items(RIDER_NAVIGATION));
  const shown = items(withRiderHorses(RIDER_NAVIGATION, true));
  expect(shown[1]).toBe(RIDER_HORSES_ITEM);
  expect(shown.length).toBe(items(RIDER_NAVIGATION).length + 1);
});

test.each([
  [[{ id: "a", owned: true }, { id: "b" }], true],
  [[{ id: "ridden" }, { id: "leased" }], false],
  [[], false],
])("the server's owned mark decides: %j", async (list, owns) => {
  api.get.mockResolvedValue({ data: { items: list } });
  expect(await riderOwnsHorse("r1")).toBe(owns);
  expect(api.get).toHaveBeenCalledWith("/owner/horses");
});

test("a failed read shows no entry and is asked again", async () => {
  api.get.mockRejectedValueOnce(new Error("offline"));
  expect(await riderOwnsHorse("r1")).toBe(false);
  api.get.mockResolvedValue({ data: { items: [{ id: "a", owned: true }] } });
  expect(await riderOwnsHorse("r1")).toBe(true);
});

test("a guardian's menu has My horses at the owner portal, and Billing stays", () => {
  const list = items(GUARDIAN_NAVIGATION);
  expect(list.find((i) => i.label === "My horses").to).toBe("/owner-portal");
  expect(list.find((i) => i.label === "Billing").to).toBe("/owner-portal");
});

test("a rider reaches the list and not the care pages", () => {
  const rider = { role: "rider" };
  expect(canAccessRole(rider, OWNER_HORSE_LIST_ROLES)).toBe(true);
  expect(canAccessRole(rider, OWNER_HORSE_ROLES)).toBe(false);
});

test("a rider who guards a ward's horse has My Horses too", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "w", guarded: true }] } });
  await expect(riderOwnsHorse("r1")).resolves.toBe(true);
});

test("riding or leasing a horse is not enough", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "b" }] } });
  await expect(riderOwnsHorse("r2")).resolves.toBe(false);
});
