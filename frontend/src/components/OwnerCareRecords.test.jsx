// Founder, 31 Oct 2026 15:21Z: owners see the barn's daily checks and alerts on their horse, as recorded.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import OwnerCareRecords from './OwnerCareRecords';

const checks={items:[{id:'c1',check_type:'water',status:'needs_attention',checked_at:'2026-10-31T08:00:00Z',notes:'PRIVATE note',payload:{x:'PRIVATE'}},
                     {id:'c2',check_type:'feed',status:'ok',checked_at:'refused feed, colic signs?'},
                     {id:'c3',check_type:'hay',status:'ok',checked_at:'colic 12'}]};
const open={items:[{id:'a1',alert_type:'water',severity:'urgent',status:'open',first_seen_at:'2026-10-31T08:05:00Z',resolution_note:'PRIVATE'}]};
const closed={items:[{id:'a2',alert_type:'hay_net',severity:'attention',status:'closed',first_seen_at:'2026-10-30T08:00:00Z',closed_at:'2026-10-30T18:00:00Z',resolution_note:'PRIVATE resolution'}]};
const err=(status)=>Object.assign(new Error('x'),{response:{status}});
// The medication list is off (404) unless a test gives it rows.
const route=({checks:c,open:o,closed:cl,doses:d=err(404)})=>api.get.mockImplementation((path,config)=>{
  const v=path.includes('/medications-given')?d:path.includes('/daily-checks')?c:(config?.params?.status==='closed'?cl:o);
  return v instanceof Error?Promise.reject(v):Promise.resolve({data:v});
});
beforeEach(()=>jest.clearAllMocks());

test('checks and open and closed alerts show as recorded, never their notes or a typed time',async()=>{
  route({checks,open,closed});
  const {container}=render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByTestId('owner-daily-check-c1')).toHaveTextContent('Water check');
  expect(screen.getByTestId('owner-daily-check-c1')).toHaveTextContent('Needs attention');
  expect(screen.getByTestId('owner-daily-check-c2')).toHaveTextContent('Time not recorded');
  expect(screen.getByTestId('owner-daily-check-c3')).toHaveTextContent('Time not recorded');  // Date.parse alone would invent 2001
  expect(await screen.findByTestId('owner-alert-a1')).toHaveTextContent('Water');
  expect(screen.getByTestId('owner-alert-a1')).toHaveTextContent('Urgent');
  const shut=await screen.findByTestId('owner-alert-a2');
  expect(shut).toHaveTextContent('Hay net');expect(shut).toHaveTextContent('Closed');expect(shut).toHaveTextContent(', closed Oct 30');
  expect(container.innerHTML).not.toMatch(/PRIVATE|colic|2001/);
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/daily-checks',expect.objectContaining({params:{limit:20}}));
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/alerts',expect.objectContaining({params:{limit:20,status:'active'}}));
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/alerts',expect.objectContaining({params:{limit:10,status:'closed'}}));
});

test('nothing recorded says so for each list',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]}});
  render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByText('No daily checks are recorded for this horse yet.')).toBeInTheDocument();
  expect(await screen.findByText('No open alerts for this horse.')).toBeInTheDocument();
  expect(await screen.findByText('No closed alerts are recorded for this horse.')).toBeInTheDocument();
});

test.each([403,404])('a list the server refuses (%s) is left out',async status=>{
  route({checks:err(status),open:err(status),closed:err(status)});
  const {container}=render(<OwnerCareRecords horseId='h1'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(4));
  await new Promise(r=>setTimeout(r,0));
  expect(container).toBeEmptyDOMElement();
});

test('a failed or malformed read says so, can be retried, and is not an alert',async()=>{
  route({checks:{items:{}},open:err(500),closed:{items:[]}});
  render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByText('Daily checks could not be loaded. They are not shown, not missing.')).toBeInTheDocument();
  expect(await screen.findByText('Open alerts could not be loaded. They are not shown, not missing.')).toBeInTheDocument();
  expect(screen.queryByRole('alert')).toBeNull();
  route({checks:{items:[]},open,closed:{items:[]}});
  fireEvent.click(screen.getByRole('button',{name:'Try loading open alerts again'}));
  expect(await screen.findByTestId('owner-alert-a1')).toBeInTheDocument();
});

test('nothing shows while the lists are loading',async()=>{
  api.get.mockImplementation(()=>new Promise(()=>{}));
  const {container}=render(<OwnerCareRecords horseId='h1'/>);
  expect(container).toBeEmptyDOMElement();
});

// Owner transparency T4: "Show notes" where the server offers them; an older note under review says so.
test('no Show notes control when the server does not offer notes',async()=>{
  route({checks,open,closed});
  render(<OwnerCareRecords horseId='h1'/>);
  await screen.findByTestId('owner-daily-check-c1');
  expect(screen.queryByTestId('owner-show-notes')).toBeNull();
});

