// Founder, 31 Oct 2026 15:21Z: owners see the barn's daily checks and alerts on their horse, as recorded.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import OwnerCareRecords from './OwnerCareRecords';

const checks={items:[{id:'c1',check_type:'water',status:'needs_attention',checked_at:'2026-10-31T08:00:00Z',notes:'PRIVATE note',payload:{x:'PRIVATE'}}]};
const alerts={items:[{id:'a1',alert_type:'feed_refusal',severity:'urgent',status:'closed',first_seen_at:'2026-10-30T08:00:00Z',closed_at:'2026-10-30T18:00:00Z',resolution_note:'PRIVATE resolution'}]};
const byPath=(map)=>api.get.mockImplementation(path=>{const hit=Object.keys(map).find(k=>path.includes(k));const v=map[hit];return v instanceof Error?Promise.reject(v):Promise.resolve({data:v});});
const err=(status)=>Object.assign(new Error('x'),{response:{status}});
beforeEach(()=>jest.clearAllMocks());

test('daily checks and alerts show as recorded, never their notes',async()=>{
  byPath({'/daily-checks':checks,'/alerts':alerts});
  const {container}=render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByTestId('owner-daily-check-c1')).toHaveTextContent('Water check');
  expect(screen.getByTestId('owner-daily-check-c1')).toHaveTextContent('Needs attention');
  const alert=await screen.findByTestId('owner-alert-a1');
  expect(alert).toHaveTextContent('feed refusal');expect(alert).toHaveTextContent('Urgent');expect(alert).toHaveTextContent('Closed');
  expect(container.textContent).not.toMatch(/PRIVATE/);
});

test('nothing recorded says so',async()=>{
  byPath({'/daily-checks':{items:[]},'/alerts':{items:[]}});
  render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByText('No daily checks are recorded for this horse yet.')).toBeInTheDocument();
  expect(screen.getByText('No alerts are recorded for this horse.')).toBeInTheDocument();
});

test('a list the server does not offer is left out; a failed read says so and can be retried',async()=>{
  byPath({'/daily-checks':err(403),'/alerts':err(500)});
  render(<OwnerCareRecords horseId='h1'/>);
  expect(await screen.findByText('Alerts could not be loaded. They are not shown, not missing.')).toBeInTheDocument();
  expect(screen.queryByTestId('owner-daily-checks')).toBeNull();
  byPath({'/daily-checks':err(403),'/alerts':alerts});
  fireEvent.click(screen.getByRole('button',{name:'Try again'}));
  await waitFor(()=>expect(screen.getByTestId('owner-alert-a1')).toBeInTheDocument());
});
