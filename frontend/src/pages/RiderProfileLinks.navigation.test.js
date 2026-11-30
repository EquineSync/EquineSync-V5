import {
  FACILITY_ADMIN_NAVIGATION, BARN_OWNER_NAVIGATION, MANAGER_NAVIGATION, TRAINER_NAVIGATION,
  STAFF_NAVIGATION, GUARDIAN_NAVIGATION, RIDER_NAVIGATION, OWNER_NAVIGATION,
} from "../lib/roleNavigation";

const links = nav => nav.flatMap(section => section.items.map(item => item.to));

test.each([["admin", FACILITY_ADMIN_NAVIGATION], ["owner", BARN_OWNER_NAVIGATION],
  ["manager", MANAGER_NAVIGATION], ["trainer", TRAINER_NAVIGATION]])(
  "%s can find the rider profile links from normal navigation", (_, nav) => {
    expect(links(nav).filter(path => path === "/rider-profile-links")).toEqual(["/rider-profile-links"]);
  });
test.each([["staff", STAFF_NAVIGATION], ["guardian", GUARDIAN_NAVIGATION], ["rider", RIDER_NAVIGATION],
  ["family owner", OWNER_NAVIGATION]])("%s has no profile-link directory entry", (_, nav) => {
    expect(links(nav)).not.toContain("/rider-profile-links");
  });
test.each([["manager", MANAGER_NAVIGATION], ["trainer", TRAINER_NAVIGATION]])(
  "%s does not gain the financial rider editor", (_, nav) => {
    expect(links(nav)).not.toContain("/riders");
  });

test("the management cross-check pairs the canonical reference with the first recorded, nonblank profile name", () => {
  const { profileLabel } = require("../lib/studentProfileLabel");
  expect(profileLabel({ id: "former", display_name: "  ", full_name: "  Legacy Alex  " })).toBe("Legacy Alex · Student reference former");
});
