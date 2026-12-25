// Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): an owner who is a minor joins the record's barn only once
// a parent or guardian agrees. The barn reads that the invitation is waiting, or that it was declined, never who answered.
import React from 'react';
import {fireEvent,render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()}}));
import {api,fmtDate} from '../lib/api';
import OwnerAccountLink from './OwnerAccountLink';
import OwnerInvitation from '../pages/OwnerInvitation';
jest.mock('./BarnSwitcher',()=>({activateBarnContext:jest.fn()}));

beforeEach(()=>{jest.clearAllMocks();api.post.mockResolvedValue({data:{}});});
const link=(over={})=>({data:{owner_record_id:'o1',linked_user_id:null,linked_name:null,linked_email:null,linked_at:null,invitation:null,other_links:[],...over}});

test('an invitation waiting for the owner\'s guardian says so, with its expiry',async()=>{
  api.get.mockResolvedValue(link({invitation:{id:'i1',email:'pat@example.com',expires_at:'2026-12-31T00:00:00Z',awaiting_guardian:true}}));
  render(<OwnerAccountLink ownerId='o1'/>);
  const line=await screen.findByTestId('owner-account-invited-o1');
  expect(line).toHaveTextContent(`Invitation sent to pat@example.com; it's waiting for the owner's parent or guardian to agree. It expires ${fmtDate('2026-12-31T00:00:00Z')}.`);
  expect(screen.getByTestId('owner-account-awaiting-guardian-o1')).toBeInTheDocument();
});

test('a declined invitation is said plainly, and a new one can be sent',async()=>{
  api.get.mockResolvedValue(link({invitation_declined_at:'2026-12-24T12:00:00+00:00'}));
  render(<OwnerAccountLink ownerId='o1'/>);
  expect(await screen.findByTestId('owner-account-declined-o1'))
    .toHaveTextContent(`Not linked to an EquineSync account. The last invitation was declined on ${fmtDate('2026-12-24T12:00:00+00:00')}.`);
  expect(screen.getByTestId('owner-account-invite-o1')).toBeInTheDocument();
});

test('the owner\'s accept that waits shows the wait instead of a refusal',async()=>{
  const words="We've asked your parent or guardian to agree before you join Willow Barn. You'll join as soon as one of them agrees.";
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'awaiting_guardian',message:words}}}});
  render(<MemoryRouter initialEntries={['/owner-invitation?token=abc']}><OwnerInvitation/></MemoryRouter>);
  fireEvent.click(screen.getByTestId('owner-invitation-accept'));
  expect(await screen.findByTestId('owner-invitation-awaiting-guardian')).toHaveTextContent(words);
  expect(screen.queryByTestId('owner-invitation-accept')).toBeNull();
  expect(screen.queryByTestId('owner-invitation-error')).toBeNull();
});
