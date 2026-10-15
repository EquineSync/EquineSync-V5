const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert').strict;
const {chromium}=require('/Users/rianray/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const root=__dirname,origin='http://127.0.0.1:4318';
const user={id:'synthetic-pr418',full_name:'Synthetic Reviewer',email:'reviewer@equinesync.test',role:'horse_owner',platform_role:'platform_admin'};
const complete={status_counts:{active:3,trialing:1,past_due:0,canceled:2,incomplete:0},provider_counts:{stripe:3,apple:0,google:0,manual:0,comped:0},webhook_health:{failed_last_24h:0,stuck_in_retry:0},_partial:false,_unavailable:[],_coverage:{observed:12,expected:12},_data_through:'2026-10-15T03:45:00+00:00',_generated_at:'2026-10-15T06:00:00+00:00'};
const partial={...complete,webhook_health:{failed_last_24h:null,stuck_in_retry:null},_partial:true,_unavailable:['webhook.failed_last_24h','webhook.stuck_in_retry'],_coverage:{observed:10,expected:12},_data_through:'2026-10-15T02:30:00+00:00'};
const failed=JSON.parse(JSON.stringify(complete));failed._partial=true;failed._coverage={observed:0,expected:12};failed._data_through=null;failed._generated_at='2026-10-15T04:00:00+00:00';failed._unavailable=[];
for(const [section,prefix] of [['status_counts','status'],['provider_counts','provider'],['webhook_health','webhook']])for(const k in failed[section]){failed[section][k]=null;failed._unavailable.push(prefix+'.'+k)}
const kpis={users_total:0,users_new_7d:0,facilities_total:0,facilities_new_7d:0,horses_total:0,horses_new_7d:0,subs_active:0,subs_trialing:0,subs_past_due:0,approvals_pending:0,mrr_cents:0,_partial:false,_unavailable:[],_coverage:{observed:11,expected:11},_data_through:'2026-10-14T01:00:00+00:00',_generated_at:'2026-10-15T06:00:00+00:00'};
const report={head:'13c874cf48bf56b7e862f8297ae96041e4f20c62',scope:'Production frontend with real router/AuthContext, synthetic API payloads; no real backend, auth, staging or provider. Browser plugin unavailable, existing Playwright used. Data-through differs from generation time and from KPI metadata.',cases:[]};
const server=http.createServer((req,res)=>{let f=path.join(root,'build',decodeURIComponent(new URL(req.url,origin).pathname));if(!fs.existsSync(f)||fs.statSync(f).isDirectory())f=path.join(root,'build/index.html');res.writeHead(200,{'content-type':({'.js':'text/javascript','.css':'text/css','.html':'text/html','.svg':'image/svg+xml','.png':'image/png','.json':'application/json'})[path.extname(f)]||'application/octet-stream'});fs.createReadStream(f).pipe(res)});
async function main(){await new Promise(r=>server.listen(4318,'127.0.0.1',r));const browser=await chromium.launch({headless:true});try{
for(const [name,viewport] of [['desktop',{width:1440,height:1000}],['mobile',{width:390,height:844}]]){
 const context=await browser.newContext({viewport,timezoneId:'UTC',serviceWorkers:'block'});await context.addInitScript(()=>localStorage.setItem('equine_token','synthetic-local-access'));
 const page=await context.newPage();let state=partial;const rec={viewport,page_errors:[],console_errors:[],requests:[],external_requests_intercepted:[],states:[]};
 page.on('pageerror',e=>rec.page_errors.push(e.message));page.on('console',m=>{if(m.type()==='error')rec.console_errors.push(m.text())});
 await page.route('**/*',async route=>{const u=new URL(route.request().url());if(u.origin!==origin){rec.external_requests_intercepted.push(u.origin+u.pathname);return route.fulfill({status:204,body:''})}
 if(!u.pathname.startsWith('/api/'))return route.continue();rec.requests.push(u.pathname);let value={};
 if(u.pathname==='/api/auth/me')value=user;
 else if(u.pathname==='/api/admin/portal/me')value={platform_role:'platform_admin',sections:['dashboard','reports'],section_capabilities:{}};
 else if(u.pathname==='/api/admin/portal/kpis')value=kpis;
 else if(u.pathname==='/api/admin/portal/subscription-health')value=state;
 else if(u.pathname==='/api/admin/portal/activity')value={items:[],total:0};
 return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(value)});
 });
 await page.goto(origin+'/admin/portal/dashboard');
 for(const [label,payload] of [['partial',partial],['complete',complete],['all_failed',failed]]){
  state=payload;if(label!=='partial')await page.reload();await page.getByTestId('admin-subscription-health-freshness').waitFor();
  assert.equal(page.url(),origin+'/admin/portal/dashboard');assert((await page.title()).length>0);await page.getByTestId('admin-layout-shell').waitFor();assert.equal(await page.locator('iframe#webpack-dev-server-client-overlay').count(),0);
  const text=await page.getByTestId('admin-subscription-health-freshness').innerText();assert(text.includes('Coverage '+payload._coverage.observed+'/12'));
  const attempt=await page.evaluate(v=>new Date(v).toLocaleString('en-US',{dateStyle:'medium',timeStyle:'short'}),payload._generated_at);assert(!text.includes(attempt));
  if(payload._data_through){const timestamp=await page.evaluate(v=>new Date(v).toLocaleString('en-US',{dateStyle:'medium',timeStyle:'short'}),payload._data_through);assert(text.includes(timestamp));assert(!text.includes('unknown'))}else assert(text.includes('unknown (no valid observation)'));
  assert.equal(await page.getByTestId('admin-subscription-health-partial').count(),payload._partial?1:0);
  const unavailable=await page.getByTestId('admin-subscription-health').locator('[data-unavailable="true"]').count();assert.equal(unavailable,label==='all_failed'?10:label==='partial'?2:0);
  assert((await page.getByTestId('admin-sub-health-active').innerText()).includes(label==='all_failed'?'unavailable':'3'));
  if(label!=='all_failed')assert((await page.getByTestId('admin-sub-health-past-due').innerText()).includes('0'));
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth);assert.equal(overflow,false);
  await page.getByTestId('admin-subscription-health').scrollIntoViewIfNeeded();
  if(name==='desktop'||label==='all_failed')await page.getByTestId('admin-subscription-health').screenshot({path:path.join(root,name+'_'+label+'.png')});
  rec.states.push({label,freshness:text,unavailable_displayed:unavailable,horizontal_overflow:overflow});
 }
 rec.url=page.url();rec.title=await page.title();assert.deepEqual(rec.page_errors,[]);assert.deepEqual(rec.console_errors,[]);report.cases.push(rec);await context.close();
}
}finally{await browser.close();server.close();fs.writeFileSync(path.join(root,'browser_probe.json'),JSON.stringify(report,null,2)+'\n')}}
main().then(()=>console.log('PASS: '+report.cases.length+' viewports, 3 payload states each')).catch(e=>{console.error(e);server.close();process.exitCode=1});
