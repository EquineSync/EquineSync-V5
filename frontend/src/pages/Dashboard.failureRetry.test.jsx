import React from 'react';
import {render,screen,act,waitFor,fireEvent} from '@testing-library/react';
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

const defaults = path => ({data:path==='/onboarding/steps'?{steps:[]}:path==='/tasks'?{items:[]}: {}});
test('late previous-facility initial response is rejected after current facility renders',async()=>{
 let resolveOld;let summaries=0;
 api.get.mockImplementation(path=>path==='/dashboard/summary'
  ? (++summaries===1?new Promise(resolve=>{resolveOld=resolve;}):Promise.resolve({data:summary(93)}))
  :Promise.resolve(defaults(path)));
 const view=render(shell());await waitFor(()=>expect(summaries).toBe(1));
 mockBarn='facility-b';mockActor={...mockActor,barn_id:'facility-b'};view.rerender(shell());
 try {expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('93');}
 finally {await act(async()=>resolveOld({data:summary(85)}));}
 expect(screen.getByTestId('stat-wellness')).toHaveTextContent('93');
 expect(screen.getByTestId('stat-wellness')).not.toHaveTextContent('85');
 const configs=api.get.mock.calls.filter(([path])=>path==='/dashboard/summary').map(([,config])=>config);
 expect(configs).toEqual([{_expectedUser:'manager',_expectedBarn:'facility-a'},{_expectedUser:'manager',_expectedBarn:'facility-b'}]);
});
test('late previous-actor refresh cannot replace the new actors verified overview',async()=>{
 const view=render(shell());expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('85');
 let resolveRefresh;
 api.get.mockImplementation(path=>path==='/dashboard/summary'?new Promise(resolve=>{resolveRefresh=resolve;}):Promise.resolve(defaults(path)));
 fireEvent.click(screen.getByRole('button',{name:/Updated just now/}));
 await waitFor(()=>expect(typeof resolveRefresh).toBe('function'));
 mockActor={...mockActor,id:'another-manager'};
 api.get.mockImplementation(path=>Promise.resolve(path==='/dashboard/summary'?{data:summary(93)}:defaults(path)));
 view.rerender(shell());
 try {expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('93');}
 finally {await act(async()=>resolveRefresh({data:summary(72)}));}
 expect(screen.getByTestId('stat-wellness')).toHaveTextContent('93');
 expect(screen.getByTestId('stat-wellness')).not.toHaveTextContent('72');
});
test('same-context ordinary refresh still replaces the prior verified value',async()=>{
 render(shell());expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('85');
 api.get.mockImplementation(path=>Promise.resolve(path==='/dashboard/summary'?{data:summary(93)}:defaults(path)));
 fireEvent.click(screen.getByRole('button',{name:/Updated just now/}));
 await waitFor(()=>expect(screen.getByTestId('stat-wellness')).toHaveTextContent('93'));
});

test('failed current-facility summary after context reset is an error with retry rather than endless loading',async()=>{
 const view=render(shell());expect(await screen.findByTestId('stat-wellness')).toHaveTextContent('85');
 api.get.mockImplementation(path=>path==='/dashboard/summary'?Promise.reject(new Error('Synthetic temporary unavailable')):Promise.resolve(defaults(path)));
 mockBarn='facility-b';mockActor={...mockActor,barn_id:'facility-b'};
 await act(async()=>{view.rerender(shell());});
 expect(screen.queryByTestId('stat-wellness')?.textContent || '').not.toContain('85');
 expect(screen.queryByText(/Loading your barn/)).not.toBeInTheDocument();
 expect(screen.getByRole('button',{name:/retry|try again|refresh/i})).toBeEnabled();
});
