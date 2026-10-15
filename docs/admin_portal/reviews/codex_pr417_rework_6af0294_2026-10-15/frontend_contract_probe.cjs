// Read-only source-render probe. React state is injected to represent received
// synthetic API payloads; it does not exercise networking/effects or a browser.
const fs = require('fs');
const path = require('path');
const { createRequire } = require('module');
const repo = '/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00';
const req = createRequire(path.join(repo, 'frontend/package.json'));
const React = req('react');
const { renderToStaticMarkup } = req('react-dom/server');
const babel = req('@babel/core');
function render(file, states, props = {}) {
  const filename = path.join(repo, 'frontend/src/pages/admin', file);
  const src = fs.readFileSync(filename, 'utf8');
  const code = babel.transformSync(src, { filename, babelrc:false, configFile:false,
    presets: [[req.resolve('@babel/preset-env'), { targets: { node: 'current' }}], req.resolve('@babel/preset-react')] }).code;
  let i = 0;
  const mockedReact = {...React, useState: () => [states[i++], () => {}], useEffect: () => {}};
  const localReq = (name) => {
    if (name === 'react') return mockedReact;
    if (name === '../../lib/api') return { api:{}, API:'http://127.0.0.1:1/api', tokens:{}, parseDate:(s)=>new Date(s) };
    if (name === '../../context/AuthContext') return { useAuth:()=>({user:{platform_role:'platform_admin'}}) };
    if (name === '../../lib/permissions') return { canExportAdminReports:()=>true };
    if (name === './AdminIntegrationDrawer') return ()=>null;
    return req(name);
  };
  const module = {exports:{}};
  new Function('require','module','exports',code)(localReq,module,module.exports);
  return renderToStaticMarkup(React.createElement(module.exports.default, props));
}
const stripe = {slug:'stripe',label:'Stripe (Payments)',configured:true,status_label:'unavailable',
  observed:{status:'unavailable',last_valid_observation_at:null,basis:'last processed billing event',unavailable:['stale_count','recent_summaries']},
  last_successful_event_at:null,stale_count:null,retry_count:null,recent_summaries:null};
const resend = {slug:'resend',label:'Resend',configured:true,status_label:'unavailable',
  observed:{status:'unavailable',last_valid_observation_at:null,basis:'pending queue only',unavailable:['pending_email_count']},pending_email_count:null};
const list = render('AdminIntegrations.jsx',[[stripe,resend],false,null,0,null]);
const drawer = render('AdminIntegrationDrawer.jsx',[stripe,null,false],{slug:'stripe',onClose:()=>{}});
const meta = {_partial:false,_unavailable:[],_coverage:{observed:6,expected:6},_data_through:'2026-10-15T01:00:00+00:00',_generated_at:'2026-10-15T01:00:00+00:00'};
const usage={...meta,new_users:1,new_facilities:0,new_horses:2,audit_events:null,denied_events:null,new_support_tickets:1,_partial:true,_unavailable:['audit_events','denied_events'],_coverage:{observed:4,expected:6}};
const subs={...meta,total:1,new_in_window:1,by_status:{active:1},by_tier:{basic:1},_coverage:{observed:4,expected:4}};
const facilities={...meta,total_facilities:1,new_facilities_in_window:1,total_horses:2,facilities_by_status:{active:1},horses_summary:{facilities_with_horses:1,max_horses_at_facility:2},_coverage:{observed:5,expected:5}};
const reports=render('AdminReports.jsx',['30d','usage',usage,subs,facilities,false,null,0,false,null]);
function ddFor(html,label){const re=new RegExp('<dt[^>]*>'+label.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'</dt><dd[^>]*>(.*?)</dd>','s');return html.match(re)?.[1]??'NO_MATCH';}
const result={source_head:'6af0294ba1f31c49629b1347c0404abae04a4937',method:'Read-only Babel compilation and React SSR with injected received payload state; not browser or network integration evidence',
 list_stale_retries_dd:ddFor(list,'Stale / retries'),list_pending_emails_dd:ddFor(list,'Pending emails'),
 drawer_stale_retries_dd:ddFor(drawer,'Stale / retries'),drawer_retry_count_dd:ddFor(drawer,'Retry count'),
 reports_partial_coverage_present:reports.includes('Coverage 4/6'),reports_data_through_label_present:reports.includes('Data through')||reports.includes('data through'),
 reports_payload_timestamp_present:reports.includes('2026-10-15')||reports.includes('Oct 15'),reports_full_coverage_present:reports.includes('Coverage 4/4')||reports.includes('Coverage 5/5')};
fs.writeFileSync(path.join(__dirname,'frontend_contract_probe.json'),JSON.stringify(result,null,2)+'\n');
fs.writeFileSync(path.join(__dirname,'frontend_contract_probe.html.txt'),[list,drawer,reports].join('\n\n'));
console.log(JSON.stringify(result,null,2));
