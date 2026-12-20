// FF-21-R007, the lead's ruling (B22): the care notice set-up, read-only, for barn leads. It shows what
// GET /care/notice-configuration says and nothing more: a channel is "set up", never "delivered", and a row the
// response reports off says its channels are not in use. A 403 says "You don't have access."; a 404, or an empty or
// partial answer, shows nothing it can't back up. Rows are seeded with the server's own text
// (core/care_notice_configuration.py TRIGGERS and configuration()).
import React from 'react';
import fs from 'fs';
import path from 'path';
import {act,render,screen,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
let mockUser={id:'lead',role:'barn_manager',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
import {api} from '../lib/api';
import {canAccessRole} from '../lib/permissions';
import {BARN_LEAD_ROLES} from '../lib/barnLeads';
import CareNotices from './CareNotices';

const DUE={id:'task_due_reminder',kind:'due_reminder',label:'Care task due reminder',trigger:'A care task reaches its due time',
  recipient:'Nobody: no due reminder is sent',channels:[],enabled:false,automatic:null,
  controlled_by:'Not available. Today\'s Tasks lists what is due; no reminder cadence is defined.',quiet_hours:'Not applicable',
  acknowledgement:'Not applicable',accountable_owner:'Care',missing_configuration:[]};
const NEED_HELP={id:'staff_need_help',kind:'help_request',label:'Staff Need Help',
  trigger:'A staff member asks for help with a care task or exception',
  recipient:'The current admins, managers or trainers a barn manager names',channels:['inbox'],enabled:false,automatic:null,
  controlled_by:'Off until a barn manager turns it on and names recipients (and CARE_NEED_HELP_ENABLED for the environment). Direct phone or in-person contact can be recorded either way.',
  quiet_hours:'Inbox notices are never held; quiet hours do not apply.',
  acknowledgement:'Tracked: a request stays unacknowledged until a recipient acknowledges it; sending is not a response',
  accountable_owner:'Care',missing_configuration:['Turned on for the barn, but Need Help is not enabled in this environment']};
const STATUS_NOTICES={id:'task_status_notices',kind:'status_notice',label:'Care task status notices',
  trigger:'A care task is created, reassigned, completed, skipped or voided',
  recipient:'The barn admin and managers (never the person acting), and horse owners for medication, farrier, vet, rehab and feed tasks, each by their own notice preferences',
  channels:['inbox','email'],enabled:true,automatic:true,
  controlled_by:'The notification dispatcher (DISABLE_NOTIFICATIONS unset) and each person\'s preferences. By default, email goes only for a skipped or voided medication task',
  quiet_hours:'Non-critical emails wait until quiet hours end; the inbox is never held',acknowledgement:'Not required',
  accountable_owner:'Care with Communications',missing_configuration:[]};
const MISSED={id:'missed_care',kind:'required_escalation',label:'Missed care',trigger:"A care task's window closes without an outcome",
  recipient:'The barn admin and managers',channels:['inbox'],enabled:true,automatic:false,
  controlled_by:"The task materializer loop (automatic when DISABLE_TASK_MATERIALIZER is unset), or a manager's manual sweep",
  quiet_hours:'Inbox notices are never held; quiet hours do not apply.',
  acknowledgement:'Tracked: each miss stays open until acknowledged with a reason and action; nothing escalates an unacknowledged miss',
  accountable_owner:'Care',missing_configuration:['Automatic run is off here; only a manual run notifies']};
const QUIET={enabled:true,start:'21:00',end:'06:00',timezone:'America/New_York',applies_to:'Non-critical task-event emails. The inbox is never held.'};
const RESPONSE={barn_id:'barn',sms_used:false,quiet_hours:QUIET,triggers:[DUE,NEED_HELP,STATUS_NOTICES,MISSED]};

let reply;
beforeEach(()=>{jest.clearAllMocks();mockUser={id:'lead',role:'barn_manager',barn_id:'barn'};
  reply=()=>Promise.resolve({data:RESPONSE});
  api.get.mockImplementation(p=>p==='/care/notice-configuration'?reply():Promise.reject({response:{status:404}}));});
const show=async()=>{let view;await act(async()=>{view=render(<MemoryRouter><CareNotices/></MemoryRouter>);});return view;};
const line=(id,field)=>screen.getByTestId(`care-notice-${id}-${field}`);

test('a lead sees exactly the rows the response contains, in its order',async()=>{
  await show();
  const rows=within(screen.getByTestId('care-notices-rows')).getAllByRole('listitem').filter(li=>li.dataset.testid?.startsWith('care-notice-'));
  expect(rows.map(li=>li.dataset.testid)).toEqual(['care-notice-task_due_reminder','care-notice-staff_need_help',
    'care-notice-task_status_notices','care-notice-missed_care']);
  expect(screen.getAllByRole('heading',{level:2}).map(h=>h.textContent)).toEqual(['Care task due reminder','Staff Need Help',
    'Care task status notices','Missed care']);
  expect(api.get).toHaveBeenCalledWith('/care/notice-configuration',{_expectedUser:'lead',_expectedBarn:'barn'});
});

test('it renders every field in words, exactly as the response gives it',async()=>{
  await show();
  expect(line('missed_care','status')).toHaveTextContent('Status: On. The server reports it can run for this barn.');
  expect(line('missed_care','kind')).toHaveTextContent('Kind: Required escalation');
  expect(line('missed_care','trigger')).toHaveTextContent("When: A care task's window closes without an outcome");
  expect(line('missed_care','recipient')).toHaveTextContent('Recipients: The barn admin and managers');
  expect(line('missed_care','channels')).toHaveTextContent(/^Channels set up:\s*Inbox$/);
  expect(line('missed_care','automatic')).toHaveTextContent('Automatic run: Off');
  expect(line('missed_care','controlled-by')).toHaveTextContent(`Controlled by: ${MISSED.controlled_by}`);
  expect(line('missed_care','quiet-hours')).toHaveTextContent('Quiet hours: Inbox notices are never held; quiet hours do not apply.');
  expect(line('missed_care','acknowledgement')).toHaveTextContent(`Acknowledgement: ${MISSED.acknowledgement}`);
  expect(line('missed_care','owner')).toHaveTextContent('Accountable owner: Care');
  expect(line('missed_care','missing')).toHaveTextContent('Missing configuration: Automatic run is off here; only a manual run notifies');
  expect(line('task_status_notices','automatic')).toHaveTextContent('Automatic run: On');
  expect(line('task_due_reminder','automatic')).toHaveTextContent('Automatic run: Not applicable');
  expect(line('task_due_reminder','channels')).toHaveTextContent('Channels set up: None');
  expect(line('task_due_reminder','missing')).toHaveTextContent('Missing configuration: None listed');
  expect(line('staff_need_help','kind')).toHaveTextContent('Kind: Help request');
  expect(line('task_status_notices','kind')).toHaveTextContent('Kind: Status notice');
  expect(line('task_due_reminder','kind')).toHaveTextContent('Kind: Due reminder');
  expect(screen.getByTestId('care-notices-sms')).toHaveTextContent('SMS: Not used by any notice listed here');
  expect(screen.getByTestId('care-notices-quiet')).toHaveTextContent('Barn quiet hours: On, 21:00 to 06:00 (America/New_York)');
  expect(screen.getByTestId('care-notices-quiet-applies')).toHaveTextContent('Quiet hours apply to: Non-critical task-event emails. The inbox is never held.');
  expect(screen.queryByText('barn')).not.toBeInTheDocument();   // the barn id is not a fact for the reader
});

test('the need-help row follows the response: off, with its channel not in use and what is missing',async()=>{
  await show();
  expect(line('staff_need_help','status')).toHaveTextContent('Status: Off. The server reports it cannot run for this barn now.');
  expect(line('staff_need_help','channels')).toHaveTextContent('Channels set up: Inbox. Not in use while this is off.');
  expect(line('staff_need_help','missing')).toHaveTextContent('Turned on for the barn, but Need Help is not enabled in this environment');
});

test('a disabled channel is not described as delivering or in use',async()=>{
  await show();
  for (const id of ['staff_need_help','task_due_reminder']) {
    const row=screen.getByTestId(`care-notice-${id}`);
    const ours=Array.from(row.querySelectorAll('dt')).map(dt=>dt.textContent).join(' ')
      +' '+line(id,'status').textContent+' '+line(id,'channels').textContent;
    expect(ours).not.toMatch(/deliver|delivered|sends|sent to|arrives|reaches|in use$/i);
  }
  // A row reported on lists its channels as set up, still with no word of delivery.
  expect(line('task_status_notices','channels')).toHaveTextContent(/^Channels set up:\s*Inbox, Email$/);
  expect(line('task_status_notices','channels').textContent).not.toMatch(/deliver|not in use/i);
});

test('quiet hours reported off say Off, with no window',async()=>{
  reply=()=>Promise.resolve({data:{...RESPONSE,quiet_hours:{...QUIET,enabled:false,start:null,end:null,timezone:null}}});
  await show();
  expect(screen.getByTestId('care-notices-quiet')).toHaveTextContent(/^Barn quiet hours:\s*Off$/);
});

test('a 403 shows the access message and nothing else',async()=>{
  reply=()=>Promise.reject({response:{status:403,data:{detail:'Barn management or a trainer reviews care notices'}}});
  await show();
  expect(screen.getByTestId('care-notices-forbidden')).toHaveTextContent("You don't have access.");
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
});

test('a 404 says only that this is not available here',async()=>{
  reply=()=>Promise.reject({response:{status:404,data:{detail:'Not Found'}}});
  await show();
  expect(screen.getByTestId('care-notices-missing')).toHaveTextContent(/^This isn't available here\.$/);
  expect(screen.queryByText('Not Found')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-forbidden')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-failed')).not.toBeInTheDocument();
  expect(screen.queryByText('Loading…')).not.toBeInTheDocument();
});

test('a 401 asks for a new sign-in and shows nothing else',async()=>{
  reply=()=>Promise.reject({response:{status:401,data:{detail:'Not authenticated'}}});
  await show();
  expect(screen.getByTestId('care-notices-signed-out')).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.queryByText('Not authenticated')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-failed')).not.toBeInTheDocument();
});

test('Try again after a failed read reads again and shows the answer',async()=>{
  reply=()=>Promise.reject({response:{status:500}});
  await show();
  reply=()=>Promise.resolve({data:RESPONSE});
  await act(async()=>{screen.getByTestId('care-notices-retry').click();});
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.queryByTestId('care-notices-failed')).not.toBeInTheDocument();
  expect(screen.getByTestId('care-notices-configuration')).toBeInTheDocument();
});

// index.js mounts the app in StrictMode, which runs the first read's effect twice: the older answer, landing last,
// is not shown. StrictMode's unmount between the two runs moves capture() on, so the first read's answer is dropped.
test('of two overlapping reads, the older answer landing last is not shown',async()=>{
  const answers=[];
  reply=()=>new Promise(resolve=>{answers.push(resolve);});
  await act(async()=>{render(<React.StrictMode><MemoryRouter><CareNotices/></MemoryRouter></React.StrictMode>);});
  expect(answers).toHaveLength(2);
  // Quiet hours turned off between the two reads (care_notice_configuration's quiet_hours when they are off).
  await act(async()=>{answers[1]({data:RESPONSE});});
  await act(async()=>{answers[0]({data:{...RESPONSE,quiet_hours:{enabled:false,start:null,end:null,timezone:null,applies_to:QUIET.applies_to}}});});
  expect(screen.getByTestId('care-notices-quiet')).toHaveTextContent('On, 21:00 to 06:00 (America/New_York)');
});

// barn_clock.quiet_hours_state sends start, end and timezone together; a half window is still never printed.
test('quiet hours with part of the window give only what is complete',async()=>{
  reply=()=>Promise.resolve({data:{...RESPONSE,quiet_hours:{...QUIET,end:null}}});
  await show();
  expect(screen.getByTestId('care-notices-quiet')).toHaveTextContent(/^Barn quiet hours:\s*On$/);
  expect(screen.queryByText(/21:00/)).not.toBeInTheDocument();
  expect(screen.queryByText(/America\/New_York/)).not.toBeInTheDocument();
});

test('a failed read says only that it could not be loaded',async()=>{
  reply=()=>Promise.reject({response:{status:500}});
  await show();
  expect(screen.getByTestId('care-notices-failed')).toHaveTextContent('The care notice set-up could not be loaded. Try again');
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
});

test('an empty response shows nothing it can\'t back up',async()=>{
  reply=()=>Promise.resolve({data:{}});
  await show();
  const shown=screen.getByTestId('care-notices-configuration');
  expect(shown).toHaveTextContent(/^$/);
  expect(screen.queryByTestId('care-notices-sms')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-quiet')).not.toBeInTheDocument();
  expect(screen.queryByTestId('care-notices-none')).not.toBeInTheDocument();
});

test('an answer that is not an object shows nothing',async()=>{
  reply=()=>Promise.resolve({data:'<html>'});
  await show();
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
});

test('an empty list says none are listed',async()=>{
  reply=()=>Promise.resolve({data:{triggers:[]}});
  await show();
  expect(screen.getByTestId('care-notices-none')).toHaveTextContent('No notices are listed for this barn.');
});

test('a partial row shows only the fields it gives',async()=>{
  reply=()=>Promise.resolve({data:{triggers:[{id:'x',label:'Some notice',recipient:'The barn admin and managers'}]}});
  await show();
  const row=screen.getByTestId('care-notice-x');
  expect(row).toHaveTextContent(/^Some notice\s*Recipients: The barn admin and managers$/);
  for (const field of ['status','kind','trigger','channels','automatic','controlled-by','quiet-hours','acknowledgement','owner','missing']) {
    expect(screen.queryByTestId(`care-notice-x-${field}`)).not.toBeInTheDocument();
  }
});

test('an answer from before the sign-in changed is not shown, and the page says why',async()=>{
  let answer;
  reply=()=>new Promise(resolve=>{answer=resolve;});
  const view=await show();
  mockUser={id:'someone-else',role:'barn_manager',barn_id:'barn'};
  await act(async()=>{view.rerender(<MemoryRouter><CareNotices/></MemoryRouter>);});
  await act(async()=>{answer({data:RESPONSE});});
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
  expect(screen.getByTestId('care-notices-locked')).toHaveTextContent(/^Your sign-in or active barn changed\. Reload this page\.$/);
  expect(api.get).toHaveBeenCalledTimes(1);   // a locked page reads nothing more
});

test('a page whose sign-in changed after it answered no longer shows that answer',async()=>{
  const view=await show();
  expect(screen.getByTestId('care-notices-configuration')).toBeInTheDocument();
  mockUser={id:'lead',role:'trainer',barn_id:'barn'};   // the same person, another role: another context
  await act(async()=>{view.rerender(<MemoryRouter><CareNotices/></MemoryRouter>);});
  expect(screen.queryByTestId('care-notices-configuration')).not.toBeInTheDocument();
  expect(screen.getByTestId('care-notices-locked')).toBeInTheDocument();
});

describe('entry points',()=>{
  test('the route admits only barn leads: grooms and owners get the Forbidden page, never this one',()=>{
    const app=fs.readFileSync(path.join(__dirname,'..','App.js'),'utf8');
    expect(app).toContain('<Route path="/care/notices" element={permit(<CareNotices />, BARN_LEAD_ROLES)} />');
    expect(BARN_LEAD_ROLES).toEqual(['admin','barn_owner','barn_manager','trainer']);
    for (const role of ['groom','working_student','horse_owner','parent','rider','veterinarian','farrier','service_provider']) {
      expect(canAccessRole({role},BARN_LEAD_ROLES)).toBe(false);
    }
  });
  test('no menu lists the page: the one link is on Today, for leads (Today.reassign.test.jsx)',()=>{
    const nav=fs.readFileSync(path.join(__dirname,'..','lib','roleNavigation.js'),'utf8')
      +fs.readFileSync(path.join(__dirname,'..','components','useSidebarNavigation.js'),'utf8');
    expect(nav).not.toContain('/care/notices');
  });
});
