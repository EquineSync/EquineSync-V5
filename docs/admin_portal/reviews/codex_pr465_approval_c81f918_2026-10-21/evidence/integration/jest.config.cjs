const path = require("path");
const root="/private/tmp/equinesync-pr465-c81f918/integration_preview/frontend";
const modules="/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/frontend/node_modules";
module.exports={
 rootDir:root,roots:[root,"/private/tmp/equinesync-pr465-c81f918/evidence/integration"],
 testEnvironment:path.join(modules,"jest-environment-jsdom"),
 setupFilesAfterEnv:[path.join(root,"src/setupTests.js")],
 transform:{"^.+\\.[jt]sx?$":path.join(modules,"react-scripts/config/jest/babelTransform.js")},
 transformIgnorePatterns:["/node_modules/"],moduleDirectories:[modules,"node_modules"],
 moduleNameMapper:{"^@/(.*)$":path.join(root,"src/$1"),"^SRC/(.*)$":path.join(root,"src/$1"),"\\.(png|jpg|svg|css)$":"/private/tmp/equinesync-pr465-c81f918/evidence/integration/asset_stub.cjs","^react-router-dom$":path.join(modules,"react-router-dom/dist/index.js"),"^react-router$":path.join(modules,"react-router/dist/development/index.js"),"^react-router/dom$":path.join(modules,"react-router/dist/development/dom-export.js")},
 testMatch:["**/*.test.jsx"],clearMocks:true,cacheDirectory:"/private/tmp/equinesync-pr465-c81f918/evidence/integration/jest-cache"
};