// Local JSDOM probe of the exact AdminLogin component; no HTTP/provider use.
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const { createRequire } = require('module');
const ROOT = '/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/frontend';
const req = createRequire(ROOT + '/package.json');
const { JSDOM } = req('jsdom');
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'https://local.invalid' });
global.window = dom.window; global.document = dom.window.document;
Object.defineProperty(global, 'navigator', {value: dom.window.navigator, configurable: true});
global.HTMLElement = dom.window.HTMLElement; global.MutationObserver = dom.window.MutationObserver;
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = req('react');
const { render, screen, fireEvent, waitFor, cleanup, act } = req('@testing-library/react');
const router = req('react-router-dom');
const babel = req('@babel/core');
const PLATFORM = { id: 'offline-support', role: 'horse_owner', platform_role: 'support_admin' };
let auth = null;
function compile(file, mocks = {}) {
  const source = fs.readFileSync(file, 'utf8');
  const { code } = babel.transformSync(source, { filename: file, configFile: false, babelrc: false,
    presets: [req('@babel/preset-react')], plugins: [req('@babel/plugin-transform-modules-commonjs')] });
  const m = {exports: {}};
  const localRequire = (s) => Object.hasOwn(mocks, s) ? mocks[s] : req(s);
  vm.runInThisContext('(function(require,module,exports){'+code+'\n})', {filename:file})(localRequire,m,m.exports);
  return m.exports;
}
const permissions = compile(ROOT + '/src/lib/permissions.js');
const exportsLogin = compile(ROOT + '/src/pages/admin/AdminLogin.jsx', {
  '../../context/AuthContext': {useAuth: () => auth},
  '../../lib/permissions': permissions,
  './AdminForbidden': {__esModule:true,default:() => React.createElement('div', {'data-testid':'forbidden'})},
  'lucide-react': {ShieldCheck: () => null,AlertOctagon: () => null},
});
const AdminLogin = exportsLogin.default;
const result = {source: '0fc1595df0102c971ff15c6976a4e67334fa4b80', network: 'none', cases: []};
function mount(initial, initialUser, login, verify) {
  function Provider() {
    const [user,setUser] = React.useState(initialUser);
    auth = {user,loading:false,login:async(...a) => {const r=await login(...a);if(!r?.mfa_required)setUser(r);return r;},
      verifyMfa:async(...a) => {const r=await verify(...a);setUser(r);return r;}};
    return React.createElement(router.MemoryRouter,{initialEntries:[initial]},
      React.createElement(router.Routes,null,
        React.createElement(router.Route,{path:'/admin/portal/login',element:React.createElement(AdminLogin)}),
        React.createElement(router.Route,{path:'/admin/portal/dashboard',element:React.createElement('div',{'data-testid':'dashboard'},'dashboard')})));
  }
  return render(React.createElement(Provider));
}
async function main() {
  mount('/admin/portal/login?redirect=%2Fadmin%2Fportal%2FLOGIN', PLATFORM, async()=>PLATFORM, async()=>PLATFORM);
  await screen.findByTestId('dashboard');
  result.cases.push({name:'uppercase_login_redirect',helper_target:exportsLogin.safeRedirectTarget('/admin/portal/LOGIN'),final_route:'dashboard',blocks_login:false});
  cleanup();
  let resolveVerify;
  const pending = new Promise((resolve)=>{resolveVerify=resolve;});
  mount('/admin/portal/login', null, async()=>({mfa_required:true,challenge:'offline-challenge'}), async()=>pending);
  fireEvent.change(screen.getByTestId('admin-login-email'),{target:{value:'support@fixtures.invalid'}});
  fireEvent.change(screen.getByTestId('admin-login-password'),{target:{value:'offline-password'}});
  fireEvent.click(screen.getByTestId('admin-login-submit'));
  await screen.findByTestId('admin-login-mfa');
  fireEvent.change(screen.getByTestId('admin-login-mfa-code'),{target:{value:'123456'}});
  fireEvent.click(screen.getByTestId('admin-login-submit'));
  const back = screen.getByTestId('admin-login-mfa-back');
  const backEnabledDuringPending = !back.disabled;
  fireEvent.click(back);
  const credentialsVisible = !!screen.getByTestId('admin-login-email');
  const credentialsSubmitDisabled = screen.getByTestId('admin-login-submit').disabled;
  await act(async()=>{resolveVerify(PLATFORM); await pending;});
  await screen.findByTestId('dashboard');
  result.cases.push({name:'start_over_during_pending_verification',back_enabled:backEnabledDuringPending,credentials_visible_after_back:credentialsVisible,credentials_submit_disabled:credentialsSubmitDisabled,late_result_creates_session_and_navigates:true});
  cleanup();
  fs.writeFileSync(path.join(__dirname,'auth_ui_probe.json'),JSON.stringify(result,null,2)+'\n');
  console.log(JSON.stringify(result));
}
main().catch(e=>{console.error(e);process.exitCode=1;});
