const fs=require('fs');const vm=require('vm');
const source='/tmp/equinesync-pr461-9c7a108/source/frontend/src/pages/';
const deps='/Users/rianray/EquineSync-V5/frontend/node_modules/';
const babel=require(deps+'@babel/core');const React=require(deps+'react');const Server=require(deps+'react-dom/server');
const cases=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const kpi=fs.readFileSync(source+'admin/AdminKpiCards.jsx','utf8');
const fragment=kpi.slice(kpi.indexOf('const formatCurrencyCents'),kpi.indexOf('const Card ='));
const code=babel.transformSync(fragment+'\nmodule.exports=RecurringDetail;', {babelrc:false,configFile:false,plugins:[[require(deps+'@babel/plugin-transform-react-jsx'),{runtime:'classic'}]]}).code;
const box={React,module:{exports:{}},UNAVAILABLE:'unavailable'};vm.runInNewContext(code,box);
const billing=fs.readFileSync(source+'AdminBillingDashboard.jsx','utf8');
const fragment2=billing.slice(billing.indexOf('function recurringSubtext'),billing.indexOf('function MetricCard'));
const result={};for (const [name,summary]of Object.entries(cases)) {
 const html=Server.renderToStaticMarkup(React.createElement(box.module.exports,{summary}));
 const billingbox={formatCents:v=>'$'+(v/100).toFixed(2),summary};
 vm.runInNewContext(fragment2+'\nresult={active:recurringSubtext(summary,"active"),past_due:recurringSubtext(summary,"past_due"),coverage:recurringCoverage(summary)};',billingbox);
 result[name]={summary,kpi_text:html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').trim(),billing:billingbox.result};
}
console.log(JSON.stringify(result,null,2));
