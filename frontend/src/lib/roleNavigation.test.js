import { BARN_OWNER_NAVIGATION, getRoleNavigation, FACILITY_ADMIN_NAVIGATION, GUARDIAN_NAVIGATION, MANAGER_NAVIGATION, OWNER_NAVIGATION, RIDER_NAVIGATION } from "./roleNavigation";
import { isBillingPayer, isMinorAccount } from "./billingAccess";

// F-27-5 (Directive 27, 1 Oct 2026): the barn owner's Billing menu item used to
// point at the owner dashboard, which lists no invoices; the Pay flow is on the
// Owner Portal. The founder, paying the B4 proof invoice, could not find it.
test("the barn owner's Billing item opens the Owner Portal", () => {
  const items = OWNER_NAVIGATION.flatMap((g) => g.items);
  const billing = items.find((i) => i.label === "Billing");
  expect(billing.to).toBe("/owner-portal");
});

// FD-2026-10-02-41: a parent is a payer and reaches billing from the menu; an
// account whose holder is a minor is drawn no billing surface.
test("the guardian's Billing item opens the Owner Portal", () => {
  const billing = GUARDIAN_NAVIGATION.flatMap((g) => g.items).find((i) => i.label === "Billing");
  expect(billing.to).toBe("/owner-portal");
});

test("owners and parents are payers; a minor account never is", () => {
  expect(isBillingPayer({ role: "horse_owner" })).toBe(true);
  expect(isBillingPayer({ role: "parent" })).toBe(true);
  expect(isBillingPayer({ role: "rider" })).toBe(false);
  expect(isBillingPayer({ role: "horse_owner", minor_status: "minor_13_to_17" })).toBe(false);
  expect(isBillingPayer({ role: "horse_owner", minor_status: "adult" })).toBe(true);
  expect(isMinorAccount({ minor_status: "under_13" })).toBe(true);
  expect(isMinorAccount({})).toBe(false);
});

// F-25-6 (2 Oct 2026): everyone who may buy a lesson package reaches the shop
// from the menu; a rider's menu, which may be a minor's, has no buying entry.
test("buyers reach Lesson Packages from the menu, and managers reach Billing", () => {
  const has = (nav, to) => nav.flatMap((g) => g.items).some((i) => i.to === to);
  for (const nav of [OWNER_NAVIGATION, GUARDIAN_NAVIGATION, FACILITY_ADMIN_NAVIGATION, MANAGER_NAVIGATION, BARN_OWNER_NAVIGATION]) {
    expect(has(nav, "/lesson-packages")).toBe(true);
  }
  expect(has(MANAGER_NAVIGATION, "/billing")).toBe(true);
  expect(has(RIDER_NAVIGATION, "/lesson-packages")).toBe(false);
  expect(has(RIDER_NAVIGATION, "/owner-portal")).toBe(false);
});


// 13 Oct 2026: a platform admin working in a chosen barn gets that barn role's
// menu (so Settings is the owner's Settings), with the Admin Portal one item away.
test("a platform admin sees the platform menu until a barn is chosen, then the barn role's menu plus Admin Portal", () => {
  const { getRoleNavigation, PLATFORM_NAVIGATION } = require("./roleNavigation");
  const { activeBarn } = require("./api");
  const founder = { id: "u", role: "horse_owner", platform_role: "super_admin", barn_id: "acct_owner_x" };
  activeBarn.clear();
  expect(getRoleNavigation(founder)).toBe(PLATFORM_NAVIGATION);
  activeBarn.set("acct_owner_x");
  const nav = getRoleNavigation(founder);
  const items = nav.flatMap((g) => g.items);
  expect(items.some((i) => i.to === "/settings")).toBe(true);
  expect(items.some((i) => i.to === "/admin/portal/settings")).toBe(false);
  expect(items.find((i) => i.label === "Admin Portal")?.to).toBe("/admin/portal/dashboard");
  expect(nav).not.toBe(PLATFORM_NAVIGATION);
  activeBarn.clear();
});

