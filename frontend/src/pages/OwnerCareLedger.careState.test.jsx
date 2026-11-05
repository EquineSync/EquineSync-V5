// FF-11-R006 (founder, 31 Oct 2026 15:21Z): the banner says what is open and when care was last recorded,
// never a conclusion from what is missing. An older summary without care_state keeps today's copy.
import React from 'react';
import {render,screen} from '@testing-library/react';
import {MemoryRouter,Routes,Route} from 'react-router-dom';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
jest.mock('../components/LeaseeGrantsPanel',()=>()=>null);
jest.mock('../components/HorseLedgerAccessPanel',()=>()=>null);
jest.mock('../components/HorseDocumentsSection',()=>()=>null);
jest.mock('../components/EmergencyVetAuthorizationCard',()=>()=>null);
jest.mock('../components/StallRestPanel',()=>()=>null);
jest.mock('../components/CarePlanChangesPanel',()=>()=>null);
jest.mock('../components/ProviderDocumentsList',()=>()=>null);
import {api} from '../lib/api';
import OwnerCareLedger from './OwnerCareLedger';
const base={horse_id:'horse-b',care_status:'all_clear',summary_cards:[],visible_sections:{identity:{name:'Second horse'}},training_summary:{},recent_owner_requests:[]};
const mount=()=>render(<MemoryRouter initialEntries={['/owner/horses/horse-b']}><Routes><Route path='/owner/horses/:horseId' element={<OwnerCareLedger/>}/></Routes></MemoryRouter>);
const withSummary=(summary)=>api.get.mockImplementation(path=>Promise.resolve({data:path.includes('/timeline?')?{items:[]}:summary}));
beforeEach(()=>jest.clearAllMocks());

test('nothing open says so with the last record, and is not a health statement',async()=>{
  withSummary({...base,care_state:{state:'nothing_open',last_recorded_at:'2026-11-09T08:00:00+00:00'}});
  mount();
  const banner=await screen.findByTestId('owner-care-status');
  expect(banner).toHaveAttribute('data-state','nothing_open');
  expect(banner).toHaveTextContent('No open alerts or requests are recorded. The most recent care record is from Nov 9');
  expect(banner).toHaveTextContent("This is not a statement about this horse's health.");
});

test('nothing recorded at all says that, not that all is well',async()=>{
  withSummary({...base,care_state:{state:'nothing_open',last_recorded_at:null}});
  mount();
  expect(await screen.findByTestId('owner-care-status')).toHaveTextContent('No care has been recorded for this horse yet.');
});

test('an open alert or request is named',async()=>{
  withSummary({...base,care_status:'barn_reviewing',care_state:{state:'alerts_open',last_recorded_at:null}});
  mount();
  expect(await screen.findByTestId('owner-care-status')).toHaveTextContent('The barn team is reviewing an open alert for this horse.');
});

test('an older summary without care_state keeps the existing copy',async()=>{
  withSummary(base);
  mount();
  expect(await screen.findByTestId('owner-care-status')).toHaveTextContent('Review current instructions and recorded care activity below.');
});
