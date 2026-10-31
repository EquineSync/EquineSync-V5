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
const summary={horse_id:'horse-b',care_status:'all_clear',summary_cards:[],visible_sections:{identity:{name:'Second horse'}},training_summary:{},recent_owner_requests:[]};
const mount=(purpose=null)=>render(<MemoryRouter initialEntries={['/owner/horses/horse-b?from=care']}><Routes><Route path='/owner/horses/:horseId' element={<OwnerCareLedger purpose={purpose}/>}/></Routes></MemoryRouter>);
beforeEach(()=>{jest.clearAllMocks();api.get.mockImplementation(path=>Promise.resolve({data:path.includes('/timeline?')?{items:[{id:'feed-event',category:'feed',occurred_at:'2026-10-19T12:24:47Z',subject_horse_ids:['horse-b'],payload_snapshot:{title:'Second horse morning feed',outcome:'done'}}]}:summary}));});
test('selected full Daily Care exposes the exact horse timeline in its current context',async()=>{
 mount();await screen.findByTestId('owner-care-ledger');
 expect(screen.getByRole('link',{name:'View recent care activity'})).toHaveAttribute('href','/owner/horses/horse-b?from=care#care-history');
 expect(await screen.findByText('Second horse morning feed completed')).toBeInTheDocument();
 expect(api.get).toHaveBeenCalledWith('/horses/horse-b/timeline?owner_view=true&limit=40',expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'}));
 expect(api.post).not.toHaveBeenCalled();
});
test('denied owner summary never opens another owner history endpoint',async()=>{
 api.get.mockRejectedValue({response:{status:404}});mount();await screen.findByRole('alert');
 expect(api.get.mock.calls.some(([path])=>path.includes('/timeline?'))).toBe(false);
 expect(api.get.mock.calls.some(([path])=>path.includes('/daily-checks')||path.includes('/alerts'))).toBe(false);
 expect(screen.queryByText('Second horse morning feed completed')).not.toBeInTheDocument();
});
test('M03 purpose-only content stays distinct and retains selected full care link',async()=>{
 mount('training');await screen.findByTestId('owner-purpose-training');
 expect(api.get.mock.calls.some(([path])=>path.includes('/timeline?'))).toBe(false);
 expect(screen.getByRole('link',{name:'View full horse care'})).toHaveAttribute('href','/owner/horses/horse-b?from=training');
});
