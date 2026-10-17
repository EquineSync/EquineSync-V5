import React,{useState} from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import useFinanceEditor from './useFinanceEditor';
import useProtectedDraft from './useProtectedDraft';
import {api} from '../lib/api';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'staff',barn_id:'barn',role:'barn_owner'}})}));
jest.mock('../lib/api',()=>({activeBarn:{get:()=>null},api:{get:jest.fn(),post:jest.fn()}}));
jest.mock('./useProtectedDraft',()=>({__esModule:true,default:jest.fn()}));
let options,recovery;
function Editor(){const [form,setForm]=useState({draft:{unit_amount:'12.'}});const editor=useFinanceEditor({adapter:'finance_catalog',form,setForm,emptyForm:{},retainOnSuccess:true});return <><output>{JSON.stringify(form)}</output><p>{editor.baseVersion}</p><p>{editor.error}</p><span>{editor.sourceReview?"review ready":"no review"}</span><span>{editor.pending?"pending":"clear"}</span><button onClick={editor.reviewSource}>Review</button><button onClick={editor.acceptReviewedSource}>Accept baseline</button><button onClick={()=>editor.execute('create',{payload:{description:'Board',unit_amount:12,billing_kind:'recurring'}})}>Save</button><button onClick={editor.check}>Check</button></>;}
beforeEach(()=>{jest.clearAllMocks();recovery={ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)};useProtectedDraft.mockImplementation(value=>{options=value;return recovery;});api.get.mockResolvedValue({data:{source_version:'current-v2',review:[{label:'Saved price',values:{unit_amount:15}}]}});});
test('restored raw numeric input retains its old source until explicit current-source review',async()=>{render(<Editor/>);await screen.findByText('current-v2');act(()=>options.onRestore({form:{draft:{unit_amount:'12..unfinished'}},baseVersion:'restored-v1'}));expect(screen.getByText('restored-v1')).toBeInTheDocument();fireEvent.click(screen.getByText('Review'));await waitFor(()=>expect(api.get).toHaveBeenLastCalledWith('/editor-sources/finance_catalog',expect.objectContaining({params:expect.objectContaining({review:true})})));expect(screen.getByText('restored-v1')).toBeInTheDocument();await screen.findByText('review ready');fireEvent.click(screen.getByText('Accept baseline'));await screen.findByText('current-v2');expect(screen.getByText(/12\.\.unfinished/)).toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();});
test('unknown write checks original receipt and retains raw text without another mutation',async()=>{api.post.mockRejectedValue(new Error('Lost acknowledgement'));render(<Editor/>);await screen.findByText('current-v2');fireEvent.click(screen.getByText('Save'));await screen.findByText('Lost acknowledgement');const body=api.post.mock.calls[0][1];api.get.mockImplementation(url=>Promise.resolve({data:url.startsWith('/editor-sources/')?{source_version:'after-v3'}:{request_id:body.request_id,adapter:'finance_catalog',action:'create',state:'completed',result:{id:'catalog-created'}}}));fireEvent.click(screen.getByText('Check'));await screen.findByText('after-v3');await screen.findByText('clear');expect(recovery.complete).not.toHaveBeenCalled();expect(api.post).toHaveBeenCalledTimes(1);expect(screen.getByText(/12\./)).toBeInTheDocument();expect(api.get).toHaveBeenCalledWith(`/editor-commands/finance_catalog/create/${body.request_id}`,{_expectedUser:'staff',_expectedBarn:'barn'});});

function PaymentEditor() {
  const [form, setForm] = useState({ amount_cents: "12.", evidence_reference: "original check" });
  const editor = useFinanceEditor({ adapter: "financial_reconciliation", subjectId: "invoice", recordId: "invoice", form, setForm, emptyForm: {} });
  return <><output>{JSON.stringify(form)}</output><p>{editor.baseVersion}</p><p>{editor.error}</p><span>{editor.sourceReview ? "review ready" : "no review"}</span><span>{editor.pending ? "pending" : "clear"}</span><button onClick={editor.reviewSource}>Review</button><button onClick={editor.acceptReviewedSource}>Accept baseline</button><button onClick={() => editor.execute("adjust", { payload: form })}>Save</button></>;
}

test.each([false, true])("known rejection requires explicit current source review, including restored marker=%s", async restored => {
  api.post.mockReset(); api.post.mockImplementation((url, body) => Promise.resolve({ data: { state: "rejected", request_id: body.request_id, adapter: "financial_reconciliation", action: "adjust", rejection_code: "invoice_claim_not_acquired", requires_source_review: true } }));
  render(<PaymentEditor />); await screen.findByText("current-v2");
  if (restored) act(() => options.onRestore({ form: { amount_cents: "12.", evidence_reference: "original check" }, baseVersion: "review-required-after-rejected-payment", pendingCreate: null }));
  else fireEvent.click(screen.getByText("Save"));
  await screen.findByText("review-required-after-rejected-payment");
  const calls = api.post.mock.calls.length;
  fireEvent.click(screen.getByText("Save")); expect(api.post).toHaveBeenCalledTimes(calls);
  fireEvent.click(screen.getByText("Review")); await screen.findByText("review ready");
  fireEvent.click(screen.getByText("Save")); expect(api.post).toHaveBeenCalledTimes(calls);
  fireEvent.click(screen.getByText("Accept baseline")); await screen.findByText("current-v2");
  expect(screen.getByText(/original check/)).toBeInTheDocument();
  fireEvent.click(screen.getByText("Save")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(calls + 1));
  expect(api.post.mock.calls.at(-1)[1].base_version).toBe("current-v2"); expect(recovery.complete).not.toHaveBeenCalled();
});
