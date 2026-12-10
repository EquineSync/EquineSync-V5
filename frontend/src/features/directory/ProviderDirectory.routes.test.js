// FF-27-R004 wiring: App.js mounts the directory search at /directory inside the signed-in, payment-gated shell,
// not role-gated (GET /directory/providers takes any signed-in person; routes/provider_directory.py search()).
import { readFileSync } from "fs";
import path from "path";
import { parse } from "@babel/parser";
import traverse from "@babel/traverse";

test("/directory renders ProviderDirectory, unwrapped by permit(), inside the AppShell layout route", () => {
  const source = readFileSync(path.join(__dirname, "../../App.js"), "utf8");
  const found = [];
  traverse(parse(source, { sourceType: "module", plugins: ["jsx"] }), {
    JSXElement(nodePath) {
      const opening = nodePath.node.openingElement;
      if (opening.name.name !== "Route") return;
      const pathAttr = opening.attributes.find((attr) => attr.name?.name === "path")?.value?.value;
      if (pathAttr !== "/directory") return;
      const element = opening.attributes.find((attr) => attr.name?.name === "element").value.expression;
      const parent = nodePath.parentPath.node;
      const shell = parent.type === "JSXElement"
        ? parent.openingElement.attributes.find((attr) => attr.name?.name === "element")?.value?.expression
        : null;
      found.push({ element, shellSource: shell ? source.slice(shell.start, shell.end) : null });
    },
  });
  expect(found).toHaveLength(1);
  expect(found[0].element.type).toBe("JSXElement");
  expect(found[0].element.openingElement.name.name).toBe("ProviderDirectory");
  expect(found[0].shellSource).toBe("<Protected><PaymentGate><AppShell /></PaymentGate></Protected>");
  expect(source).toMatch(/^import ProviderDirectory from "\.\/features\/directory\/ProviderDirectory";$/m);
});
