import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter,useNavigate} from 'react-router-dom';
import AdminUsers from './AdminUsers';
import AdminFacilities from './AdminFacilities';
import AdminSupport from './AdminSupport';
import UserDetailDrawer from './UserDetailDrawer';
import {api} from '../../lib/api';
let mockUser;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>null},fmtDate:v=>v||'—',parseDate:v=>new Date(v)}));
jest.mock('./AdminFacilityDrawer',()=>()=>null);
jest.mock('./AdminSupportDrawer',()=>()=>null);
jest.mock('../../components/OperationalProofPanel',()=>()=>null);
jest.mock('./ConfirmActionModal',()=>props=>props.open?<div data-testid='confirmation-review' data-subject={props.subjectId}>{props.title}<button onClick={props.onConfirm}>Acknowledge saved action</button></div>:null);
let requests;
beforeEach(()=>{jest.clearAllMocks();mockUser={id:'admin',barn_id:'own',role:'barn_owner',platform_role:'super_admin'};requests=[];api.get.mockImplementation((url,config)=>new Promise((resolve,reject)=>requests.push({url,config,resolve,reject})));});
const pages=[['users',AdminUsers],['facilities',AdminFacilities],['support',AdminSupport]];
const record=(id,name)=>({id,admin_ref:'st_'+id,full_name:name,name,subject:name,email:id+'@example.invalid',usage:{horses_used:1,users_used:1}});
const list=(id,name)=>({data:{items:[record(id,name)],total:1,next_cursor:null}});
const wrapper=(Page,path='/admin')=><MemoryRouter initialEntries={[path]}><Page/></MemoryRouter>;

describe.each(pages)('%s parent context', (kind,Page)=>{
 test.each(['id','barn_id','role','platform_role'])('removes old data immediately and ignores delayed replies after %s changes',async field=>{
  const view=render(wrapper(Page));await waitFor(()=>expect(requests).toHaveLength(1));
  await act(async()=>requests[0].resolve(list('old','Old confidential record')));await screen.findByText('Old confidential record');
  fireEvent.change(screen.getByTestId(`admin-${kind}-search`),{target:{value:'pending-old-search'}});await waitFor(()=>expect(requests).toHaveLength(2));
  mockUser={...mockUser,[field]:field==='platform_role'?'read_only_auditor':field==='role'?'trainer':'new-'+field};view.rerender(wrapper(Page));
  expect(screen.queryByText('Old confidential record')).not.toBeInTheDocument();
  await waitFor(()=>expect(requests).toHaveLength(3));
  expect(requests[2].config).toEqual({_expectedUser:mockUser.id,_expectedBarn:mockUser.barn_id});
  await act(async()=>requests[2].resolve(list('new','New context record')));await screen.findByText('New context record');
  await act(async()=>requests[1].resolve(list('late','Former context reply')));
  expect(screen.queryByText('Former context reply')).not.toBeInTheDocument();expect(screen.getByText('New context record')).toBeInTheDocument();
 });
});

test.each(['success','error'])('newer user search wins over older delayed %s',async outcome=>{
 render(wrapper(AdminUsers));await waitFor(()=>expect(requests).toHaveLength(1));await act(async()=>requests[0].resolve({data:{items:[],total:0,next_cursor:null}}));
 fireEvent.change(screen.getByTestId('admin-users-search'),{target:{value:'older'}});await waitFor(()=>expect(requests).toHaveLength(2));
 fireEvent.change(screen.getByTestId('admin-users-search'),{target:{value:'newer'}});await waitFor(()=>expect(requests).toHaveLength(3));
 await act(async()=>requests[2].resolve(list('new','Newest match')));await screen.findByText('Newest match');
 await act(async()=>outcome==='success'?requests[1].resolve(list('old','Obsolete match')):requests[1].reject(new Error('Obsolete failure')));
 expect(screen.queryByText('Obsolete match')).not.toBeInTheDocument();expect(screen.queryByTestId('admin-users-error')).not.toBeInTheDocument();expect(screen.getByText('Newest match')).toBeInTheDocument();
});

