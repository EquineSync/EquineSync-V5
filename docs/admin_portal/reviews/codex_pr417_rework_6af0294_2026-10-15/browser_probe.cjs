const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert').strict;
const {chromium}=require('/Users/rianray/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=__dirname,origin='http://127.0.0.1:4315';
const metrics=JSON.parse(fs.readFileSync(path.join(root,'metric_failure_probe.json'))).cases;
const integrations=JSON.parse(fs.readFileSync(path.join(root,'integration_probes.json'))).cases;
const met=(surface,failed)=>metrics.find(c=>c.surface===surface&&c.all_reads_fail===failed).body;
const integ=name=>integrations.find(c=>c.name===name).response;
const user={id:'synthetic-pr417',full_name:'Synthetic Reviewer',email:'reviewer@equinesync.test',role:'horse_owner',platform_role:'platform_admin'};
const report={head:'6af0294ba1f31c49629b1347c0404abae04a4937',scope:'Production frontend built from exact head; real router/AuthContext; synthetic API transport uses captured offline backend probe responses where available. External requests intercepted; no live backend/staging/provider calls.',cases:[]};
const server=http.createServer((req,res)=>{let f=path.join(root,'build',decodeURIComponent(new URL(req.url,origin).pathname));if(!fs.existsSync(f)||fs.statSync(f).isDirectory())f=path.join(root,'build/index.html');res.writeHead(200,{'content-type':({'.js':'text/javascript','.css':'text/css','.html':'text/html','.svg':'image/svg+xml','.png':'image/png','.json':'application/json'})[path.extname(f)]||'application/octet-stream'});fs.createReadStream(f).pipe(res)});
const blankValue=async(scope,label)=>scope.locator('dt').filter({hasText:new RegExp('^'+label+'$')}).evaluate(el=>el.nextElementSibling.textContent.trim());
async function main(){await new Promise(r=>server.listen(4315,'127.0.0.1',r));const browser=await chromium.launch({headless:true});try{
async function setup(name,url,mode,viewport={width:1440,height:1000}){
 const context=await browser.newContext({viewport,serviceWorkers:'block'});await context.addInitScript(()=>localStorage.setItem('equine_token','synthetic-local-access'));
 const page=await context.newPage(),rec={name,viewport,page_errors:[],console_errors:[],external_requests_intercepted:[],requests:[]};
 page.on('pageerror',e=>rec.page_errors.push(e.message));page.on('console',m=>{if(m.type()==='error')rec.console_errors.push(m.text())});
 let failed=true;
 await page.route('**/*',async route=>{const req=route.request(),u=new URL(req.url());if(u.origin!==origin){rec.external_requests_intercepted.push(u.origin+u.pathname);return route.fulfill({status:204,body:''})}
 if(!u.pathname.startsWith('/api/'))return route.continue();rec.requests.push(u.pathname);let value={};
 if(u.pathname==='/api/auth/me')value=user;
 else if(u.pathname==='/api/admin/portal/me')value={platform_role:'platform_admin',sections:['dashboard','integrations','reports'],section_capabilities:{}};
 else if(u.pathname==='/api/admin/portal/kpis')value=met('kpis',failed);
 else if(u.pathname==='/api/admin/portal/subscription-health')value=met('subscription-health',failed);
 else if(u.pathname==='/api/admin/portal/activity')value={items:[],total:0};
 else if(u.pathname.startsWith('/api/admin/portal/reports/'))value=met(u.pathname.split('/').at(-1),failed);
 else if(u.pathname==='/api/admin/portal/integrations')value={items:[integ(failed?'count_failure_stripe':'empty_ledger_stripe'),integ('actual_success_schema_webhooks'),{slug:'resend',label:'Resend (Transactional Email)',configured:true,status_label:failed?'unavailable':'configured_unobserved',pending_email_count:failed?null:0,observed:{status:failed?'unavailable':'ok',last_valid_observation_at:null,basis:'pending queue only',unavailable:failed?['pending_email_count']:[]}}],total:3};
 else if(u.pathname==='/api/admin/portal/integrations/stripe')value=integ(failed?'count_failure_stripe':'empty_ledger_stripe');
 else if(u.pathname==='/api/admin/portal/integrations/webhooks')value=integ('actual_success_schema_webhooks');
 else if(u.pathname==='/api/admin/portal/integrations/resend')value={slug:'resend',label:'Resend',configured:true,status_label:'unavailable',pending_email_count:null,observed:{status:'unavailable',last_valid_observation_at:null,basis:'pending queue only',unavailable:['pending_email_count']}};
 return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(value)});
 });
 await page.goto(origin+url);rec.title=await page.title();rec.url=page.url();await page.getByTestId('admin-layout-shell').waitFor();assert.equal(await page.locator('iframe#webpack-dev-server-client-overlay').count(),0);
 return {context,page,rec,setFailed:v=>failed=v,finish:async()=>{assert.deepEqual(rec.page_errors,[]);report.cases.push(rec);await context.close()}};
}
let s=await setup('integration_null_counters_and_real_success_status','/admin/portal/integrations');
await s.page.getByTestId('admin-integration-card-stripe').waitFor();
s.rec.stripe_failed_count=await blankValue(s.page.getByTestId('admin-integration-card-stripe'),'Stale / retries');
s.rec.resend_failed_count=await blankValue(s.page.getByTestId('admin-integration-card-resend'),'Pending emails');
assert.equal(s.rec.stripe_failed_count,'');assert.equal(s.rec.resend_failed_count,'');
s.rec.genuine_ok_event_label=await s.page.getByTestId('admin-integration-card-webhooks').getByTestId('integration-status-configured_unobserved').innerText();
await s.page.screenshot({path:path.join(root,'integrations_unavailable_blank_counters.png'),fullPage:true});
await s.page.getByTestId('admin-integration-card-stripe').click();await s.page.getByTestId('integration-detail-health').waitFor();
s.rec.drawer_stale_count=await blankValue(s.page.getByTestId('admin-integration-drawer'),'Stale / retries');s.rec.drawer_retry_count=await blankValue(s.page.getByTestId('admin-integration-drawer'),'Retry count');assert.equal(s.rec.drawer_stale_count,'');assert.equal(s.rec.drawer_retry_count,'');
await s.page.screenshot({path:path.join(root,'integration_drawer_blank_counts.png'),fullPage:true});await s.page.getByTestId('admin-integration-drawer-close').click();
s.setFailed(false);await s.page.getByTestId('admin-integrations-refresh').click();await s.page.waitForFunction(()=>[...document.querySelectorAll('[data-testid="admin-integration-card-stripe"] dt')].find(e=>e.textContent==='Stale / retries').nextElementSibling.textContent==='0');
s.rec.genuine_zero=await blankValue(s.page.getByTestId('admin-integration-card-stripe'),'Stale / retries');assert.equal(s.rec.genuine_zero,'0');s.rec.result='R-417-01_AND_R-417-02_REPRODUCED';await s.finish();
s=await setup('report_missing_freshness_and_complete_coverage','/admin/portal/reports');await s.page.getByTestId('admin-reports-usage-partial').waitFor();
s.rec.partial_text=await s.page.getByTestId('admin-reports-usage-card').innerText();assert(s.rec.partial_text.includes('Coverage 0/6'));assert(!/data through/i.test(s.rec.partial_text));
await s.page.screenshot({path:path.join(root,'reports_partial_missing_freshness.png'),fullPage:true});
s.setFailed(false);await s.page.getByTestId('admin-reports-refresh').click();await s.page.waitForFunction(()=>!document.querySelector('[data-testid="admin-reports-usage-partial"]'));
s.rec.complete_text=await s.page.getByTestId('admin-reports-usage-card').innerText();assert(!/coverage|data through/i.test(s.rec.complete_text));assert.equal(await s.page.getByTestId('report-new-users').innerText(),'0');s.rec.result='R-417-04_REPRODUCED';await s.finish();
s=await setup('kpi_all_failed_then_genuine_zero','/admin/portal/dashboard');await s.page.getByTestId('admin-kpi-partial').waitFor();s.rec.partial_text=await s.page.getByTestId('admin-kpi-partial').innerText();assert(s.rec.partial_text.includes('Coverage 0/11; data through'));assert.equal(await s.page.getByTestId('admin-kpi-users-value').innerText(),'unavailable');
s.rec.subscription_health_failed_reads_text=await s.page.getByTestId('admin-subscription-health').innerText();
await s.page.screenshot({path:path.join(root,'dashboard_all_reads_failed.png'),fullPage:true});s.setFailed(false);await s.page.reload();await s.page.getByTestId('admin-kpi-data-through').waitFor();assert.equal(await s.page.getByTestId('admin-kpi-users-value').innerText(),'0');s.rec.complete_coverage_visible=/coverage/i.test(await s.page.getByTestId('admin-kpi-section').innerText());assert.equal(s.rec.complete_coverage_visible,false);s.rec.result='R-417-03_AND_SCOPE_LIMIT_REPRODUCED';await s.finish();
s=await setup('mobile_kpi_unavailable','/admin/portal/dashboard',null,{width:390,height:844});await s.page.getByTestId('admin-kpi-partial').waitFor();assert.equal(await s.page.getByTestId('admin-kpi-mrr-value').innerText(),'unavailable');s.rec.horizontal_overflow=await s.page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth);await s.page.getByTestId('admin-kpi-section').screenshot({path:path.join(root,'mobile_kpi_unavailable.png')});s.rec.result='MOBILE_RENDER_CAPTURED';await s.finish();
}finally{await browser.close();server.close();fs.writeFileSync(path.join(root,'browser_probe.json'),JSON.stringify(report,null,2)+'\n')}}
main().then(()=>console.log('Browser cases complete:',report.cases.length)).catch(e=>{console.error(e);server.close();process.exitCode=1});
