import React from 'react';
import {render,screen,fireEvent,waitFor,act} from '@testing-library/react';
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
jest.mock('SRC/lib/api',()=>({api:{get:jest.fn(),post:jest.fn()}}));
import {api} from 'SRC/lib/api';
import MfaCard from 'SRC/components/MfaCard';
import {toast} from 'sonner';
const refusal=(kind='step_up_required')=>({response:{status:403,headers:{'x-privileged-session':kind},data:{detail:'refused'}}});
const count=path=>api.post.mock.calls.filter(([p])=>p===path).length;
async function pendingConfirm(){
 let resolve,reject,stepped=false;
 const pending=new Promise((a,b)=>{resolve=a;reject=b;});
 api.get.mockResolvedValue({data:{enabled:true,recovery_codes_left:8}});
 api.post.mockImplementation((path)=>{
  if(path==='/auth/mfa/enroll')return Promise.resolve({data:{secret:'SYNTHETIC_SCANNED',otpauth_uri:'otpauth://totp/synthetic',qr_svg:''}});
  if(path==='/auth/mfa/confirm')return stepped?Promise.resolve({data:{recovery_codes:['synthetic-only']}}):Promise.reject(refusal());
  if(path==='/auth/mfa/step-up')return pending;
  throw new Error('Unexpected '+path);
 });
 const view=render(<MfaCard platformRole/>);
 fireEvent.click(await screen.findByTestId('mfa-replace'));
 fireEvent.change(await screen.findByTestId('mfa-confirm-code'),{target:{value:'246810'}});
 fireEvent.click(screen.getByTestId('mfa-confirm'));
 fireEvent.change(await screen.findByTestId('mfa-step-up-code'),{target:{value:'135791'}});
 fireEvent.click(screen.getByTestId('mfa-step-up-confirm'));
 expect(count('/auth/mfa/confirm')).toBe(1);
 return {view,success:async()=>{stepped=true;await act(async()=>{resolve({data:{verified:true}});await pending;});},failure:async(err)=>{await act(async()=>{reject(err);try{await pending;}catch{}});}};
}
test('cancel only the step-up: retain scanned secret without automatic confirm',async()=>{
 const run=await pendingConfirm();
 fireEvent.click(screen.getByTestId('mfa-step-up-cancel'));
 await run.success();
 expect(count('/auth/mfa/confirm')).toBe(1);
 expect(screen.getByTestId('mfa-secret')).toHaveTextContent('SYNTHETIC_SCANNED');
 expect(screen.queryByTestId('mfa-recovery-codes')).toBeNull();
 expect(screen.getByTestId('mfa-confirm')).not.toBeDisabled();
});
test('cancelled replacement and late transport rejection cause no replay',async()=>{
 const run=await pendingConfirm();
 fireEvent.click(screen.getByTestId('mfa-step-up-cancel'));
 fireEvent.click(screen.getByTestId('mfa-enrol-cancel'));
 await run.failure(new Error('Synthetic transport error'));
 expect(count('/auth/mfa/confirm')).toBe(1);
 expect(screen.queryByTestId('mfa-recovery-codes')).toBeNull();
 expect(screen.getByTestId('mfa-replace')).not.toBeDisabled();
});
test('cancelled replacement and late session refusal cause no replay',async()=>{
 const run=await pendingConfirm();
 fireEvent.click(screen.getByTestId('mfa-step-up-cancel'));
 fireEvent.click(screen.getByTestId('mfa-enrol-cancel'));
 await run.failure(refusal('expired_idle'));
 expect(count('/auth/mfa/confirm')).toBe(1);
 expect(screen.queryByTestId('mfa-recovery-codes')).toBeNull();
 expect(screen.getByTestId('mfa-session-ended')).toHaveAttribute('data-code','expired_idle');
});
test('unmounted continuation cannot confirm after delayed success',async()=>{
 const run=await pendingConfirm();run.view.unmount();await run.success();
 expect(count('/auth/mfa/confirm')).toBe(1);
});
test('unmounted continuation cannot confirm after delayed failure',async()=>{
 const run=await pendingConfirm();run.view.unmount();await run.failure(new Error('Synthetic transport error'));
 expect(count('/auth/mfa/confirm')).toBe(1);
});
test('a new explicit flow after cancellation can complete with its own entered code',async()=>{
 const run=await pendingConfirm();
 fireEvent.click(screen.getByTestId('mfa-step-up-cancel'));fireEvent.click(screen.getByTestId('mfa-enrol-cancel'));await run.success();
 expect(count('/auth/mfa/confirm')).toBe(1);
 fireEvent.click(screen.getByTestId('mfa-replace'));
 fireEvent.change(await screen.findByTestId('mfa-confirm-code'),{target:{value:'975310'}});
 fireEvent.click(screen.getByTestId('mfa-confirm'));
 expect(await screen.findByTestId('mfa-recovery-codes')).toHaveTextContent('synthetic-only');
 expect(api.post.mock.calls.filter(([p])=>p==='/auth/mfa/confirm')).toEqual([
 ['/auth/mfa/confirm',{code:'246810'}],['/auth/mfa/confirm',{code:'975310'}]]);
 expect(count('/auth/mfa/enroll')).toBe(2);
});
test('without cancellation a delayed success retains the original same-secret continuation',async()=>{
 const run=await pendingConfirm();await run.success();
 expect(await screen.findByTestId('mfa-recovery-codes')).toHaveTextContent('synthetic-only');
 expect(count('/auth/mfa/enroll')).toBe(1);
 expect(api.post.mock.calls.filter(([p])=>p==='/auth/mfa/confirm')).toEqual([
 ['/auth/mfa/confirm',{code:'246810'}],['/auth/mfa/confirm',{code:'246810'}]]);
});
