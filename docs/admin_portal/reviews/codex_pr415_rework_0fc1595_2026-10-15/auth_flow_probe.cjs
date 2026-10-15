const fs = require('fs');
const path = require('path');
const { createRequire } = require('module');
const assert = require('assert');
const repo = '/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00';
const req = createRequire(path.join(repo, 'frontend/package.json'));
const { JSDOM } = req('jsdom');
const dom = new JSDOM('<!doctype html><html><body></body></html>', {url:'http://localhost/admin/portal/login'});
global.window=dom.window;global.document=dom.window.document;global.navigator=dom.window.navigator;
global.HTMLElement=dom.window.HTMLElement;global.localStorage=dom.window.localStorage;
global.IS_REACT_ACT_ENVIRONMENT=true;
const React=req('react');
const {render,fireEvent,screen,act,cleanup}=req('@testing-library/react');
const babel=req('@babel/core');
const results={head:'0fc1595df0102c971ff15c6976a4e67334fa4b80',scope:'Offline exact AdminLogin + AuthContext + permissions; synthetic API, side-effect and routing adapters; no network, no repository edits',cases:[]};
let requests=[],nav=[],stored=null,mode='challenge',resolveVerify;
const user={id:'synthetic-platform',role:'horse_owner',platform_role:'support_admin'};
const session={token:'synthetic-access',refresh_token:'synthetic-refresh',user};
const api={get:()=>{throw new Error('unexpected get');},post:(url,body)=>{
 requests.push({url,body});
 if(url==='/auth/login')return Promise.resolve({data:mode==='remembered'?session:{mfa_required:true,challenge:'synthetic-challenge'}});
 if(url==='/auth/mfa/verify')return new Promise(resolve=>{resolveVerify=resolve;});
 throw new Error('unexpected post '+url);
}};
const tokenApi={getAccess:()=>null,set:(value)=>{stored=value;},clear:()=>{stored=null;}};
function load(file,overrides={}){
 const source=fs.readFileSync(path.join(repo,file),'utf8');
 const code=babel.transformSync(source,{filename:file,babelrc:false,configFile:false,presets:[[req.resolve('@babel/preset-react'),{runtime:'classic'}]],plugins:[req.resolve('@babel/plugin-transform-modules-commonjs')]}).code;
 const module={exports:{}};
 new Function('require','module','exports',code)(name=>Object.hasOwn(overrides,name)?overrides[name]:req(name),module,module.exports);
 return module.exports;
}
const auth=load('frontend/src/context/AuthContext.jsx',{
 '../lib/api':{api,tokens:tokenApi,activeBarn:{clear(){}}},'../lib/writeQueue':{clearAll(){}},
 '../native/pushRegistration':{disableNativePush(){},registerNativePush(){}},
 '../native/storeBilling':{configureStoreBilling(){},logOutStoreBilling(){}},
 '../lib/analytics':{EVENTS:{},resetAnalytics(){},setRoleContext(){},track(){}}
});
const permissions=load('frontend/src/lib/permissions.js');
const Admin=load('frontend/src/pages/admin/AdminLogin.jsx',{
 '../../context/AuthContext':auth,'../../lib/permissions':permissions,
 'react-router-dom':{useNavigate:()=>navigate,useLocation:()=>({search:'?redirect=%2Fadmin%2Fportal%2Fsupport'})},
 'lucide-react':{ShieldCheck:()=>null,AlertOctagon:()=>null},
 './AdminForbidden':{default:()=>React.createElement('div',{'data-testid':'admin-forbidden'},'Forbidden'),__esModule:true}
}).default;
function navigate(...args){nav.push(args);}
function credentials(){
 fireEvent.change(screen.getByTestId('admin-login-email'),{target:{value:'synthetic@example.test'}});
 fireEvent.change(screen.getByTestId('admin-login-password'),{target:{value:'synthetic-password'}});
 fireEvent.click(screen.getByTestId('admin-login-submit'));
}
(async()=>{
 render(React.createElement(auth.AuthProvider,null,React.createElement(Admin)));
 await act(async()=>credentials());
 assert(screen.getByTestId('admin-login-mfa'));
 fireEvent.change(screen.getByTestId('admin-login-mfa-code'),{target:{value:'123456'}});
 await act(async()=>fireEvent.click(screen.getByTestId('admin-login-submit')));
 const before={start_over_disabled:screen.getByTestId('admin-login-mfa-back').disabled,submit_disabled:screen.getByTestId('admin-login-submit').disabled,verify_requests:requests.filter(x=>x.url==='/auth/mfa/verify').length};
 fireEvent.click(screen.getByTestId('admin-login-mfa-back'));
 const afterStart={credentials_visible:!!screen.queryByTestId('admin-login-email'),mfa_visible:!!screen.queryByTestId('admin-login-mfa'),submit_disabled:screen.getByTestId('admin-login-submit').disabled,submit_text:screen.getByTestId('admin-login-submit').textContent};
 await act(async()=>resolveVerify({data:session}));
 const afterResponse={session_committed:!!stored,navigation:nav};
 assert.strictEqual(before.start_over_disabled,false);assert.strictEqual(afterStart.credentials_visible,true);assert.strictEqual(afterResponse.session_committed,true);assert(afterResponse.navigation.length>0);
 results.cases.push({name:'Start over while verify pending',before,after_start_over:afterStart,after_delayed_success:afterResponse,confirmed:'Start over renders credentials but does not abandon pending verification or prevent session/navigation'});
 cleanup();stored=null;requests=[];nav=[];mode='remembered';localStorage.setItem('equine_mfa_device','synthetic-remembered-device');
 render(React.createElement(auth.AuthProvider,null,React.createElement(Admin)));
 await act(async()=>credentials());
 assert.strictEqual(requests[0].body.device_token,'synthetic-remembered-device');assert(!screen.queryByTestId('admin-login-mfa'));assert(stored);
 results.cases.push({name:'Existing remembered device is submitted by real AuthContext',requests,session_committed:!!stored,mfa_visible:!!screen.queryByTestId('admin-login-mfa'),navigation:nav,scope:'Synthetic server follows current trusted-device source branch; this demonstrates client behavior, not a live backend run'});
 cleanup();fs.writeFileSync(path.join(__dirname,'auth_flow_probe.json'),JSON.stringify(results,null,2)+'\n');console.log(JSON.stringify(results,null,2));
})().catch(e=>{console.error(e);process.exitCode=1;});
