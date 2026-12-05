import fs from "fs";
import path from "path";
import { parse } from "@babel/parser";
import traverse from "@babel/traverse";
import { parse as parseHtml } from "parse5";
import { parse as parseCss } from "postcss";

const accent = "text-equine-" + "lavenderDeep";
const foregroundUtility = new RegExp(`(?:^|:)!?${accent}(?:/[^\\s]+)?$`);
const decorativeIcons = {
  "components/OfficialRecordsSection.jsx": ["Icon"],
  "pages/DocusignCallback.jsx": ["CheckCircle2", "FileSignature"],
  "pages/SubscriptionBilling.jsx": ["CheckCircle2", "Sparkles"],
};

function accentTokens(value) {
  return value.split(/\s+/).filter(token => foregroundUtility.test(token));
}

function* sourceFiles(directory) {
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      yield* sourceFiles(file);
    } else if (/\.(?:[jt]sx?|css|html)$/.test(file) && !/\.(test|spec)\.[jt]sx?$/.test(file)) {
      yield file;
    }
  }
}

function checkJs(source, relative, report) {
  const allowed = decorativeIcons[relative] || [];
  const tree = parse(source, {
    sourceType: "module",
    plugins: ["jsx", ...(/\.tsx?$/.test(relative) ? ["typescript"] : [])],
  });
  traverse(tree, {
    enter(nodePath) {
      const node = nodePath.node;
      const value = node.type === "StringLiteral" ? node.value : node.type === "TemplateElement" ? node.value.raw : "";
      const tokens = accentTokens(value);
      if (tokens.length === 0) return;

      const attribute = nodePath.findParent(parent => parent.isJSXAttribute());
      const element = attribute?.parentPath.node;
      const isDecorativeIcon = attribute?.node.name.name === "className" && element?.selfClosing && allowed.includes(element.name?.name);
      // An arbitrary variant on the icon can style a different element.
      if (tokens.some(token => token !== accent || !isDecorativeIcon)) report(node.loc.start.line);
    },
  });
}

function checkCss(source, report) {
  parseCss(source).walkAtRules("apply", rule => {
    const utilities = rule.params.replace(/\/\*[\s\S]*?\*\//g, " ");
    if (accentTokens(utilities).length > 0) report(rule.source.start.line);
  });
}

function checkHtml(source, report) {
  function visit(node) {
    const classes = node.attrs?.find(attribute => attribute.name === "class");
    if (classes && accentTokens(classes.value).length > 0) {
      report(node.sourceCodeLocation.attrs.class.startLine);
    }
    node.childNodes?.forEach(visit);
    if (node.content) visit(node.content);
  }
  visit(parseHtml(source, { sourceCodeLocationInfo: true }));
}

test("lavenderDeep foreground is reserved for the reviewed decorative icons", () => {
  const violations = [];
  const publicRoot = path.join(__dirname, "..", "public");
  for (const root of [__dirname, publicRoot]) {
    for (const file of sourceFiles(root)) {
      const source = fs.readFileSync(file, "utf8");
      if (!source.includes(accent)) continue;

      const relative = path.relative(__dirname, file).replace(/\\/g, "/");
      const report = line => violations.push(`${relative}:${line}`);
      if (file.endsWith(".css")) checkCss(source, report);
      else if (file.endsWith(".html")) checkHtml(source, report);
      else checkJs(source, relative, report);
    }
  }
  expect(violations).toEqual([]);
});
