// Founder 14b; the lead's six conditions: barn management invites an owner record's owner, sees the link and undoes it.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()}}));
import {api} from '../lib/api';
import OwnerAccountLink from './OwnerAccountLink';
import OwnerInvitation from '../pages/OwnerInvitation';
jest.mock('./BarnSwitcher',()=>({activateBarnContext:jest.fn()}));
import {activateBarnContext} from './BarnSwitcher';

beforeEach(()=>{jest.clearAllMocks();api.post.mockResolvedValue({data:{}});});
const link=(over={})=>({data:{owner_record_id:'o1',linked_user_id:null,linked_name:null,linked_email:null,linked_at:null,invitation:null,other_links:[],...over}});

test('with the switch off (404) nothing is shown',async()=>{
  api.get.mockRejectedValue({response:{status:404}});
  const {container}=render(<OwnerAccountLink ownerId='o1'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test('an unlinked record offers the invitation, and a refusal says who can act',async()=>{
  api.get.mockResolvedValue(link());
  api.post.mockRejectedValueOnce({response:{data:{detail:{code:'owner_record_linked',message:'This owner record is already linked to an EquineSync account. Ada Admin at the barn can undo the link.'}}}});
  render(<OwnerAccountLink ownerId='o1'/>);
  fireEvent.click(await screen.findByTestId('owner-account-invite-o1'));
  expect(await screen.findByTestId('owner-account-error-o1')).toHaveTextContent('Ada Admin at the barn can undo the link.');
  expect(api.post).toHaveBeenCalledWith('/owners/o1/invitations');
});

test('a linked record names the account and can be undone',async()=>{
  api.get.mockResolvedValue(link({linked_user_id:'u1',linked_name:'Pat Owner',linked_email:'pat@example.com',linked_at:'2026-11-09'}));
  render(<OwnerAccountLink ownerId='o1'/>);
  expect(await screen.findByTestId('owner-account-linked-o1')).toHaveTextContent('Linked to Pat Owner (pat@example.com)');
  api.post.mockResolvedValueOnce({data:{message:'Link removed. Pat Owner no longer decides as this horse\'s owner, but stays a member of the barn. Ada Admin can remove them from the barn\'s members.'}});
  fireEvent.click(screen.getByTestId('owner-account-unlink-o1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/owners/o1/unlink'));
  expect(await screen.findByText(/stays a member of the barn\. Ada Admin can remove them/)).toBeInTheDocument();
});

test('a waiting invitation says where it went and when it expires',async()=>{
  api.get.mockResolvedValue(link({invitation:{id:'i1',email:'pat@example.com',expires_at:'2026-11-23T00:00:00Z'}}));
  render(<OwnerAccountLink ownerId='o1'/>);
  expect(await screen.findByTestId('owner-account-invited-o1')).toHaveTextContent('Invitation sent to pat@example.com');
  expect(screen.getByTestId('owner-account-invite-o1')).toHaveTextContent('Send a new invitation');
});

test('the owner accepts the invitation, and a refusal says why',async()=>{
  const {unmount}=render(<MemoryRouter initialEntries={['/owner-invitation?token=abc']}><OwnerInvitation/></MemoryRouter>);
  fireEvent.click(screen.getByTestId('owner-invitation-accept'));
  expect(await screen.findByTestId('owner-invitation-done')).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith('/owner-invitations/accept',{token:'abc'});
  unmount();
  api.post.mockRejectedValueOnce({response:{data:{detail:{message:'Sign in with the verified email address this invitation was sent to.'}}}});
  render(<MemoryRouter initialEntries={['/owner-invitation?token=abc']}><OwnerInvitation/></MemoryRouter>);
  fireEvent.click(screen.getByTestId('owner-invitation-accept'));
  expect(await screen.findByTestId('owner-invitation-error')).toHaveTextContent('Sign in with the verified email address');
});

test('an invitation whose email failed says so, and a link made another way offers nothing',async()=>{
  api.get.mockResolvedValue(link());
  api.post.mockResolvedValueOnce({data:{sent:'error'}});
  const {unmount}=render(<OwnerAccountLink ownerId='o1'/>);
  fireEvent.click(await screen.findByTestId('owner-account-invite-o1'));
  expect(await screen.findByText(/the email didn't send/)).toBeInTheDocument();
  unmount();
  api.get.mockResolvedValue(link({other_links:['u9']}));
  render(<OwnerAccountLink ownerId='o1'/>);
  expect(await screen.findByTestId('owner-account-elsewhere-o1')).toBeInTheDocument();
  expect(screen.queryByTestId('owner-account-invite-o1')).toBeNull();
});

test('an owner whose home is another barn is offered that barn',async()=>{
  api.post.mockResolvedValueOnce({data:{barn_id:'b2',barn_name:'Willow Barn',home_barn:false,linked:true}});
  render(<MemoryRouter initialEntries={['/owner-invitation?token=abc']}><OwnerInvitation/></MemoryRouter>);
  fireEvent.click(screen.getByTestId('owner-invitation-accept'));
  expect(await screen.findByTestId('owner-invitation-done')).toHaveTextContent('linked to your owner record at Willow Barn');
  fireEvent.click(screen.getByTestId('owner-invitation-open-barn'));
  expect(activateBarnContext).toHaveBeenCalledWith('b2','/my-horses');
});

// Reliability R1 (13 Nov 2026): a send whose outcome is unknown (the provider may have taken it) never tells the barn to
// send again; a send refused by the daily invitation limit says when sending can start again, in words.
test('an unknown send asks before a new invitation; a limit refusal names the time, not an object',async()=>{
  api.get.mockResolvedValue(link());
  api.post.mockResolvedValueOnce({data:{sent:'unknown'}});
  const {unmount}=render(<OwnerAccountLink ownerId='o1'/>);
  fireEvent.click(await screen.findByTestId('owner-account-invite-o1'));
  expect(await screen.findByText(/couldn't confirm the email went/)).toBeInTheDocument();
  expect(screen.queryByText(/didn't send/)).toBeNull();
  unmount();
  api.post.mockRejectedValueOnce({response:{status:429,headers:{'retry-after':'1800'},data:{detail:{
    code:'invitation_mail_limit',scope:'address',retry_after_seconds:1800,
    message:'This address has already been sent 3 invitation emails in the last 24 hours. You can send more later.'}}}});
  render(<OwnerAccountLink ownerId='o1'/>);
  fireEvent.click(await screen.findByTestId('owner-account-invite-o1'));
  expect(await screen.findByText(/^This address has already been sent 3 invitation emails in the last 24 hours\. You can send more after .+\.$/)).toBeInTheDocument();
  expect(screen.queryByText(/\[object Object\]/)).toBeNull();
});
