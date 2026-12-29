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

test('the tap keeps the list and the button in place while notes load, and a failure can turn them off',async()=>{
  let fail=false;
  api.get.mockImplementation((url)=>fail&&url.includes('notes=1')?Promise.reject(new Error('down')):Promise.resolve({data:{notes_available:true,items:[ev('a',{title:null})]}}));
  render(<CuratedTimeline horseId='horse'/>);
  const toggle=await screen.findByTestId('timeline-show-notes');
  toggle.focus();
  fireEvent.click(toggle);
  expect(screen.getByTestId('timeline-show-notes')).toBe(toggle);  // not replaced by "Gathering recent care…"
  expect(document.activeElement).toBe(toggle);
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
  fail=true;
  fireEvent.click(screen.getByTestId('timeline-show-notes'));  // hide
  fireEvent.click(screen.getByTestId('timeline-show-notes'));  // show again: this load fails
  fireEvent.click(await screen.findByTestId('timeline-hide-notes-after-failure'));
  expect(await screen.findByTestId('timeline-show-notes')).toHaveTextContent('Show notes');
});

// G-067: a task shared with another family's horse. The server sends that there is a note, never what it says.
const SHARED='The barn recorded a note on a task shared with other horses. Ask the barn about it.';
test('a task shared with another family\'s horse says there is a note, with Show notes or without',async()=>{
  api.get.mockImplementation((url)=>Promise.resolve({data:{notes_available:true,
    items:[ev('a',{title:null},{notes_state:'shared_task'}),ev('b',{title:'Out with the grey'})]}}));
  render(<CuratedTimeline horseId='horse'/>);
  expect(await screen.findByText(SHARED)).toBeInTheDocument();
  fireEvent.click(screen.getByTestId('timeline-show-notes'));
  await waitFor(()=>expect(api.get).toHaveBeenLastCalledWith(expect.stringContaining('&notes=1'),expect.anything()));
  expect(await screen.findByText(SHARED)).toBeInTheDocument();
  expect(screen.getAllByText(SHARED)).toHaveLength(1);
});
