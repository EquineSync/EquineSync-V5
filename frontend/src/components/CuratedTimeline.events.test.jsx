// Founder, 31 Oct 2026 15:21Z: owners see every care task, so each kind of event says what happened.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import CuratedTimeline from './CuratedTimeline';
const ev=(id,event_type,category,snap)=>({id,subject_horse_ids:['horse'],event_type,category,occurred_at:'2026-10-31T12:00:00Z',payload_snapshot:snap});

test('every event kind reads as what happened, and a withheld title falls back to its category',async()=>{
  api.get.mockResolvedValue({data:{items:[
    ev('a','task.created','turnout_out',{title:'AM turnout'}),
    ev('b','task.skipped','stall_clean',{title:'Stall clean'}),
    ev('b2','task.skipped','medication',{title:'Bute am',outcome:'refused'}),
    ev('c','task.voided','medication',{title:'Bute'}),
    ev('d','task.outcome_corrected','medication',{title:'Bute pm',after:'refused'}),
    ev('e','task.partial_recorded','rehab',{title:'Hand walk'}),
    ev('f','task.reassigned','feed',{title:'PM feed'}),
    ev('g','task.created','custom',{title:null}),
    ev('h','task.completed','feed',{title:'AM feed',outcome:'done'}),
  ]}});
  render(<CuratedTimeline horseId='horse'/>);
  for(const text of ['AM turnout scheduled','Stall clean skipped','Bute am refused','Bute record withdrawn by the barn','Bute pm corrected to refused',
    'Hand walk partially completed','PM feed reassigned','Task scheduled','AM feed completed'])
    expect(await screen.findByText(text)).toBeInTheDocument();
});

test('FF-06-R003: items group by when they happened, and one with no recorded time is shown last, not a failed list',async()=>{
  api.get.mockResolvedValue({data:{items:[
    {...ev('late','task.completed','feed',{title:'Hay recorded late',outcome:'done'}),occurred_at:'2026-11-02T09:00:00Z',happened_at:'2026-10-30T07:00:00+00:00',time_known:true},
    {...ev('lost','task.created','feed',{title:'Legacy entry'}),occurred_at:'not a time',happened_at:null,entered_at:null,time_known:false},
  ]}});
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByText('Hay recorded late completed')).toBeInTheDocument();
  expect(screen.queryByText(/unavailable/)).not.toBeInTheDocument();
  const unknown=screen.getByTestId('timeline-time-not-recorded');
  expect(unknown).toHaveTextContent('Time not recorded');
  expect(unknown).toHaveTextContent('Legacy entry scheduled');
  // The late-recorded item sits on the day it happened (30 Oct), not the day it was entered.
  expect(screen.getByText('Hay recorded late completed').closest('section')).not.toHaveTextContent('Time not recorded');
});


test('FF-06-R003: a time the server could not read is never guessed from occurred_at on the screen',async()=>{
  api.get.mockResolvedValue({data:{items:[
    {...ev('naive','task.created','feed',{title:'No offset'}),occurred_at:'2026-11-02T09:00:00',happened_at:null,entered_at:null,time_known:false},
  ]}});
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByTestId('timeline-time-not-recorded')).toHaveTextContent('No offset scheduled');
});

test('FF-06-R003: identity events read as the server words them, and the dates a person picks reach the server',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{items:[
    {id:'identity-1',event_type:'horse.correction_applied',category:'identity',occurred_at:'2026-10-31T12:00:00Z',happened_at:'2026-10-31T12:00:00+00:00',time_known:true,payload_snapshot:{title:'Identity corrected: breed'}},
  ]}});
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByText('Identity corrected: breed')).toBeInTheDocument();
  fireEvent.change(screen.getByTestId('timeline-from'),{target:{value:'2026-10-01'}});
  await waitFor(()=>expect(api.get.mock.calls.at(-1)[0]).toContain('&from=2026-10-01'));
  fireEvent.change(await screen.findByTestId('timeline-to'),{target:{value:'2026-10-31'}});
  await waitFor(()=>expect(api.get.mock.calls.at(-1)[0]).toContain('&from=2026-10-01&to=2026-10-31'));
  // Nothing in the range: the dates stay on view, and clearing them reads everything again.
  api.get.mockResolvedValue({data:{items:[]}});
  fireEvent.change(await screen.findByTestId('timeline-to'),{target:{value:'2026-10-02'}});
  expect(await screen.findByText('Nothing recorded between these dates.')).toBeInTheDocument();
  fireEvent.click(screen.getByTestId('timeline-clear-dates'));
  await waitFor(()=>expect(api.get.mock.calls.at(-1)[0]).not.toContain('from='));
});

test('FF-06-R003: the date input survives each change, so a date can be typed digit by digit',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{items:[ev('a','task.created','feed',{title:'AM feed'})]}});
  render(<CuratedTimeline horseId='horse'/>);
  const input=await screen.findByTestId('timeline-from');
  await screen.findByText('AM feed scheduled');
  const reads=api.get.mock.calls.length;
  fireEvent.change(input,{target:{value:'0002-10-03'}});   // the first year digit, as a browser reports it
  fireEvent.change(input,{target:{value:'0202-10-03'}});
  expect(screen.getByTestId('timeline-from')).toBe(input);
  expect(api.get.mock.calls.length).toBe(reads);
  fireEvent.change(input,{target:{value:'2026-10-03'}});
  expect(screen.getByTestId('timeline-from')).toBe(input);   // also while the list reloads
  await waitFor(()=>expect(api.get.mock.calls.at(-1)[0]).toContain('&from=2026-10-03'));
  await screen.findByText('AM feed scheduled');
  expect(screen.getByTestId('timeline-from')).toBe(input);
});

