import React from 'react';
import {render,screen} from '@testing-library/react';
import UserDetailDrawer from './UserDetailDrawer';
import {api} from '../../lib/api';

// The server refuses to suspend a deleted account, because that would hide it from the removal of its data. A deleted
// account keeps role_status "active", so the drawer has to look at the account itself before it offers Suspend.
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));
const mockUser={id:'operator',barn_id:'hq',role:'horse_owner',platform_role:'super_admin'};

const serve=(account_status)=>api.get.mockResolvedValue({data:{capabilities:{users_write:true},
  user:{id:'person-1',full_name:'Person One',role:'horse_owner',role_status:'active',account_status,created_at:'2026-11-01T10:00:00+00:00'}}});
const open=(props={})=>render(<UserDetailDrawer open userId='person-1' onClose={jest.fn()} onAction={jest.fn()} {...props}/>);

beforeEach(()=>jest.clearAllMocks());

test.each(['deleted',' Deleted '])('a deleted account is not offered Suspend (%j)',async(status)=>{
  serve(status);
  open();
  expect(await screen.findByTestId('admin-user-actions')).toBeInTheDocument();
  expect(screen.queryByTestId('admin-user-action-suspend')).not.toBeInTheDocument();
  expect(screen.queryByTestId('admin-user-action-reactivate')).not.toBeInTheDocument();
});

test('a link to Suspend does not open it for a deleted account',async()=>{
  serve('deleted');
  const onAction=jest.fn();
  open({initialAction:'suspend',onAction});
  expect(await screen.findByTestId('admin-user-actions')).toBeInTheDocument();
  expect(onAction).not.toHaveBeenCalled();
});

test('an active account is still offered Suspend, and a link still opens it',async()=>{
  serve('active');
  const onAction=jest.fn();
  open({initialAction:'suspend',onAction});
  expect(await screen.findByTestId('admin-user-action-suspend')).toBeInTheDocument();
  expect(onAction).toHaveBeenCalledWith('suspend');
});
