const path = require('path');
const root = '/tmp/equinesync-pr465-bddc715/source/frontend';
const modules = '/Users/rianray/EquineSync-V5/frontend/node_modules';
module.exports = {
 rootDir: root,
 roots: [root, '/tmp/equinesync-pr465-bddc715/review_pack/evidence'],
 testEnvironment: path.join(modules, 'jest-environment-jsdom'),
 setupFilesAfterEnv: [path.join(root, 'src/setupTests.js')],
 transform: {'^.+\\.[jt]sx?$': path.join(modules, 'react-scripts/config/jest/babelTransform.js')},
 transformIgnorePatterns: ['/node_modules/'],
 moduleDirectories: [modules, 'node_modules'],
 moduleNameMapper: {
  '^SRC/(.*)$': path.join(root,'src/$1'),
  '\\.(png|jpg|svg)$': '/tmp/equinesync-pr465-bddc715/review_pack/evidence/frontend_asset_stub.cjs',
  '^react-router-dom$': path.join(modules,'react-router-dom/dist/index.js'),
  '^react-router$': path.join(modules,'react-router/dist/development/index.js'),
  '^react-router/dom$': path.join(modules,'react-router/dist/development/dom-export.js')
 },
 testMatch: ['**/frontend_integration_probe.test.jsx'],
 clearMocks: true
};