test('FF-06-R003: From after To is said, not read and failed',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{items:[]}});
  render(<CuratedTimeline horseId='horse'/>);
  fireEvent.change(await screen.findByTestId('timeline-from'),{target:{value:'2026-10-05'}});
  await waitFor(()=>expect(api.get.mock.calls.at(-1)[0]).toContain('&from=2026-10-05'));
  const reads=api.get.mock.calls.length;
  fireEvent.change(screen.getByTestId('timeline-to'),{target:{value:'2026-10-01'}});
  expect(await screen.findByText('The From date is after the To date.')).toBeInTheDocument();
  expect(api.get.mock.calls.length).toBe(reads);
});

test('FF-06-R003: dates holding more than the page says so',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{items:[ev('a','task.created','feed',{title:'AM feed'})],more:true}});
  render(<CuratedTimeline horseId='horse'/>);
  expect((await screen.findByTestId('timeline-more')).textContent).toContain('Showing the latest 1 in these dates');
});

test.each([["Asia/Tokyo","Nov 3, 2026","7:30 AM"],["America/Denver","Nov 2, 2026","3:30 PM"]])('FF-06-R003: a day and a time read on the barn clock in %s',async(zone,day,time)=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{barn_timezone:zone,items:[{...ev('a','task.created','feed',{title:'AM feed'}),time_known:true,happened_at:'2026-11-02T22:30:00+00:00'}]}});
  render(<CuratedTimeline horseId='horse'/>);
  const row=(await screen.findByText('AM feed scheduled')).closest('li');
  expect(screen.getByText(day)).toBeInTheDocument();
  expect(row.textContent.replace(/\s/g,' ')).toContain(time);
  expect(screen.getByTestId('timeline-zone').textContent).toContain(zone.replace('_',' '));
});

// Each case splits at its own barn's midnight, so a viewer in either zone still fails one if the zone is ignored.
test.each([['Asia/Tokyo','2026-11-02T14:00:00+00:00','2026-11-02T16:00:00+00:00','Nov 2, 2026','Nov 3, 2026'],
  ['America/Denver','2026-11-03T06:30:00+00:00','2026-11-03T07:30:00+00:00','Nov 2, 2026','Nov 3, 2026']])('FF-06-R003: two items either side of midnight in %s are two days',async(zone,early,late,before,after)=>{
  api.get.mockReset();
  const at=(id,when)=>({...ev(id,'task.created','feed',{title:id}),time_known:true,happened_at:when});
  api.get.mockResolvedValue({data:{barn_timezone:zone,items:[at('late',late),at('early',early)]}});
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByText(after)).toBeInTheDocument();
  expect(screen.getByText(before)).toBeInTheDocument();
});

test('FF-06-R003: a zone this browser cannot read falls back to the viewer clock and says so, never a blank page',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{barn_timezone:'Factory',items:[ev('a','task.created','feed',{title:'AM feed'})]}});
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByText('AM feed scheduled')).toBeInTheDocument();
  expect(screen.getByTestId('timeline-zone').textContent).toBe("The dates you choose follow the barn's clock.");
});

test('FF-06-R003: a life fact on a stated day shows that day and no clock time',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{items:[{id:'identity-f',event_type:'life_fact.birth',category:'identity',time_known:true,
    asserted_date:'2015-04-02',happened_at:'2015-04-03T05:00:00+00:00',occurred_at:'2026-10-01T15:00:00Z',payload_snapshot:{title:'Birth recorded'}}]}});
  render(<CuratedTimeline horseId='horse'/>);
  const row=(await screen.findByText('Birth recorded')).closest('li');
  expect(row.textContent).not.toMatch(/\d:\d\d/);
  expect(screen.getByText('Apr 2, 2015')).toBeInTheDocument();
});

// Founder C58: a dose's event says the founder's word where the server sends it; without one, as before.
test('a dose reads the founder word the server sends',async()=>{
  api.get.mockResolvedValue({data:{items:[
    {...ev('w1','task.completed','medication',{title:'Bute am',outcome:'issue'}),outcome_word:'error'},
    {...ev('w2','task.skipped','medication',{title:'Bute noon',outcome:'skipped'}),outcome_word:'not given'},
    {...ev('w3','task.partial_recorded','medication',{title:'Bute pm',outcome:'partial'}),outcome_word:'partial'},
    {...ev('w4','task.outcome_corrected','medication',{title:'Bute night',after:'done'}),outcome_word:'administered'},
    ev('w5','task.completed','medication',{title:'Bute late',outcome:'issue'}),
    {...ev('w6','task.outcome_corrected','medication',{title:'Bute dawn',after:'issue'}),outcome_word:'error'},
  ]}});
  render(<CuratedTimeline horseId='horse'/>);
  for(const text of ['Bute am error recorded','Bute noon not given','Bute pm partly given','Bute night corrected to administered',
    'Bute late noted as an issue','Bute dawn corrected to error'])
    expect(await screen.findByText(text)).toBeInTheDocument();
});

test('G-044: a recorded cost prints its cents, as the invoice it goes on does',async()=>{
  api.get.mockReset();
  api.get.mockResolvedValue({data:{items:[
    ev('vet','task.completed','vet',{title:'Vet visit',outcome:'done',vet_name:'Dr Hay',cost:45}),
    ev('farrier','task.completed','farrier',{title:'Shoeing',outcome:'done',farrier_name:'Sam Smith',cost:1234.5}),
  ]}});
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByText('$45.00')).toBeInTheDocument();
  expect(screen.getByText('$1,234.50')).toBeInTheDocument();
});
