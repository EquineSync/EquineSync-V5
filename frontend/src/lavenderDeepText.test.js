import fs from "fs";
import path from "path";
import { parse } from "@babel/parser";
import traverse from "@babel/traverse";

const accent = "text-equine-" + "lavenderDeep";
const decorativeIcons = {
  "components/OfficialRecordsSection.jsx": ["Icon"],
  "pages/DocusignCallback.jsx": ["CheckCircle2", "FileSignature"],
  "pages/SubscriptionBilling.jsx": ["CheckCircle2", "Sparkles"],
};

function* sourceFiles(directory) {
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      yield* sourceFiles(file);
    } else if (/\.[jt]sx?$/.test(file) && !/\.(test|spec)\.[jt]sx?$/.test(file)) {
      yield file;
    }
  }
}

test("lavenderDeep foreground is reserved for the reviewed decorative icons", () => {
  const violations = [];
  for (const file of sourceFiles(__dirname)) {
    const source = fs.readFileSync(file, "utf8");
    if (!source.includes(accent)) continue;

    const relative = path.relative(__dirname, file);
    const allowed = decorativeIcons[relative] || [];
    const tree = parse(source, {
      sourceType: "module",
      plugins: ["jsx", ...(/\.tsx?$/.test(file) ? ["typescript"] : [])],
    });
    traverse(tree, {
      enter(nodePath) {
        const node = nodePath.node;
        const value = node.type === "StringLiteral" ? node.value : node.type === "TemplateElement" ? node.value.raw : "";
        if (!value.includes(accent)) return;

        const attribute = nodePath.findParent(parent => parent.isJSXAttribute());
        const element = attribute?.parentPath.node;
        const icon = element?.name?.name;
        if (attribute?.node.name.name === "className" && element?.selfClosing && allowed.includes(icon)) return;

        violations.push(`${relative}:${node.loc.start.line}`);
      },
    });
  }
  expect(violations).toEqual([]);
});
