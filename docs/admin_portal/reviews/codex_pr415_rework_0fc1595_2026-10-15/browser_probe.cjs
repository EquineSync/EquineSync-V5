const fs=require('fs');
const path=require('path');
const http=require('http');
const assert=require('assert').strict;
const {chromium}=require('/Users/rianray/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=__dirname;
const origin='http://127.0.0.1:4315';
const user={id:'synthetic-pr415-reviewer',email:'reviewer@equinesync.test',full_name:'Synthetic Reviewer',role:'horse_owner',platform_role:'support_admin'};
const session=(u=user)=>({token:'synthetic-local-access',refresh_token:'synthetic-local-refresh',user:u});
const report={head:'0fc1595df0102c971ff15c6976a4e67334fa4b80',scope:'Local production frontend build, real AuthContext/router, synthetic Playwright API responses; external requests intercepted, no live backend.',checks:[]};
const server=http.createServer((req,res)=>{
 let f=path.join(root,'build',decodeURIComponent(new URL(req.url,origin).pathname));
 if(!fs.existsSync(f)||fs.statSync(f).isDirectory())f=path.join(root,'build','index.html');
 const mime={'.js':'text/javascript','.css':'text/css','.html':'text/html','.png':'image/png','.svg':'image/svg+xml','.json':'application/json'};
 res.writeHead(200,{'content-type':mime[path.extname(f)]||'application/octet-stream'});fs.createReadStream(f).pipe(res);
});
async function main(){
 await new Promise(r=>server.listen(4315,'127.0.0.1',r));
 const browser=await chromium.launch({headless:true});
 try{
 async function setup(name,viewport={width:1365,height:900}){
   const context=await browser.newContext({viewport,serviceWorkers:'block'}); const page=await context.newPage();
   const rec={name,viewport,requests:[],console_errors:[],page_errors:[],external_requests_intercepted:[]};
   let login=()=>({mfa_required:true,challenge:'synthetic-challenge'}), verify=()=>session();
   page.on('console',m=>{if(m.type()==='error')rec.console_errors.push(m.text())});page.on('pageerror',e=>rec.page_errors.push(e.message));
   await page.route('**/*',async route=>{
     const request=route.request(),url=new URL(request.url());
     if(url.origin!==origin){rec.external_requests_intercepted.push(url.origin+url.pathname);return route.fulfill({status:204,body:''});}
     if(!url.pathname.startsWith('/api/'))return route.continue();
     const data=request.postDataJSON();rec.requests.push({path:url.pathname,method:request.method(),body:data});
     let value;
     if(url.pathname==='/api/auth/login')value=await login(data);
     else if(url.pathname==='/api/auth/mfa/verify')value=await verify(data);
     else if(url.pathname==='/api/auth/me')value=user;
     else if(url.pathname==='/api/admin/portal/support')value={items:[],total:0,next_cursor:null};
     else if(url.pathname==='/api/auth/logout')value={ok:true};
     else value={};
     return route.fulfill({status:value.__status||200,contentType:'application/json',body:JSON.stringify(value.__status?{detail:value.detail}:value)});
   });
   const open=async(url='/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fsupport')=>{
      await page.goto(origin+url); await page.getByTestId('admin-login-page').waitFor();
      rec.title=await page.title(); rec.initial_url=page.url();
      assert.equal(await page.locator('h1').innerText(),'Admin Portal');
      assert.equal(await page.locator('iframe#webpack-dev-server-client-overlay').count(),0);
   };
   const credentials=async()=>{await page.getByTestId('admin-login-email').fill(user.email);await page.getByTestId('admin-login-password').fill('synthetic-password');await page.getByTestId('admin-login-submit').click();};
   const code=async(c='123456')=>{await page.getByTestId('admin-login-mfa-code').fill(c);await page.getByTestId('admin-login-submit').click();};
   const finish=async()=>{rec.final_url=page.url();assert.deepEqual(rec.page_errors,[]);report.checks.push(rec);await context.close();};
   return {context,page,rec,open,credentials,code,finish,setLogin:f=>login=f,setVerify:f=>verify=f};
 }
 let s=await setup('desktop_wrong_code_then_success');
 await s.open();await s.credentials();await s.page.getByTestId('admin-login-mfa').waitFor();
 s.setVerify(()=>({__status:401,detail:'That code did not match'}));await s.code('000000');await s.page.getByTestId('admin-login-error').waitFor();
 assert.equal(await s.page.getByTestId('admin-login-error').innerText(),'That code did not match');
 await s.page.screenshot({path:path.join(root,'desktop_mfa_wrong_code.png'),fullPage:true});
 s.setVerify(()=>session());await s.code(' 123456 ');await s.page.getByTestId('admin-support-page').waitFor();assert.equal(new URL(s.page.url()).pathname,'/admin/portal/support');
 assert.equal(s.rec.requests.findLast(r=>r.path.endsWith('/mfa/verify')).body.remember_device,false);
 s.rec.result='PASS';await s.finish();
 s=await setup('mobile_expired_retry_start_over',{width:390,height:844});
 await s.open();await s.credentials();await s.page.getByTestId('admin-login-mfa').waitFor();
 assert.equal(await s.page.getByTestId('admin-login-submit').isDisabled(),true);
 assert.equal(await s.page.getByRole('checkbox').count(),0);
 assert.equal(await s.page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
 await s.page.screenshot({path:path.join(root,'mobile_mfa_step.png'),fullPage:true});
 s.setVerify(()=>({__status:401,detail:'Sign in again'}));await s.code();await s.page.getByTestId('admin-login-email').waitFor();
 assert.equal(await s.page.getByTestId('admin-login-submit').isDisabled(),false);
 await s.credentials();await s.page.getByTestId('admin-login-mfa-back').click();await s.page.getByTestId('admin-login-email').waitFor();
 s.rec.result='PASS';await s.finish();
 s=await setup('customer_completes_mfa_is_forbidden');s.setVerify(()=>session({...user,platform_role:undefined}));
 await s.open();await s.credentials();await s.code();await s.page.getByTestId('admin-forbidden').waitFor();
 assert.equal(await s.page.getByTestId('admin-layout-shell').count(),0);s.rec.result='PASS';await s.finish();
 s=await setup('remembered_device_is_still_used');
 await s.context.addInitScript(()=>localStorage.setItem('equine_mfa_device','synthetic-remembered-device'));
 s.setLogin(()=>session());await s.open();await s.credentials();await s.page.getByTestId('admin-support-page').waitFor();
 assert.equal(s.rec.requests.find(r=>r.path.endsWith('/login')).body.device_token,'synthetic-remembered-device');
 assert.equal(s.rec.requests.filter(r=>r.path.endsWith('/mfa/verify')).length,0);s.rec.result='EXISTING_POLICY_REPRODUCED';await s.finish();
 s=await setup('start_over_during_pending_verify');
 let release;const pending=new Promise(r=>release=r);let started;const begun=new Promise(r=>started=r);
 s.setVerify(async()=>{started();await pending;return session();});await s.open();await s.credentials();await s.code();await begun;
 s.rec.start_over_enabled_during_request=await s.page.getByTestId('admin-login-mfa-back').isEnabled();
 await s.page.getByTestId('admin-login-mfa-back').click();await s.page.getByTestId('admin-login-email').waitFor();
 s.rec.credentials_submit_disabled=await s.page.getByTestId('admin-login-submit').isDisabled();
 s.rec.credentials_submit_text=await s.page.getByTestId('admin-login-submit').innerText();
 await s.page.screenshot({path:path.join(root,'start_over_pending_defect.png'),fullPage:true});
 release();await s.page.getByTestId('admin-support-page').waitFor();
 s.rec.late_success_stored_access_token=await s.page.evaluate(()=>localStorage.getItem('equine_token')==='synthetic-local-access');
 assert.equal(s.rec.start_over_enabled_during_request,true);assert.equal(s.rec.credentials_submit_disabled,true);assert.equal(s.rec.late_success_stored_access_token,true);
 s.rec.result='R-415-01_REPRODUCED';await s.finish();
 s=await setup('uppercase_login_redirect_does_not_loop');s.setLogin(()=>session());
 await s.open('/admin/portal/login?redirect=%2Fadmin%2Fportal%2FLOGIN');await s.credentials();
 await s.page.waitForURL('**/admin/portal/dashboard');s.rec.result='NO_BLOCKER';await s.finish();
 }finally{await browser.close();server.close();fs.writeFileSync(path.join(root,'browser_probe.json'),JSON.stringify(report,null,2)+'\n');}
}
main().then(()=>console.log('Browser checks complete:',report.checks.length)).catch(e=>{console.error(e);server.close();process.exitCode=1;});
