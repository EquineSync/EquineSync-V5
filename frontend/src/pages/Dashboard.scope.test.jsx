import React from 'react';
import {render,screen,act,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import Dashboard from './Dashboard';
import {api} from '../lib/api';
let mockActor;
let mockBarn;
jest.mock('../lib/api',()=>({api:{get:jest.fn()},activeBarn:{get:()=>mockBarn}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/useSubscriptionUsage',()=>({useSubscriptionUsage:()=>({eligible:false,usage:null})}));
jest.mock('../components/FounderWalkthrough',()=>({__esModule:true,default:()=>null,walkthroughSeen:()=>true}));
jest.mock('../components/FacilityReadinessPanel',()=>()=>null);
jest.mock('../components/dashboard/SetupConciergeCard',()=>()=>null);
const summary=score=>({total_horses:1,avg_wellness:score,wellness_summary:{status:'ready',total_horses:1,observed_horses:1,recorded_scores:1,unrecorded_scores:0,invalid_scores:0,roster_complete:true}});
const shell=()=> <MemoryRouter><Dashboard/></MemoryRouter>;
beforeEach(()=>{jest.clearAllMocks();mockBarn='facility-a';mockActor={id:'manager',role:'barn_manager',barn_id:'facility-a',full_name:'Synthetic Manager'};api.get.mockImplementation(async path=>({data:path==='/dashboard/summary'?summary(85):path==='/onboarding/steps'?{steps:[]}:path==='/tasks'?{items:[]}: {}}));});
test('mounted forced facility-context update hides the prior verified wellness immediately',async()=>{
 const view=render(shell());expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('85');
 mockBarn='facility-b';mockActor={...mockActor,barn_id:'facility-b'};view.rerender(shell());
 expect(screen.queryByTestId('stat-wellness')?.textContent || '').not.toContain('85');
});
test('mounted forced actor replacement hides the prior verified wellness immediately',async()=>{
 const view=render(shell());expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('85');
 mockActor={...mockActor,id:'another-manager',full_name:'Another Manager'};view.rerender(shell());
 expect(screen.queryByTestId('stat-wellness')?.textContent || '').not.toContain('85');
});
