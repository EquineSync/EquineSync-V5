import { readFileSync } from "fs";
import path from "path";
import { parse } from "@babel/parser";
import traverse from "@babel/traverse";
import { PROFILE_READERS, PROFILE_STAFF } from "../lib/riderProfiles";

const routes = new Map();
beforeAll(() => {
  const source = readFileSync(path.join(__dirname, "../App.js"), "utf8");
  traverse(parse(source, { sourceType: "module", plugins: ["jsx"] }), {
    JSXOpeningElement({ node }) {
      if (node.name.name !== "Route") return;
      const attribute = name => node.attributes.find(attr => attr.name?.name === name)?.value;
      const element = attribute("element")?.expression;
      if (element?.arguments?.[0]?.openingElement?.name.name === "RiderProfiles")
        routes.set(attribute("path")?.value, [element.callee.name, element.arguments[1]?.name]);
    },
  });
});

test("FF-16-R001 the application registers the staff directory and permitted rider detail routes", () => {
  expect(routes.get("/rider-profiles")).toEqual(["permit", "PROFILE_STAFF"]);
  expect(routes.get("/rider-profiles/:riderId")).toEqual(["permit", "PROFILE_READERS"]);
  expect(PROFILE_STAFF).toEqual(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"]);
  expect(PROFILE_READERS).toEqual([...PROFILE_STAFF, "parent", "horse_owner", "rider"]);
});
