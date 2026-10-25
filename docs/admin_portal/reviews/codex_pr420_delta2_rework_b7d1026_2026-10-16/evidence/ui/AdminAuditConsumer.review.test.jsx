import React, { useState } from 'react';
import {act,render,screen,fireEvent,waitFor} from '@testing-library/react';
import { Toaster, toast } from 'sonner';
import ConfirmActionModal from './ConfirmActionModal';
import useProtectedDraft from '../../hooks/useProtectedDraft';
import {api} from '../../lib/api';
let mockUser, body;
jest.mock('../../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../../lib/api',()=>({activeBarn:{get:()=>null},api:{get:jest.fn(),post:jest.fn()}}));
jest.mock('../../hooks/useProtectedDraft',()=>({__esModule:true,default:jest.fn()}));
function Consumer() {
 const [open,setOpen]=useState(true);
 return <><Toaster position="top-right" theme="dark"/><ConfirmActionModal open={open} subjectId="target-a" action="suspend" title="Suspend account" confirmLabel="Suspend" onConfirm={()=>setOpen(false)} onCancel={()=>setOpen(false)}/></>;
}
beforeEach(()=>{
 jest.clearAllMocks();body=null;mockUser={id:'admin',barn_id:'own',platform_role:'super_admin'};
 window.matchMedia=window.matchMedia||(()=>({matches:false,addEventListener:()=>{},removeEventListener:()=>{},addListener:()=>{},removeListener:()=>{}}));
 useProtectedDraft.mockImplementation(()=>({ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:f=>f()}));
 api.get.mockImplementation(url=>Promise.resolve({data:url.includes('/editor-sources/')?{source_version:'source'}:{state:'completed',adapter:'admin_user_action_editor',action:'suspend',request_id:body.request_id,result:{id:'target-a',ok:true,audit_action_id:'unknown-recovered-action',audit_outcome_recorded:null}}}));
 api.post.mockImplementation((url,b)=>{body=b;return Promise.reject(new Error('synthetic transport loss'));});
});
afterEach(()=>toast.dismiss());
test('actual account action modal displays unknown-audit warning via global Toaster after receipt recovery and modal close',async()=>{
 render(<Consumer/>);
 await waitFor(()=>expect(screen.getByTestId('admin-confirm-submit')).not.toBeDisabled());
 fireEvent.click(screen.getByTestId('admin-confirm-submit'));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
 const check=await screen.findByText('Check saved action');
 await waitFor(()=>expect(check).not.toBeDisabled());
 fireEvent.click(check);
 await waitFor(()=>expect(screen.queryByTestId('admin-confirm-modal')).toBeNull());
 expect(await screen.findByText(/whether its audit outcome was recorded is unknown: the audit store could not be read/)).toBeInTheDocument();
 expect(screen.getByText(/unknown-recovered-action/)).toHaveTextContent('The effect stands; do not repeat it; the verification is pending');
 expect(api.post).toHaveBeenCalledTimes(1);
});
