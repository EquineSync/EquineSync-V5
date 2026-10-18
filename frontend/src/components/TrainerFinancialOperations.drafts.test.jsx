import React from 'react';
import {render,screen,fireEvent,waitFor,act,within} from '@testing-library/react';
import TrainerFinancialOperations from './TrainerFinancialOperations';
import {api} from '../lib/api';
let mockUser,mockValue,mockRestore,mockPreserve,mockDrafts,mockCanSave;
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../context/InputRecoveryContext',()=>({useInputRecovery:()=>null,RecoveryStatus:()=> <span>Private recovery ready</span>}));
jest.mock('../hooks/useProtectedDraft',()=>({__esModule:true,default:options=>{mockValue=options.value;mockRestore=options.onRestore;return {ready:true,preserve:mockPreserve,complete:jest.fn(),guardLeave:fn=>fn()};}}));
jest.mock('./InvoiceFinancialReview',()=>()=> <span>Financial review</span>);
const workspace={programs:[{id:'program',trainer_user_id:'trainer',name:'Independent program'}],agreements:[{id:'agreement',program_id:'program',status:'active',versions:[{version:1,status:'accepted',beneficiary_name:'Adult rider',source_reference:'signed terms',price_cents:10000,currency:'USD',cadence:'monthly'}]}],payers:[]};
const draft={id:'draft-1',program_id:'program',agreement_id:'agreement',agreement_version:1,agreement_source_reference:'signed terms',owner_id:'payer-1',beneficiary:{kind:'rider',id:'rider-1'},version:1,source_hash:'a'.repeat(64),amount_cents:10000,currency:'USD',program_name:'Independent program',service_from:'2026-11-01',service_through:'2026-11-30',due_date:'2026-11-30',status:'draft',current_source_status:'current',can_issue:true};
const receipt=(body,action)=>({request_id:body.request_id,adapter:'trainer_financial_operations',action,state:'completed',result:{id:action==='draft'?'draft-1':'invoice-1',status:action==='draft'?'draft':'open'}});
const initialForm={agreement_id:'agreement',agreement_version:'1',service_from:'2026-11-01',service_through:'2026-11-30',due_date:'2026-11-30'};
async function ready(){
 const r=render(<TrainerFinancialOperations workspace={workspace}/>);fireEvent.change(screen.getByLabelText('Program'),{target:{value:'program'}});
 await screen.findByText('Save unsent program invoice draft');
 fireEvent.change(screen.getByLabelText('Accepted agreement version'),{target:{value:'agreement:1'}});
 for(const [label,value] of [['Service period begins','2026-11-01'],['Service period ends','2026-11-30'],['Due date','2026-11-30']])fireEvent.change(screen.getByLabelText(label),{target:{value}});
 fireEvent.click(screen.getByLabelText('I reviewed the selected source, current version and details for this action.'));return r;
}
beforeEach(()=>{
 jest.clearAllMocks();mockUser={id:'trainer',role:'trainer',barn_id:'barn',minor_status:'adult'};mockDrafts=[];mockCanSave=true;mockPreserve=jest.fn().mockResolvedValue(true);
 api.get.mockImplementation(path=>Promise.resolve({data:path.startsWith('/editor-sources/')?{source_version:'source-v1'}:path==='/billing/trainer-invoice-drafts'?{drafts:mockDrafts,can_save_draft:mockCanSave}:[]}));
 api.post.mockImplementation((path,body)=>{const action=path.split('/').at(-1);if(action==='draft')mockDrafts=[draft];return Promise.resolve({data:receipt(body,action)});});
});
test('saving the actual program draft calls only draft after preserving exact raw input',async()=>{
 await ready();fireEvent.click(screen.getByText('Save unsent program invoice draft'));
 await screen.findByText(/Unsent draft — no payer notification/);
 expect(api.post).toHaveBeenCalledTimes(1);expect(api.post.mock.calls[0][0]).toBe('/editor-commands/trainer_financial_operations/draft');
 expect(mockPreserve.mock.calls[0][0].form).toMatchObject(initialForm);expect(mockPreserve.mock.calls[0][0].pendingCreate.action).toBe('draft');
 expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
 expect(screen.getByLabelText('Service period begins')).toHaveValue('2026-11-01');
 expect(screen.queryByText('Issue reviewed draft and notify adult payer')).not.toBeInTheDocument();
});
test('saved draft issuance requires its own fresh approval and exact target/version',async()=>{
 mockDrafts=[draft];await ready();fireEvent.click(screen.getByText('Review this draft for issuance'));
 const action=screen.getByText('Issue reviewed draft and notify adult payer');expect(action).toBeDisabled();
 // Ordinary form confirmation cannot stand in for the saved draft's issue approval.
 fireEvent.click(screen.getByLabelText('I reviewed the selected source, current version and details for this action.'));expect(action).toBeDisabled();
 fireEvent.click(screen.getByLabelText('I reviewed this saved draft and separately approve issuance and payer notification.'));
 fireEvent.click(action);await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
 expect(api.post.mock.calls[0][0]).toBe('/editor-commands/trainer_financial_operations/issue_draft');
 expect(api.post.mock.calls[0][1].data).toEqual({target_id:draft.id,payload:{request_id:'replaced-by-command',program_id:'program',expected_version:1,expected_source_hash:draft.source_hash,confirmed:true}});
});
test('unknown draft acknowledgment holds exact identity and receipt check uses GET only',async()=>{
 api.post.mockRejectedValue(new Error('reply lost'));await ready();fireEvent.click(screen.getByText('Save unsent program invoice draft'));
 const check=await screen.findByText('Check saved action');const pending=mockValue.pendingCreate;
 expect(screen.getByText('Save unsent program invoice draft')).toBeDisabled();
 api.get.mockImplementation(path=>path.endsWith(pending.request_id)?Promise.resolve({data:{request_id:pending.request_id,adapter:'trainer_financial_operations',action:'draft',state:'pending',message:'held'}}):Promise.resolve({data:[]}));
 fireEvent.click(check);await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('awaiting a verified receipt'));
 expect(api.post).toHaveBeenCalledTimes(1);expect(mockValue.pendingCreate).toEqual(pending);
});
test('restored pending issue retains original receipt key and no approval',async()=>{
 mockDrafts=[draft];await ready();
 act(()=>mockRestore({form:initialForm,baseVersion:'source-v1',pendingCreate:{request_id:'original-issue-id',action:'issue_draft',state:'unknown'}}));
 expect(screen.getByText('Check saved action')).toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
 expect(screen.queryByText('Issue reviewed draft and notify adult payer')).not.toBeInTheDocument();
 expect(screen.getByLabelText('I reviewed the selected source, current version and details for this action.')).not.toBeChecked();
});
test('draft-only or stale source has no enabled issuance action',async()=>{
 mockDrafts=[{...draft,can_issue:false,current_source_status:'requires_review'}];await ready();
 expect(screen.getByText('Review this draft for issuance')).toBeDisabled();expect(api.post).not.toHaveBeenCalled();
});
test('current read-only operator is not offered a save-draft action',async()=>{
 mockCanSave=false;mockUser={...mockUser,id:'staff',role:'groom'};render(<TrainerFinancialOperations workspace={workspace}/>);
 fireEvent.change(screen.getByLabelText('Program'),{target:{value:'program'}});await screen.findByText('Unsent program drafts and issuance history');
 expect(screen.queryByText('Save unsent program invoice draft')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
test('program context change fences a late save acknowledgment',async()=>{
 let resolve;api.post.mockImplementation(()=>new Promise(done=>{resolve=done;}));await ready();fireEvent.click(screen.getByText('Save unsent program invoice draft'));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));const first=api.post.mock.calls[0][1];
 fireEvent.change(screen.getByLabelText('Program'),{target:{value:''}});
 await act(async()=>resolve({data:receipt(first,'draft')}));
 expect(screen.queryByText(/Unsent draft — no payer notification/)).not.toBeInTheDocument();expect(mockPreserve).toHaveBeenCalledTimes(1);
});

test('same-price same-period drafts expose exact saved parties and source before distinct issuance',async()=>{
 const second={...draft,id:'draft-2',owner_id:'payer-2',beneficiary:{kind:'horse',id:'horse-2'},agreement_id:'agreement-2',agreement_version:3,agreement_source_reference:'Second accepted terms',source_hash:'b'.repeat(64)};
 mockDrafts=[draft,second];
 const currentWorkspace={...workspace,payers:[{id:'payer-2',full_name:'Current payer label'}],agreements:[...workspace.agreements,{id:'agreement-2',program_id:'program',status:'active',versions:[{...workspace.agreements[0].versions[0],version:3,source_reference:second.agreement_source_reference,beneficiary:second.beneficiary,beneficiary_name:'Current horse label'}]}]};
 render(<TrainerFinancialOperations workspace={currentWorkspace}/>);fireEvent.change(screen.getByLabelText('Program'),{target:{value:'program'}});
 const source=await screen.findByText('Source reference: Second accepted terms');const card=within(source.closest('article'));
 expect(card.getByText('Saved payer: payer-2 · Current payer label (current directory name)')).toBeInTheDocument();
 expect(card.getByText('Saved beneficiary: horse horse-2 · Current horse label (agreement version name)')).toBeInTheDocument();
 expect(card.getByText('Accepted agreement: agreement-2 · version 3')).toBeInTheDocument();
 expect(screen.getByText('Saved payer: payer-1')).toBeInTheDocument();
 fireEvent.click(card.getByText('Review this draft for issuance'));
 const review=within(screen.getByRole('region',{name:'Saved draft issuance review'}));
 expect(review.getByText('Saved payer: payer-2 · Current payer label (current directory name)')).toBeInTheDocument();
 expect(review.getByText('Saved beneficiary: horse horse-2 · Current horse label (agreement version name)')).toBeInTheDocument();
 expect(review.getByText('Accepted agreement: agreement-2 · version 3')).toBeInTheDocument();
 expect(review.getByText('Source reference: Second accepted terms')).toBeInTheDocument();
 expect(review.queryByText(/payer-1/)).not.toBeInTheDocument();
 fireEvent.click(review.getByLabelText('I reviewed this saved draft and separately approve issuance and payer notification.'));
 fireEvent.click(review.getByText('Issue reviewed draft and notify adult payer'));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
 expect(api.post.mock.calls[0][1].data).toEqual({target_id:second.id,payload:{request_id:'replaced-by-command',program_id:'program',expected_version:1,expected_source_hash:second.source_hash,confirmed:true}});
});
