// Founder C66 (b): the dashboard's setup area shows management the horses still without an owner.
import React from 'react';
import {render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import Dashboard from './Dashboard';
import {api} from '../lib/api';
jest.mock('../lib/api',()=>({api:{get:jest.fn()},activeBarn:{get:()=>'facility-a'}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'manager',role:'barn_manager',barn_id:'facility-a',full_name:'Synthetic Manager'}})}));
jest.mock('../lib/useSubscriptionUsage',()=>({useSubscriptionUsage:()=>({eligible:false,usage:null})}));
jest.mock('../components/FounderWalkthrough',()=>({__esModule:true,default:()=>null,walkthroughSeen:()=>true}));
jest.mock('../components/FacilityReadinessPanel',()=>()=>null);
jest.mock('../components/dashboard/SetupConciergeCard',()=>()=>null);
const respond=progress=>api.get.mockImplementation(async path=>({data:path==='/onboarding/progress'?progress:path==='/onboarding/steps'?{steps:[]}:path==='/tasks'?{items:[]}:{}}));
test('horses with no owner are listed with a link to each, until an owner is set',async()=>{
 respond({completed:true,steps:{},owner_needed:[{horse_id:'h-1',name:'Juniper'}]});
 render(<MemoryRouter><Dashboard/></MemoryRouter>);
 const card=await screen.findByTestId('dashboard-owner-needed');
 expect(card).toHaveTextContent('1 horse has no owner yet');
 expect(screen.getByRole('link',{name:'Juniper'})).toHaveAttribute('href','/horses/h-1');
});
test('nothing is shown when every horse has an owner',async()=>{
 respond({completed:true,steps:{},owner_needed:[]});
 render(<MemoryRouter><Dashboard/></MemoryRouter>);
 await screen.findAllByText(/Synthetic Manager|Good/);
 expect(screen.queryByTestId('dashboard-owner-needed')).not.toBeInTheDocument();
});
