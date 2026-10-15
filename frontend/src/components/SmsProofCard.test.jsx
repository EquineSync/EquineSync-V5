import React from 'react';
import {render,screen,waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
const mockPreserve=jest.fn(async()=>true);
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'founder',barn_id:'barn',platform_role:'super_admin'}})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../hooks/useProtectedDraft',()=>()=>({ready:true,preserve:mockPreserve,complete:jest.fn(async()=>true),guardLeave:action=>action()}));
import {api} from '../lib/api';
import SmsProofCard from './SmsProofCard';
beforeEach(()=>{jest.clearAllMocks();api.get.mockResolvedValue({data:{source_version:'new'}});});
test('requires fresh confirmation; preserves phone but excludes consent from private snapshot',async()=>{
 api.post.mockImplementation(async(url,body)=>({data:{request_id:body.request_id,adapter:'notification_sms_proof',action:'send',state:'completed',result:{status:'queued',message_sid_hash:'abcdef1234567890',phone_hash:'0123456789abcdef'}}}));
 render(<SmsProofCard/>);await waitFor(()=>expect(screen.getByTestId('sms-proof-phone')).toBeEnabled());await userEvent.type(screen.getByTestId('sms-proof-phone'),'8165550100');
 expect(screen.getByTestId('sms-proof-send')).toBeDisabled();await userEvent.click(screen.getByRole('checkbox'));await userEvent.click(screen.getByTestId('sms-proof-send'));
 expect(await screen.findByTestId('sms-proof-result')).toHaveTextContent('queued');expect(screen.getByTestId('sms-proof-phone')).toHaveValue('');
 expect(mockPreserve.mock.calls[0][0].form).toEqual({phone_number:'8165550100'});expect(JSON.stringify(mockPreserve.mock.calls)).not.toContain('fresh_confirmed');expect(screen.getByRole('checkbox')).not.toBeChecked();
});
test('unknown provider outcome is held and checking a receipt never repeats send',async()=>{
 api.post.mockRejectedValue(new Error('Connection interrupted'));
 render(<SmsProofCard/>);await waitFor(()=>expect(screen.getByTestId('sms-proof-phone')).toBeEnabled());await userEvent.type(screen.getByTestId('sms-proof-phone'),'8165550100');await userEvent.click(screen.getByRole('checkbox'));await userEvent.click(screen.getByTestId('sms-proof-send'));
 expect(await screen.findByText(/outcome of this action needs confirmation/i)).toBeInTheDocument();expect(screen.getByTestId('sms-proof-send')).toBeDisabled();expect(screen.getByRole('checkbox')).not.toBeChecked();
 await userEvent.click(screen.getByRole('button',{name:'Check action receipt'}));expect(api.post).toHaveBeenCalledTimes(1);
});