// Discovery follows existing server draft roles. Entry does not grant an
// official save, assignment, financial or cross-context permission.
test.each(["admin", "barn_owner", "barn_manager", "trainer", "horse_owner", "groom", "working_student"])("%s can discover AI Assistant through normal navigation and page search", (role) => {
  const { getRoleNavigation } = require("./roleNavigation");
  const nav = getRoleNavigation({ id: "actor", role, barn_id: "barn-a" });
  const matches = nav.flatMap((section) => section.items).filter((entry) => entry.to === "/ai-automation");
  expect(matches).toHaveLength(1);
  expect(matches[0].label).toBe("AI Assistant");
  // AppShell's page search uses these exact eligible labels: "ai" and "assistant" find the page.
  expect(matches[0].label.toLowerCase()).toContain("ai");
  expect(matches[0].label.toLowerCase()).toContain("assistant");
});

test("an individual horse owner also has the same bounded draft entry", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  expect(getRoleNavigation({ role: "horse_owner", customer_type: "individual_owner" })
    .flatMap((section) => section.items).some((entry) => entry.to === "/ai-automation")).toBe(true);
});

test.each(["parent", "rider", "veterinarian", "farrier", "service_provider", "unknown"])("%s receives no new AI route access or discovery", (role) => {
  const { getRoleNavigation } = require("./roleNavigation");
  expect(getRoleNavigation({ role, barn_id: "barn-a" }).flatMap((section) => section.items)
    .some((entry) => entry.to === "/ai-automation")).toBe(false);
});


test("accepted adult payer and mixed staff have separate personal and management paths", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  const rider = getRoleNavigation({ id: "r", barn_id: "barn", role: "rider", minor_status: "adult", billing_capabilities: { my_bills: true } }).flatMap((s) => s.items);
  expect(rider.find((entry) => entry.label === "My bills")?.to).toBe("/my-bills");
  expect(rider.some((entry) => entry.to === "/billing")).toBe(false);
  const staff = getRoleNavigation({ id: "s", barn_id: "barn", role: "barn_manager", minor_status: "adult", billing_capabilities: { my_bills: true, manage_invoices: true } }).flatMap((s) => s.items);
  expect(staff.find((entry) => entry.label === "Manage invoices")?.to).toBe("/billing");
  expect(staff.find((entry) => entry.label === "My bills")?.to).toBe("/my-bills");
});

test("Barn Owner discovers invoice creation only with current context capability", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  const actor = { role: "barn_owner", minor_status: "adult", barn_id: "barn-a" };
  const items = caps => getRoleNavigation({ ...actor, billing_capabilities: caps }).flatMap(section => section.items);
  expect(items({ manage_invoices: true }).filter(entry => entry.to === "/billing"))
    .toEqual([expect.objectContaining({ label: "Billing" })]);
  expect(items({ manage_invoices: false }).some(entry => entry.to === "/billing")).toBe(false);
  expect(items(undefined).some(entry => entry.to === "/billing")).toBe(false);
  const mixed = items({ manage_invoices: true, my_bills: true });
  expect(mixed.find(entry => entry.to === "/billing")?.label).toBe("Manage invoices");
  expect(mixed.filter(entry => entry.to === "/my-bills")).toHaveLength(1);
});

test.each(["barn_manager", "barn_owner", "admin", "horse_owner", "parent"])("minor %s loses inherited financial menu entries despite stale adult capabilities", role => {
  const { getRoleNavigation } = require("./roleNavigation");
  const entries = getRoleNavigation({ role, barn_id: "barn-a", minor_status: "minor_13_to_17",
    billing_capabilities: { manage_invoices: true, manage_responsibilities: true, my_bills: true, trainer_agreements: true }
  }).flatMap(section => section.items);
  expect(entries.some(entry => entry.icon === "billing" || entry.to === "/lesson-packages" || entry.to.startsWith("/billing"))).toBe(false);
  expect(entries.some(entry => entry.to === "/settings")).toBe(true);
});

test("a stale platform-admin label does not give a minor financial navigation", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  const { activeBarn } = require("./api");
  activeBarn.clear();
  const entries = getRoleNavigation({ role: "barn_manager", platform_role: "super_admin", minor_status: "minor_13_to_17" })
    .flatMap(section => section.items);
  expect(entries.some(entry => entry.to === "/admin/portal/billing")).toBe(false);
});