test.each(['actor','target','platform_role'])('detail drops former record and rejects late reply after %s changes',async change=>{
 let target='target-a';const props=()=>({open:true,userId:target,actor:mockUser,onClose:jest.fn(),onAction:jest.fn()});
 const view=render(<UserDetailDrawer {...props()}/>);await waitFor(()=>expect(requests).toHaveLength(1));
 if(change==='target')target='target-b';else mockUser={...mockUser,[change==='actor'?'id':'platform_role']:change==='actor'?'other-admin':'read_only_auditor'};
 view.rerender(<UserDetailDrawer {...props()}/>);await waitFor(()=>expect(requests).toHaveLength(2));
 await act(async()=>requests[1].resolve({data:{user:{id:target,full_name:'Current user',role_status:'active'}}}));await screen.findByText('Current user');
 await act(async()=>requests[0].resolve({data:{user:{id:'target-a',full_name:'Private old user',role_status:'active'}}}));
 expect(screen.queryByText('Private old user')).not.toBeInTheDocument();expect(screen.getByText('Current user')).toBeInTheDocument();
 if(change==='platform_role')expect(screen.queryByTestId('admin-user-actions')).not.toBeInTheDocument();
});

test.each([['super_admin',true],['read_only_auditor',false]])('private action link for %s opens only authorized fresh review, never executes',async (role,allowed)=>{
 mockUser={...mockUser,platform_role:role};render(wrapper(AdminUsers,'/admin/users?user=target&action=reject'));
 await waitFor(()=>expect(requests).toHaveLength(2));const detail=requests.find(r=>r.url==='/admin/portal/users/target');expect(detail).toBeDefined();
 expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();
 await act(async()=>detail.resolve({data:{user:{id:'target',role_status:'pending_review',full_name:'Requested target'}}}));
 if(allowed)await screen.findByTestId('confirmation-review');else expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();
 expect(api.post).not.toHaveBeenCalled();
});

test('same-page private draft navigation clears the prior target before opening new authorized review',async()=>{
 function Page(){const navigate=useNavigate();return <><button onClick={()=>navigate('/admin/users?user=second&action=reject')}>Open second draft</button><AdminUsers/></>;}
 render(wrapper(Page,'/admin/users?user=first&action=reject'));await waitFor(()=>expect(requests).toHaveLength(2));
 await act(async()=>requests.find(r=>r.url==='/admin/portal/users/first').resolve({data:{user:{id:'first',role_status:'pending_review',full_name:'First target'}}}));
 expect(await screen.findByTestId('confirmation-review')).toHaveAttribute('data-subject','first');
 fireEvent.click(screen.getByText('Open second draft'));
 expect(screen.queryByText('First target')).not.toBeInTheDocument();expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();
 await waitFor(()=>expect(requests.some(r=>r.url==='/admin/portal/users/second')).toBe(true));
 await act(async()=>requests.find(r=>r.url==='/admin/portal/users/second').resolve({data:{user:{id:'second',role_status:'pending_review',full_name:'Second target'}}}));
 expect(await screen.findByTestId('confirmation-review')).toHaveAttribute('data-subject','second');expect(api.post).not.toHaveBeenCalled();
});

test('request-info query intent is consumed before acknowledged refresh even while target remains pending',async()=>{
 render(wrapper(AdminUsers,'/admin/users?user=target&action=request-info'));await waitFor(()=>expect(requests).toHaveLength(2));
 await act(async()=>{
  requests.find(r=>r.url.includes('/users?')).resolve(list('target','Target row'));
  requests.find(r=>r.url==='/admin/portal/users/target').resolve({data:{user:{id:'target',role_status:'pending_review',full_name:'Target detail'}}});
 });
 expect(await screen.findByTestId('confirmation-review')).toHaveTextContent('Request more info');
 fireEvent.click(screen.getByText('Acknowledge saved action'));
 await waitFor(()=>expect(requests).toHaveLength(3));expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();
 await act(async()=>requests[2].resolve(list('target','Target row')));
 await waitFor(()=>expect(requests).toHaveLength(4));
 await act(async()=>requests[3].resolve({data:{user:{id:'target',role_status:'pending_review',full_name:'Refreshed target'}}}));
 await screen.findByText('Refreshed target');expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});

test('a manually selected row never inherits an unconsumed action query for another user',async()=>{
 render(wrapper(AdminUsers,'/admin/users?user=first&action=request-info'));await waitFor(()=>expect(requests).toHaveLength(2));
 await act(async()=>{
  requests.find(r=>r.url.includes('/users?')).resolve({data:{items:[record('first','First row'),record('second','Second row')],total:2,next_cursor:null}});
  requests.find(r=>r.url==='/admin/portal/users/first').resolve({data:{user:{id:'first',role_status:'active',full_name:'First detail'}}});
 });
 await screen.findByText('First detail');expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();
 fireEvent.click(screen.getByTestId('admin-users-row-second'));await waitFor(()=>expect(requests).toHaveLength(3));
 await act(async()=>requests[2].resolve({data:{user:{id:'second',role_status:'pending_review',full_name:'Second detail'}}}));
 await screen.findByText('Second detail');expect(screen.queryByTestId('confirmation-review')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
