// FF-05-R005 (R005-B): the guide's link to Bulk Import is shown under that route's own role rule. The route's rule
// lives in App.js (permit(<BulkImport />, BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow)); the link's list is
// BULK_IMPORT_ROLES. This holds the two together, so a change to the route's rule fails here and names the link.
// Configuration proof only: no App, server or sign-in runs.
import fs from "fs";
import path from "path";
import { parse } from "@babel/parser";
import { BULK_IMPORT_PATH, BULK_IMPORT_ROLES } from "./MigrationManualImport";

const tree = parse(fs.readFileSync(path.join(__dirname, "../../App.js"), "utf8"), { sourceType: "module", plugins: ["jsx"] });
const found = [];
(function visit(node) {
  if (!node || typeof node !== "object") return;
  found.push(node);
  Object.values(node).forEach((value) => (Array.isArray(value) ? value.forEach(visit) : visit(value)));
})(tree);

test("the guide links to the path App.js routes to Bulk Import", () => {
  expect(BULK_IMPORT_PATH).toBe("/settings/import");
  const routes = found.filter((n) => n.type === "JSXElement" && n.openingElement.name.name === "Route"
    && n.openingElement.attributes.find((a) => a.name?.name === "path")?.value?.value === BULK_IMPORT_PATH);
  expect(routes).toHaveLength(1);
  const element = routes[0].openingElement.attributes.find((a) => a.name?.name === "element").value.expression;
  expect(element.callee.name).toBe("permit");
  expect(element.arguments[0].openingElement.name.name).toBe("BulkImport");
  expect(element.arguments[1]).toMatchObject({ type: "MemberExpression", object: { name: "BN17D_DIRECT_ROUTE_ROLES" }, property: { name: "inventoryWorkflow" } });
});

test("the link is shown to exactly the roles that route admits", () => {
  const table = found.find((n) => n.type === "VariableDeclarator" && n.id?.name === "BN17D_DIRECT_ROUTE_ROLES");
  const rule = table.init.properties.find((p) => p.key?.name === "inventoryWorkflow").value;
  expect(rule.type).toBe("ArrayExpression");
  const routeRoles = rule.elements.map((e) => e.value);
  expect(routeRoles.every((value) => typeof value === "string")).toBe(true);
  expect([...BULK_IMPORT_ROLES].sort()).toEqual([...routeRoles].sort());
  expect([...BULK_IMPORT_ROLES].sort()).toEqual(["admin", "barn_manager", "barn_owner"]);
});
