const path = require("path");
const root="/private/tmp/equinesync-pr465-50ceec4/source/frontend";
const modules="/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/frontend/node_modules";
module.exports={
 rootDir:root,roots:[root,"/private/var/folders/q2/jsclmbv91tgdh8lns8pd2pdm0000gn/T/codex-security-artifacts-3b1d132a5b520f1dfbc7c57b9d4401377570053adddcb55417a418dceb5725ea/artifacts/frontend50"],
 testEnvironment:path.join(modules,"jest-environment-jsdom"),
 setupFilesAfterEnv:[path.join(root,"src/setupTests.js")],
 transform:{"^.+\\.[jt]sx?$":path.join(modules,"react-scripts/config/jest/babelTransform.js")},
 transformIgnorePatterns:["/node_modules/"],moduleDirectories:[modules,"node_modules"],
 moduleNameMapper:{"^SRC/(.*)$":path.join(root,"src/$1"),"\\.(png|jpg|svg)$":"/private/var/folders/q2/jsclmbv91tgdh8lns8pd2pdm0000gn/T/codex-security-artifacts-3b1d132a5b520f1dfbc7c57b9d4401377570053adddcb55417a418dceb5725ea/artifacts/frontend50/asset_stub.cjs","^react-router-dom$":path.join(modules,"react-router-dom/dist/index.js"),"^react-router$":path.join(modules,"react-router/dist/development/index.js"),"^react-router/dom$":path.join(modules,"react-router/dist/development/dom-export.js")},
 testMatch:["**/*.test.jsx"],clearMocks:true,cacheDirectory:"/private/var/folders/q2/jsclmbv91tgdh8lns8pd2pdm0000gn/T/codex-security-artifacts-3b1d132a5b520f1dfbc7c57b9d4401377570053adddcb55417a418dceb5725ea/artifacts/frontend50/jest-cache"
};