test('Show notes asks for the notes and shows them as written, or the review placeholder',async()=>{
  const offered=(v)=>({...v,notes_available:true});
  const noted={notes_available:true,items:[
    {id:'n1',check_type:'general',status:'ok',checked_at:'2026-11-02T08:00:00Z',notes:'Ate well, a bit footsore',payload:{general:{observation:'Warm left fore'},x:{y:'not text we show'}}},
    {id:'n2',check_type:'water',status:'ok',checked_at:'2026-10-30T08:00:00Z',notes_state:'under_review'}]};
  api.get.mockImplementation((path,config)=>{
    const withNotes=config?.params?.notes===1;
    if(path.includes('/medications-given'))return Promise.reject(err(404));
    if(path.includes('/daily-checks'))return Promise.resolve({data:withNotes?noted:offered(checks)});
    const alerts=config?.params?.status==='closed'?closed:open;
    return Promise.resolve({data:offered(withNotes?{items:alerts.items.map(a=>a.id==='a2'?{...a,resolution_note:'Net replaced'}:{...a,resolution_note:undefined,notes_state:'under_review'})}:alerts)});
  });
  const {container}=render(<OwnerCareRecords horseId='h1'/>);
  const toggle=await screen.findByTestId('owner-show-notes');
  expect(toggle).toHaveTextContent('Show notes');expect(toggle).toHaveAttribute('aria-pressed','false');
  expect(container.innerHTML).not.toMatch(/PRIVATE/);  // nothing before the tap
  fireEvent.click(toggle);
  expect(await screen.findByText('Ate well, a bit footsore')).toBeInTheDocument();
  expect(screen.getByTestId('owner-daily-check-n1')).toHaveTextContent('Observation: Warm left fore');
  expect(screen.getByTestId('owner-daily-check-n1')).not.toHaveTextContent('not text we show');
  expect(screen.getByTestId('owner-daily-check-n2')).toHaveTextContent('The barn is reviewing this older note.');
  expect(await screen.findByText('Net replaced')).toBeInTheDocument();
  expect(screen.getByTestId('owner-alert-a1')).toHaveTextContent('The barn is reviewing this older note.');
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/daily-checks',expect.objectContaining({params:{limit:20,notes:1}}));
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/alerts',expect.objectContaining({params:{limit:10,status:'closed',notes:1}}));
  fireEvent.click(screen.getByTestId('owner-show-notes'));
  await waitFor(()=>expect(screen.queryByText('Ate well, a bit footsore')).toBeNull());
  expect(screen.getByTestId('owner-show-notes')).toHaveTextContent('Show notes');
});

// Founder, 8 Nov 2026 (item 10): who gave each dose (name and profile type), the medication, the dose, when, and notes.
const doses={items:[
  {id:'d1',medication:'Bute',dose:'2',unit:'g',route:'oral',outcome:'done',corrected:false,given_at:'2026-11-08T18:00:00Z',time_known:true,
   given_by:{name:'Gina Groom',profile_type:'Groom'},notes:'Took it in applesauce'},
  {id:'d2',medication:'Omeprazole',dose:null,unit:null,route:null,outcome:'refused',corrected:false,given_at:'2026-11-08T07:00:00Z',time_known:true,
   given_by:{name:null,profile_type:'Barn manager'},notes_state:'under_review'},
  {id:'d3',medication:null,outcome:'skipped',corrected:true,given_at:null,time_known:false,given_by:{name:'Pat',profile_type:null},reason:'Vet said wait'}]};

// G-067: a dose on a task shared with another family's horse says there is a note, never what it says.
test('a dose on a task shared with another family\'s horse says there is a note, never what it says',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:{items:[{id:'d4',medication:null,outcome:'done',corrected:false,
    given_at:'2026-11-08T18:00:00Z',time_known:true,given_by:{name:'Gina Groom',profile_type:'Groom'},notes_state:'shared_task'}]}});
  render(<OwnerCareRecords horseId='h1'/>);
  const d4=await screen.findByTestId('owner-dose-d4');
  expect(d4).toHaveTextContent('Medication');
  expect(screen.getByTestId('owner-note-shared-task')).toHaveTextContent(
    'The barn recorded a note on a task shared with other horses. Ask the barn about it.');
  expect(d4).not.toHaveTextContent('Note:');
});