test("trainer agreement discovery is separate from facility invoice and payment access", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  const navFor = (role, caps = {}, minor_status = "adult") => getRoleNavigation({ id: "actor", role, barn_id: "barn", minor_status, billing_capabilities: caps });
  const trainer = navFor("trainer", { trainer_agreements: true });
  expect(trainer.find((section) => section.label === "Program").items.find((entry) => entry.label === "Trainer agreements")?.to).toBe("/billing/trainer-agreements");
  expect(trainer.flatMap((section) => section.items).some((entry) => entry.to === "/billing")).toBe(false);
  const pendingPayer = navFor("rider", { trainer_agreements: true });
  expect(pendingPayer.flatMap((section) => section.items).map((entry) => entry.to)).toContain("/billing/trainer-agreements");
  expect(pendingPayer.flatMap((section) => section.items).some((entry) => ["/billing", "/my-bills"].includes(entry.to))).toBe(false);
  for (const nav of [navFor("rider"), navFor("rider", { trainer_agreements: true }, "minor_13_to_17"), navFor("trainer", { trainer_agreements: true }, "unknown")]) {
    expect(nav.flatMap((section) => section.items).some((entry) => entry.to === "/billing/trainer-agreements")).toBe(false);
  }
  expect(navFor("rider", { trainer_agreements: true, my_bills: true }).filter((section) => section.label === "Personal")).toHaveLength(1);
});

test("draft-only delegation adds its own workspace without full billing authority", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  const nav = getRoleNavigation({ role: "groom", minor_status: "adult", billing_capabilities: { draft_invoices: true, manage_invoices: false } }).flatMap((group) => group.items);
  expect(nav.find((item) => item.to === "/billing/drafts")).toEqual(expect.objectContaining({ label: "Invoice drafts" }));
  expect(nav.some((item) => item.to === "/billing")).toBe(false);
  expect(getRoleNavigation({ role: "groom", minor_status: "adult" }).flatMap((group) => group.items).some((item) => item.to === "/billing/drafts")).toBe(false);
  expect(getRoleNavigation({ role: "groom", minor_status: "minor_13_to_17", billing_capabilities: { draft_invoices: true } }).flatMap((group) => group.items).some((item) => item.to === "/billing/drafts")).toBe(false);
});

// Screen audit, 4 Nov 2026: pages the route admits but no menu reached. A page in a role's menu must be one its route lets in.
describe("pages that had no way in", () => {
  const { getRoleNavigation } = require("./roleNavigation");
  const { ROLE_GROUPS } = require("./permissions");
  const paths = (user) => getRoleNavigation({ id: "actor", barn_id: "barn-a", ...user }).flatMap((section) => section.items).map((entry) => entry.to);
  const once = (user, to) => expect(paths(user).filter((path) => path === to)).toHaveLength(1);

  test.each(["admin", "barn_owner", "barn_manager"])("%s reaches stalls, the time clock and shift handoffs", (role) => {
    for (const to of ["/stall-map", "/time-clock", "/handoff-reports"]) once({ role }, to);
    expect(ROLE_GROUPS.admin).toContain(role);
    expect(ROLE_GROUPS.stallMap).toContain(role);
  });

  test.each(["trainer", "groom", "working_student"])("%s keeps the management pages out of the menu", (role) => {
    for (const to of ["/stall-map", "/time-clock", "/handoff-reports"]) expect(paths({ role })).not.toContain(to);
  });

  test.each(["admin", "barn_manager", "trainer", "groom", "working_student"])("%s can clock in from My Tasks", (role) => {
    once({ role }, "/my-work");
    expect(ROLE_GROUPS.staff).toContain(role);
  });

  test.each(["horse_owner", "parent"])("%s reaches the facility board", (role) => {
    once({ role }, "/barn-locations");
    expect(ROLE_GROUPS.locationBoard).toContain(role);
  });

  test("an adult owner keeps the Owner Portal, and its arena request, when Billing moves to My Bills", () => {
    const owner = { role: "horse_owner", billing_capabilities: { my_bills: true } };
    const items = getRoleNavigation({ id: "actor", barn_id: "barn-a", ...owner }).flatMap((section) => section.items);
    expect(items.find((entry) => entry.label === "Billing").to).toBe("/my-bills");
    expect(items.find((entry) => entry.label === "Owner Portal").to).toBe("/owner-portal");
    expect(items.filter((entry) => entry.to === "/owner-portal")).toHaveLength(1);
  });

  test("a minor owner gets no Owner Portal entry, and a guardian's stays on My horses", () => {
    expect(paths({ role: "horse_owner", minor_status: "minor_13_to_17" })).not.toContain("/owner-portal");
    const guardian = getRoleNavigation({ id: "actor", barn_id: "barn-a", role: "parent", billing_capabilities: { my_bills: true } }).flatMap((section) => section.items);
    expect(guardian.filter((entry) => entry.to === "/owner-portal").map((entry) => entry.label)).toEqual(["My horses"]);
  });
});

