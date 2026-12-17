import React from 'react';
import {render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import Dashboard from './Dashboard';
import {api} from '../lib/api';
// The lead's ruling (14 Nov 2026): /dashboard/summary returns null for every barn-wide figure the barn's visibility
// policy withholds from a non-staff role. Only staff screens mount this page, but it must still render such a body.
let mockActor;
jest.mock('../lib/api',()=>({api:{get:jest.fn()},activeBarn:{get:()=>'facility-a'}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/useSubscriptionUsage',()=>({useSubscriptionUsage:()=>({eligible:false,usage:null})}));
jest.mock('../components/FounderWalkthrough',()=>({__esModule:true,default:()=>null,walkthroughSeen:()=>true}));
jest.mock('../components/FacilityReadinessPanel',()=>()=>null);
jest.mock('../components/dashboard/SetupConciergeCard',()=>()=>null);
const withheld={total_horses:null,feed_pending:null,feed_today_total:null,meds_due:null,meds_missed:null,stall_rest:null,
  active_injuries:null,billing_summary:{status:'not_authorized',currency:'USD',outstanding_cents:0,outstanding_invoice_count:0,
  overdue_cents:0,overdue_invoice_count:0,review_required_count:0},overdue_invoices:0,overdue_amount:0,
  pending_service_requests:null,open_incidents:null,lessons_today:null,avg_wellness:null,wellness_summary:null,
  visibility:{scope:'owner_safe',policy:'siloed',total_horses:false},_source:'engine'};
beforeEach(()=>{jest.clearAllMocks();mockActor={id:'owner',role:'horse_owner',barn_id:'facility-a',full_name:'Synthetic Owner'};
  api.get.mockImplementation(async path=>({data:path==='/dashboard/summary'?withheld:path==='/onboarding/steps'?{steps:[]}:path==='/tasks'?{items:[]}:{}}));});
test('a summary with every barn-wide figure withheld renders, with no horse count shown',async()=>{
  render(<MemoryRouter><Dashboard/></MemoryRouter>);
  expect(await screen.findByTestId('stat-horses')).toHaveTextContent('—');
  expect(screen.queryByTestId('dashboard-summary-error')).toBeNull();
});
