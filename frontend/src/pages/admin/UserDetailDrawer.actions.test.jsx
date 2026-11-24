import React from 'react';
import {render,screen} from '@testing-library/react';
import UserDetailDrawer from './UserDetailDrawer';
import {api} from '../../lib/api';

// FF-42-R001 H2: the drawer offers approve / reject / suspend / reactivate only when the user detail it reads says the
// reader may take them (`capabilities.users_write`, which follows the server's own gate). The answer comes with the
// record, so there is no moment the drawer shows or opens an action before it knows. An older server whose detail
// has no such field keeps the role rule.
let mockUser;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));

const PENDING={id:'applicant-1',full_name:'Pending applicant',role:'trainer',role_status:'pending_review',account_status:'active',created_at:'2026-11-01T10:00:00+00:00'};
const serve=(capabilities)=>api.get.mockResolvedValue({data:{user:PENDING,...(capabilities?{capabilities}:{})}});
const open=(props={})=>render(<UserDetailDrawer open userId='applicant-1' onClose={jest.fn()} onAction={jest.fn()} {...props}/>);

beforeEach(()=>{jest.clearAllMocks();mockUser={id:'operator',barn_id:'hq',role:'horse_owner',platform_role:'platform_admin'};});

test('a reader the detail says may not take the users actions sees request info but not approve or reject',async()=>{
  serve({users_write:false});
  open();
  expect(await screen.findByTestId('admin-user-action-request-info')).toBeInTheDocument();
  expect(screen.queryByTestId('admin-user-action-approve')).not.toBeInTheDocument();
  expect(screen.queryByTestId('admin-user-action-reject')).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);  // the answer rides on the detail: no second request
});

test('a reader the detail says may take them sees approve and reject',async()=>{
  serve({users_write:true});
  open();
  expect(await screen.findByTestId('admin-user-action-approve')).toBeInTheDocument();
  expect(screen.getByTestId('admin-user-action-reject')).toBeInTheDocument();
});

test('a link to an action the reader may not take does not open it',async()=>{
  serve({users_write:false});
  const onAction=jest.fn();
  open({initialAction:'approve',onAction});
  expect(await screen.findByTestId('admin-user-action-request-info')).toBeInTheDocument();
  expect(onAction).not.toHaveBeenCalled();
});

test('a link to an action the reader may take opens it',async()=>{
  serve({users_write:true});
  const onAction=jest.fn();
  open({initialAction:'approve',onAction});
  expect(await screen.findByTestId('admin-user-action-approve')).toBeInTheDocument();
  expect(onAction).toHaveBeenCalledWith('approve');
});

test('a detail without the capability keeps the role rule',async()=>{
  serve(null);
  open();
  expect(await screen.findByTestId('admin-user-action-approve')).toBeInTheDocument();
});
