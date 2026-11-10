import { ownerNeeded, seesOwnerNeeded } from "./ownerNeeded";

test("a horse in the barn's care with no owner field set needs an owner; any owner field clears it", () => {
  expect(ownerNeeded({ id: "h", status: "active" })).toBe(true);
  expect(ownerNeeded({ id: "h", owner_id: "", owner_user_ids: [] })).toBe(true);
  for (const owned of [{ owner_id: "o" }, { primary_owner_id: "o" }, { owner_user_id: "o" },
    { secondary_owner_ids: ["o"] }, { owner_user_ids: ["o"] }]) {
    expect(ownerNeeded({ id: "h", ...owned })).toBe(false);
  }
});

test("a horse no longer in the barn's care is never an owner to-do, as on the setup list", () => {
  for (const gone of [{ archived_at: "2026-10-01" }, { lifecycle_state: "merged" }, { life_status: "deceased" },
    { status: "archived" }, { status: "inactive" }]) {
    expect(ownerNeeded({ id: "h", ...gone })).toBe(false);
  }
  expect(ownerNeeded({ id: "h", status: "retired" })).toBe(true);
});

test("only management sees the marker", () => {
  expect(seesOwnerNeeded({ role: "barn_manager" })).toBe(true);
  expect(seesOwnerNeeded({ role: "Admin" })).toBe(true);
  expect(seesOwnerNeeded({ role: "horse_owner" })).toBe(false);
  expect(seesOwnerNeeded(null)).toBe(false);
});
