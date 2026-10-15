const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert').strict;
const {chromium}=require('/Users/rianray/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=__dirname,origin='http://127.0.0.1:4315';
const metrics=JSON.parse(fs.readFileSync(path.join(root,'metric_failure_probe.json'))).cases;
const integrations=JSON.parse(fs.readFileSync(path.join(root,'integration_probes.json'))).cases;
const met=(surface,failed)=>metrics.find(c=>c.surface===surface&&c.all_reads_fail===failed).body;
const integ=name=>integrations.find(c=>c.name===name).response;
const user={id:'synthetic-pr417',full_name:'Synthetic Reviewer',email:'reviewer@equinesync.test',role:'horse_owner',platform_role:'platform_admin'};
const report={head:'55df7aaae07fbadb73a48d8cccdeb724f1c26cf9',scope:'Production frontend built from exact head; real router/AuthContext; synthetic API transport uses captured offline backend probe responses where available. External requests intercepted; no live backend/staging/provider calls.',cases:[]};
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
 return {context,page,rec,setFailed:v=>failed=v,finish:async()=>{assert.deepEqual(rec.page_errors,[]);assert.deepEqual(rec.console_errors,[]);report.cases.push(rec);await context.close()}};
}

let s=await setup('integration_null_counters_then_real_zero','/admin/portal/integrations');
await s.page.getByTestId('integration-stripe-stale-count').waitFor();
for(const id of ['integration-stripe-stale-count','integration-resend-pending-emails']) {
 assert.equal(await s.page.getByTestId(id).innerText(),'unavailable');
 assert.equal(await s.page.getByTestId(id).getAttribute('data-unavailable'),'true');
}
s.rec.genuine_ok_event_label=await s.page.getByTestId('admin-integration-card-webhooks').getByTestId('integration-status-healthy').innerText();
await s.page.getByTestId('admin-integration-card-stripe').click();await s.page.getByTestId('integration-detail-health').waitFor();
for(const id of ['integration-detail-stale-count','integration-detail-retry-count'])assert.equal(await s.page.getByTestId(id).innerText(),'unavailable');
await s.page.screenshot({path:path.join(root,'integration_drawer_unavailable.png'),fullPage:true});
await s.page.getByTestId('admin-integration-drawer-close').click();
await s.page.getByTestId('admin-integration-card-resend').click();
assert.equal(await s.page.getByTestId('integration-detail-pending-emails').innerText(),'unavailable');
await s.page.getByTestId('admin-integration-drawer-close').click();
s.setFailed(false);await s.page.getByTestId('admin-integrations-refresh').click();
await s.page.waitForFunction(()=>document.querySelector('[data-testid="integration-stripe-stale-count"]').textContent==='0');
assert.equal(await s.page.getByTestId('integration-resend-pending-emails').innerText(),'0');
assert.equal(await s.page.getByTestId('integration-stripe-stale-count').getAttribute('data-unavailable'),null);
await s.page.getByTestId('admin-integration-card-stripe').click();await s.page.getByTestId('integration-detail-retry-count').waitFor();
assert.equal(await s.page.getByTestId('integration-detail-stale-count').innerText(),'0');assert.equal(await s.page.getByTestId('integration-detail-retry-count').innerText(),'0');
s.rec.result='PASS: R-417-01 and R-417-02';await s.finish();
s=await setup('report_all_failed_unknown_then_valid_zero_with_coverage','/admin/portal/reports');
await s.page.getByTestId('admin-reports-usage-freshness').waitFor();
s.rec.failed_freshness={};s.rec.complete_freshness={};
for(const [card,total]of [['usage',6],['subs',4],['facilities',5]]){
 const text=await s.page.getByTestId('admin-reports-'+card+'-freshness').innerText();s.rec.failed_freshness[card]=text;
 assert(text.includes('Coverage 0/'+total));assert(text.includes('unknown (no valid observation)'));
}
await s.page.screenshot({path:path.join(root,'reports_unavailable_unknown.png'),fullPage:true});
s.setFailed(false);await s.page.getByTestId('admin-reports-refresh').click();await s.page.waitForFunction(()=>!document.querySelector('[data-testid="admin-reports-usage-partial"]'));
for(const [card,total]of [['usage',6],['subs',4],['facilities',5]]){
 const text=await s.page.getByTestId('admin-reports-'+card+'-freshness').innerText();s.rec.complete_freshness[card]=text;
 assert(text.includes('Coverage '+total+'/'+total));assert(text.includes('data through'));assert(!text.includes('unknown'));
}
assert.equal(await s.page.getByTestId('report-new-users').innerText(),'0');
await s.page.screenshot({path:path.join(root,'reports_complete_freshness.png'),fullPage:true});s.rec.result='PASS: R-417-03 and R-417-04';await s.finish();
s=await setup('kpi_and_subscription_health_all_failed_then_zero','/admin/portal/dashboard');
await s.page.getByTestId('admin-kpi-freshness').waitFor();
s.rec.failed_kpi_freshness=await s.page.getByTestId('admin-kpi-freshness').innerText();
assert(s.rec.failed_kpi_freshness.includes('Coverage 0/11'));assert(s.rec.failed_kpi_freshness.includes('unknown (no valid observation)'));
assert.equal(await s.page.getByTestId('admin-kpi-users-value').innerText(),'unavailable');
s.rec.subscription_health_failure_text=await s.page.getByTestId('admin-subscription-health').innerText();
assert(s.rec.subscription_health_failure_text.includes('Coverage 0/12'));
assert.equal(await s.page.getByTestId('admin-subscription-health').locator('[data-unavailable="true"]').count(),10);
await s.page.screenshot({path:path.join(root,'dashboard_unavailable_unknown.png'),fullPage:true});
s.setFailed(false);await s.page.reload();await s.page.getByTestId('admin-kpi-freshness').waitFor();
assert.equal(await s.page.getByTestId('admin-kpi-users-value').innerText(),'0');
s.rec.complete_kpi_freshness=await s.page.getByTestId('admin-kpi-freshness').innerText();
assert(s.rec.complete_kpi_freshness.includes('Coverage 11/11'));assert(!s.rec.complete_kpi_freshness.includes('unknown'));
assert.equal(await s.page.getByTestId('admin-subscription-health-partial').count(),0);
assert.equal(await s.page.getByTestId('admin-subscription-health').locator('[data-unavailable]').count(),0);
s.rec.subscription_health_complete_text=await s.page.getByTestId('admin-subscription-health').innerText();
s.rec.subscription_health_complete_coverage_shown=/coverage/i.test(s.rec.subscription_health_complete_text);
s.rec.subscription_health_data_through_shown=/data through/i.test(s.rec.subscription_health_complete_text);
s.rec.result='PASS: original findings and subscription-health unavailable correction; residual metadata UI omission recorded';await s.finish();
s=await setup('mobile_kpi_unavailable','/admin/portal/dashboard',null,{width:390,height:844});
await s.page.getByTestId('admin-kpi-freshness').waitFor();assert.equal(await s.page.getByTestId('admin-kpi-mrr-value').innerText(),'unavailable');
s.rec.horizontal_overflow=await s.page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth);assert.equal(s.rec.horizontal_overflow,false);
assert((await s.page.getByTestId('admin-kpi-freshness').innerText()).includes('unknown (no valid observation)'));
await s.page.getByTestId('admin-kpi-section').screenshot({path:path.join(root,'mobile_kpi_unavailable_unknown.png')});s.rec.result='PASS';await s.finish();
}finally{await browser.close();server.close();fs.writeFileSync(path.join(root,'browser_probe.json'),JSON.stringify(report,null,2)+'\n')}}
main().then(()=>console.log('Browser cases complete:',report.cases.length)).catch(e=>{console.error(e);server.close();process.exitCode=1});
