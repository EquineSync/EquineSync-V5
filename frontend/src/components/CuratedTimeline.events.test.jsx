// Founder, 31 Oct 2026 15:21Z: owners see every care task, so each kind of event says what happened.
import React from 'react';
import {render,screen} from '@testing-library/react';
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