test('the medication given shows who, what, how much, when and the note, without Show notes',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses});
  render(<OwnerCareRecords horseId='h1'/>);
  const d1=await screen.findByTestId('owner-dose-d1');
  for(const text of ['Bute','2 g','oral','Given','By Gina Groom, Groom','Nov 8','Note: Took it in applesauce'])expect(d1).toHaveTextContent(text);
  const d2=screen.getByTestId('owner-dose-d2');
  expect(d2).toHaveTextContent('Omeprazole');expect(d2).toHaveTextContent('Refused');
  expect(d2).toHaveTextContent('By a person whose name is not recorded, Barn manager');
  expect(d2).toHaveTextContent('The barn is reviewing this older note.');
  const d3=screen.getByTestId('owner-dose-d3');
  expect(d3).toHaveTextContent('Medication');expect(d3).toHaveTextContent('Not given (corrected)');
  expect(d3).toHaveTextContent('Time not recorded');expect(d3).toHaveTextContent('Reason: Vet said wait');
  expect(d3).toHaveTextContent('By Pat');expect(d3).not.toHaveTextContent('Pat,');
  expect(screen.queryByTestId('owner-show-notes')).toBeNull();
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/medications-given',expect.objectContaining({params:{days:30,limit:50}}));
});

test('a list cut short by the server says so, and a full one does not',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:{...doses,more:true}});
  const {unmount}=render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByText('Not every dose from the last 30 days is shown here: these are the latest.')).toBeInTheDocument();
  unmount();
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses});
  render(<OwnerCareRecords horseId='h1'/>);
  await screen.findByTestId('owner-dose-d1');
  expect(screen.queryByText(/Not every dose/)).toBeNull();
});

test('no medication recorded says so, and a list the server leaves out is not shown',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:{items:[]}});
  const {unmount}=render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByText('No medication or supplements are recorded for this horse in the last 30 days.')).toBeInTheDocument();
  unmount();
  for(const status of [403,404]){
    route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:err(status)});
    const view=render(<OwnerCareRecords horseId='h1'/>);
    await screen.findByText('No daily checks are recorded for this horse yet.');
    expect(screen.queryByTestId('owner-medications-given')).toBeNull();
    view.unmount();
  }
});

test('a supplement given at feed time says which feed it came with',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:{items:[
    {id:'s1',kind:'supplement',medication:'1 scoop biotin',dose:null,unit:null,route:null,outcome:'done',with_feed:'morning',
     corrected:false,given_at:'2026-11-08T07:05:00Z',time_known:true,given_by:{name:'Gina Groom',profile_type:'Groom'}},
    {id:'s2',kind:'supplement',medication:'Electrolytes',outcome:'skipped',with_feed:null,corrected:false,
     given_at:'2026-11-07T17:05:00Z',time_known:true,given_by:{name:'Gina Groom',profile_type:'Groom'}}]}});
  render(<OwnerCareRecords horseId='h1'/>);
  const s1=await screen.findByTestId('owner-dose-s1');
  expect(s1).toHaveTextContent('1 scoop biotin');expect(s1).toHaveTextContent('Given with the morning feed');
  expect(screen.getByTestId('owner-dose-s2')).toHaveTextContent('The feed was not given');
  expect(screen.getByText('Medication and supplements given')).toBeInTheDocument();
});

test.each([['partial','The evening feed was partly given'],['refused','The evening feed was refused'],
           ['issue','A problem was recorded with the evening feed'],['odd','Recorded with the evening feed']])(
  'a supplement row says what the record says about the feed (%s)',async(outcome,words)=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:{items:[{id:'s3',kind:'supplement',medication:'Supplements',
    outcome,with_feed:'evening',corrected:false,given_at:'2026-11-08T17:05:00Z',time_known:true,given_by:{name:'Gina',profile_type:'Groom'}}]}});
  render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByTestId('owner-dose-s3')).toHaveTextContent(words);
});

// Founder C58: where the server sends the founder's word (CARE_DOSE_OUTCOMES_ENABLED), the owner reads it.
test('a dose says the word the server sends, and falls back to the old label without one',async()=>{
  route({checks:{items:[]},open:{items:[]},closed:{items:[]},doses:{items:[
    {id:'w1',kind:'medication',medication:'Bute',outcome:'issue',outcome_word:'error',corrected:false,given_at:'2026-11-08T07:00:00Z',time_known:true,given_by:{name:'Gina',profile_type:'Groom'}},
    {id:'w2',kind:'medication',medication:'Bute',outcome:'done',outcome_word:'administered',corrected:true,given_at:'2026-11-08T07:00:00Z',time_known:true,given_by:{name:'Gina',profile_type:'Groom'}},
    {id:'w3',kind:'medication',medication:'Bute',outcome:'skipped',corrected:false,given_at:'2026-11-08T07:00:00Z',time_known:true,given_by:{name:'Gina',profile_type:'Groom'}}]}});
  render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByTestId('owner-dose-w1')).toHaveTextContent('Error');
  expect(screen.getByTestId('owner-dose-w1')).not.toHaveTextContent('Problem recorded');
  expect(screen.getByTestId('owner-dose-w2')).toHaveTextContent('Administered (corrected)');
  expect(screen.getByTestId('owner-dose-w3')).toHaveTextContent('Not given');
});