// Screen audit, 4 Nov 2026: a transfer waits on a manager's approval or a new owner's acceptance, and neither had a way in.
test("everyone who acts on a transfer has a way to reach it", () => {
  const menus = require("./roleNavigation");
  for (const menu of ["FACILITY_ADMIN_NAVIGATION", "MANAGER_NAVIGATION", "OWNER_NAVIGATION", "INDIVIDUAL_OWNER_NAVIGATION", "GUARDIAN_NAVIGATION"]) {
    expect(menus[menu].flatMap((group) => group.items).map((entry) => entry.to)).toContain("/horse-transfers");
  }
});

// FF-24-R003: only someone the server says holds it gets the entry.
test.each([["trainer", true], ["groom", true], ["trainer", false], ["groom", undefined]])("%s with purchase_orders %s", (role, held) => {
  const routes = getRoleNavigation({ role, barn_id: "b1", purchase_orders: held }).flatMap((section) => section.items.map((entry) => entry.to));
  expect(routes.includes("/purchase-orders")).toBe(held === true);
});


// 13 Nov 2026: whoever can hold a plan of their own reaches it from the menu (My Membership). A minor never does, and a
// rider whose age is not on record is not read as an adult for it (lib/billingAccess.riderAgeUnknown).
const membership = (user) => getRoleNavigation(user).flatMap((g) => g.items).filter((i) => i.to === "/billing/subscription");

test.each(["trainer", "service_provider", "veterinarian", "farrier"])("an adult %s reaches My Membership from the menu", (role) => {
  expect(membership({ role, minor_status: "adult" })).toEqual([expect.objectContaining({ label: "My Membership" })]);
  expect(membership({ role })).toHaveLength(1);   // no age fields on these roles reads as adult, as before
});

test("an adult rider reaches My Membership; a minor rider or one with no age on record does not", () => {
  expect(membership({ role: "rider", minor_status: "adult" })).toHaveLength(1);
  expect(membership({ role: "rider", birthdate: "1990-05-01" })).toHaveLength(1);
  expect(membership({ role: "rider" })).toHaveLength(0);
  expect(membership({ role: "rider", minor_status: "minor_13_to_17" })).toHaveLength(0);
  expect(membership({ role: "rider", minor_status: "unknown" })).toHaveLength(0);
});

test.each(["trainer", "service_provider", "horse_owner"])("a minor %s has no My Membership link", (role) => {
  expect(membership({ role, minor_status: "under_13" })).toHaveLength(0);
});

test.each(["groom", "working_student", "parent"])("%s, who cannot hold a plan of their own, has no My Membership link", (role) => {
  expect(membership({ role, minor_status: "adult" })).toHaveLength(0);
});

test("a rider with no age on record loses only the My Membership link, not the menu entries added for them", () => {
  const purchaser = { role: "rider", purchase_orders: true };            // named as a purchaser at this barn
  const paths = (user) => getRoleNavigation(user).flatMap((g) => g.items).map((i) => i.to);
  expect(paths(purchaser)).toContain("/purchase-orders");
  expect(paths(purchaser)).not.toContain("/billing/subscription");
  const withAge = paths({ ...purchaser, minor_status: "adult" });
  expect(withAge.filter((to) => to !== "/billing/subscription")).toEqual(paths(purchaser));
});
