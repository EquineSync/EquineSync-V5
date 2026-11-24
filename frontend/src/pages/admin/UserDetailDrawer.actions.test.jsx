import React from 'react';
import {render,screen,waitFor} from '@testing-library/react';
import UserDetailDrawer from './UserDetailDrawer';
import {api} from '../../lib/api';

// FF-42-R001 H2: the drawer offers approve / reject / suspend / reactivate only when the server's /me says the
// signed-in role may take them (`capabilities.users_write`), so with IDENTITY_FEATURES=platform_role_matrix on a
// platform admin sees no button the server refuses. An older /me without the field keeps the role rule.
let mockUser;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));

const PENDING={id:'applicant-1',full_name:'Pending applicant',role:'trainer',role_status:'pending_review',account_status:'active',created_at:'2026-11-01T10:00:00+00:00'};
const serve=(capabilities)=>api.get.mockImplementation(url=>Promise.resolve({data:url==='/admin/portal/me'?{capabilities}:{user:PENDING}}));
const open=()=>render(<UserDetailDrawer open userId='applicant-1' onClose={jest.fn()} onAction={jest.fn()}/>);

beforeEach(()=>{jest.clearAllMocks();mockUser={id:'operator',barn_id:'hq',role:'horse_owner',platform_role:'platform_admin'};});

test('a role /me says may not take the users actions sees request info but not approve or reject',async()=>{
  serve({users_write:false});
  open();
  expect(await screen.findByTestId('admin-user-action-request-info')).toBeInTheDocument();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/admin/portal/me',expect.anything()));
  await waitFor(()=>expect(screen.queryByTestId('admin-user-action-approve')).not.toBeInTheDocument());
  expect(screen.queryByTestId('admin-user-action-reject')).not.toBeInTheDocument();
});

test('a role /me says may take them sees approve and reject',async()=>{
  serve({users_write:true});
  open();
  expect(await screen.findByTestId('admin-user-action-approve')).toBeInTheDocument();
  expect(screen.getByTestId('admin-user-action-reject')).toBeInTheDocument();
});

test('a /me without the capability keeps the role rule',async()=>{
  serve({});
  open();
  expect(await screen.findByTestId('admin-user-action-approve')).toBeInTheDocument();
});
