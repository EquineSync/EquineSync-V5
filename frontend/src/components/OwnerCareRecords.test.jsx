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
const route=({checks:c,open:o,closed:cl})=>api.get.mockImplementation((path,config)=>{
  const v=path.includes('/daily-checks')?c:(config?.params?.status==='closed'?cl:o);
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
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(3));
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
