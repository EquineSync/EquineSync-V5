// Owner transparency T4: "Show notes" on the owner timeline where the server offers them.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'linked',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import CuratedTimeline from './CuratedTimeline';
const ev=(id,snap,extra={})=>({id,subject_horse_ids:['horse'],event_type:'task.completed',category:'turnout_out',occurred_at:'2026-11-02T12:00:00Z',payload_snapshot:snap,...extra});
beforeEach(()=>jest.clearAllMocks());

test('no control when the server offers no notes',async()=>{
  api.get.mockResolvedValue({data:{items:[ev('a',{title:null})],notes_available:false}});
  render(<CuratedTimeline horseId='horse'/>);
  await screen.findByTestId('curated-timeline');
  expect(screen.queryByTestId('timeline-show-notes')).toBeNull();
});

test('Show notes asks for them; a released note shows, an older one says it is under review',async()=>{
  api.get.mockImplementation((url)=>Promise.resolve({data:url.includes('notes=1')
    ?{notes_available:true,items:[ev('a',{title:'Out with the grey',notes:'Rugged, went out happily'}),ev('b',{title:null},{notes_state:'under_review'})]}
    :{notes_available:true,items:[ev('a',{title:null}),ev('b',{title:null})]}}));
  render(<CuratedTimeline horseId='horse'/>);
  const toggle=await screen.findByTestId('timeline-show-notes');
  expect(screen.queryByText('Rugged, went out happily')).toBeNull();
  fireEvent.click(toggle);
  expect(await screen.findByText('Rugged, went out happily')).toBeInTheDocument();
  expect(screen.getByText('An older note the barn is reviewing')).toBeInTheDocument();
  expect(api.get).toHaveBeenLastCalledWith(expect.stringContaining('&notes=1'),expect.anything());
  fireEvent.click(screen.getByTestId('timeline-show-notes'));
  await waitFor(()=>expect(screen.queryByText('Rugged, went out happily')).toBeNull());
});
