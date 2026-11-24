import React from 'react';
import {render,screen} from '@testing-library/react';
import AdminFacilityDrawer from './AdminFacilityDrawer';
import {api} from '../../lib/api';

// FF-42-R001 H2: Disable and Re-enable follow `capabilities.facilities_status_write`, the edit keeps
// `capabilities.facilities_write`; with IDENTITY_FEATURES=platform_role_matrix on, a platform admin may still edit a
// facility but not disable it, and the drawer offers neither button the server refuses. An older /me without the
// status field keeps the write capability's answer.
let mockUser;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn(),patch:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));

const BARN={id:'barn-1',name:'Hillside',status:'active',created_at:'2026-10-01T10:00:00+00:00'};
const serve=(capabilities,barn=BARN)=>api.get.mockImplementation(url=>Promise.resolve({data:url==='/admin/portal/me'?{capabilities}:{barn,usage:{}}}));
const open=()=>render(<AdminFacilityDrawer open barnId='barn-1' onClose={jest.fn()} onChanged={jest.fn()}/>);

beforeEach(()=>{jest.clearAllMocks();mockUser={id:'operator',barn_id:'hq',role:'horse_owner',platform_role:'platform_admin'};});

test('an editor who may not change the status sees Edit and the status, but not Disable',async()=>{
  serve({facilities_write:true,facilities_status_write:false});
  open();
  expect(await screen.findByTestId('facility-edit-btn')).toBeInTheDocument();
  expect(screen.getByTestId('facility-status-banner')).toHaveTextContent('This facility is active.');
  expect(screen.queryByTestId('facility-disable-btn')).not.toBeInTheDocument();
  expect(screen.queryByTestId('facility-reenable-btn')).not.toBeInTheDocument();
});

test('a reader who may do neither sees no Edit, status or Disable',async()=>{
  serve({facilities_write:false,facilities_status_write:false});
  open();
  expect(await screen.findByTestId('admin-facility-drawer-profile')).toBeInTheDocument();
  expect(screen.queryByTestId('facility-edit-btn')).not.toBeInTheDocument();
  expect(screen.queryByTestId('facility-status-banner')).not.toBeInTheDocument();
});

test('a role who may change the status sees Disable',async()=>{
  serve({facilities_write:true,facilities_status_write:true});
  open();
  expect(await screen.findByTestId('facility-disable-btn')).toBeInTheDocument();
});

test('a /me without the status field keeps the write capability',async()=>{
  serve({facilities_write:true},{...BARN,status:'disabled'});
  open();
  expect(await screen.findByTestId('facility-reenable-btn')).toBeInTheDocument();
});
