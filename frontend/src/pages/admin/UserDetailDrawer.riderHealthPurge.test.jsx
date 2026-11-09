import React from 'react';
import {render,screen} from '@testing-library/react';
import UserDetailDrawer from './UserDetailDrawer';
import {api} from '../../lib/api';

// FF-48-R005 (lead, 9 Nov 2026; consent draft 7.3): when a deleted account's rider health data could not be removed
// and the automatic retries stopped, support sees it in the user drawer, in words, with what to do next.
let mockUser;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));

const DELETED={id:'gone-1',full_name:'Deleted account',role:'rider',role_status:'active',account_status:'deleted',created_at:'2026-10-01T10:00:00+00:00'};
const open=()=>render(<UserDetailDrawer open userId='gone-1' onClose={jest.fn()} onAction={jest.fn()}/>);

beforeEach(()=>{jest.clearAllMocks();mockUser={id:'support',barn_id:'hq',role:'horse_owner',platform_role:'support_admin'};});

test('a stopped purge is shown with the tries, the date it stopped and the next step',async()=>{
  api.get.mockResolvedValue({data:{user:{...DELETED,rider_health_purge_failed_at:'2026-11-09T12:00:00+00:00',rider_health_purge_attempts:5}}});
  open();
  const note=await screen.findByTestId('admin-user-rider-health-purge-failed');
  expect(note).toHaveTextContent('Rider health purge failed.');
  expect(note).toHaveTextContent('after 5 tries');
  expect(note).toHaveTextContent('Ask engineering to finish the deletion.');
  expect(note).toHaveAttribute('role','status');
  expect(note.className).toMatch(/text-equine-clay/);
});

test('an account without a stopped purge shows nothing about it',async()=>{
  api.get.mockResolvedValue({data:{user:{...DELETED,rider_health_purge_attempts:2}}});
  open();
  await screen.findByText('Deleted account');
  expect(screen.queryByTestId('admin-user-rider-health-purge-failed')).not.toBeInTheDocument();
});
