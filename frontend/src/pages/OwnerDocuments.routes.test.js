// FF-30-R009 PR C2b, the owner's answer to Q2 on #1701 (7804555541): "Guardians and parents should be one in the same
// and refer to the same type of account". A verified guardian decides a change to their child's agreement whatever
// else their role in the barn, so My Documents is open to every signed-in role (the account settings' list): the
// notice's link has to open for a guardian who is, say, the barn's manager. The server lists a staff account only the
// changes waiting for them as a guardian (routes/document_signatures.owner_portal_documents).
import { readFileSync } from "fs";
import path from "path";
import { parse } from "@babel/parser";
import traverse from "@babel/traverse";

test("/owner-documents admits every signed-in role, as account settings do", () => {
  const source = readFileSync(path.join(__dirname, "../App.js"), "utf8");
  const found = [];
  traverse(parse(source, { sourceType: "module", plugins: ["jsx"] }), {
    JSXElement(nodePath) {
      const opening = nodePath.node.openingElement;
      if (opening.name.name !== "Route") return;
      const pathAttr = opening.attributes.find((attr) => attr.name?.name === "path")?.value?.value;
      if (pathAttr !== "/owner-documents") return;
      const element = opening.attributes.find((attr) => attr.name?.name === "element").value.expression;
      found.push(source.slice(element.start, element.end));
    },
  });
  expect(found).toEqual(["permit(<OwnerDocuments />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)"]);
});
