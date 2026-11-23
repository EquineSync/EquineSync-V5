// Founder 14b: My Requests, the durable receipts of identity changes this person asked for.
import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()}}));
import {api} from '../lib/api';
import MyRequests from './MyRequests';

const whole={id:'hir_1',status:'declined',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Registry paper',
  created_at:'2026-11-01T10:00:00Z',decided_at:'2026-11-02T10:00:00Z',decision_note:"The vet's record says Morgan",horse_name:'Comet',access:'current'};
const limited={id:'hir_2',status:'accepted',fields:['age'],updates:{age:10},reason:'Birth certificate',created_at:'2026-10-01T10:00:00Z',
  decided_at:'2026-10-02T10:00:00Z',horse_name:null,access:'ended'};
const open=(path='/my-requests')=>render(<MemoryRouter initialEntries={[path]}><MyRequests/></MemoryRouter>);
beforeEach(()=>{jest.clearAllMocks();Element.prototype.scrollIntoView=jest.fn();});

test('a whole receipt shows the change, reason, status, decision date and explanation',async()=>{
  api.get.mockResolvedValue({data:{items:[whole],truncated:false}});
  open();
  const row=await screen.findByTestId('identity-receipt-hir_1');
  expect(row).toHaveTextContent('Comet');
  expect(row).toHaveTextContent('Change breed from Morgan to Arabian.');
  expect(row).toHaveTextContent('Reason: Registry paper');
  expect(screen.getByTestId('identity-receipt-status-hir_1')).toHaveTextContent('Status: Declined · Nov 2, 2026');
  expect(row).toHaveTextContent("Explanation: The vet's record says Morgan");
});

test('a limited receipt shows only the request and its outcome, and says why',async()=>{
  api.get.mockResolvedValue({data:{items:[limited]}});
  open();
  const row=await screen.findByTestId('identity-receipt-hir_2');
  expect(row).toHaveTextContent('A horse you can no longer open');
  expect(row).toHaveTextContent('Change age to 10.');
  expect(row).not.toHaveTextContent('Explanation');
  expect(screen.getByTestId('identity-receipt-limited-hir_2')).toBeInTheDocument();
});

test('a notice opens its receipt, marked and scrolled to',async()=>{
  api.get.mockResolvedValue({data:{items:[limited,whole]}});
  open('/my-requests?request=hir_1');
  const row=await screen.findByTestId('identity-receipt-hir_1');
  expect(row).toHaveAttribute('aria-current','true');
  await waitFor(()=>expect(Element.prototype.scrollIntoView).toHaveBeenCalled());
  expect(screen.getByTestId('identity-receipt-hir_2')).not.toHaveAttribute('aria-current');
});

// Each read answers by its own address: the identity and clinical sections load side by side.
const byUrl=(identity,clinical)=>api.get.mockImplementation((url)=>url==='/me/identity-requests'?identity():clinical());
const off=()=>Promise.reject({response:{status:404}});

test('with the switch off (404) there is nothing to show, and a failure says so with a retry',async()=>{
  byUrl(off,off);
  const {unmount}=open();
  expect(await screen.findByTestId('my-requests-empty')).toBeInTheDocument();
  unmount();
  byUrl(()=>Promise.reject({response:{status:500}}),off);
  open();
  expect(await screen.findByTestId('my-requests-failed')).toHaveTextContent('Try again');
  expect(screen.queryByTestId('clinical-receipts-failed')).toBeNull();   // the clinical switch off says nothing
});

test('when older receipts were left off, the page says so',async()=>{
  api.get.mockResolvedValue({data:{items:[whole],truncated:true}});
  open();
  expect(await screen.findByTestId('my-requests-truncated')).toHaveTextContent('Only your most recent requests are shown');
});

test('a waiting receipt the owner was not told about says so',async()=>{
  api.get.mockResolvedValue({data:{items:[{...whole,id:'hir_7',status:'pending',decided_at:null,decision_note:null,
    notification:{state:'not_notified',reason:'delivery_failed'}}]}});
  open();
  const told=await screen.findByTestId('identity-not-notified-hir_7');
  expect(told).toHaveTextContent('Request saved. The owner has not been notified.');
  expect(told).toHaveTextContent("The notice couldn't be sent. Try again.");
});

test("FF-06-R008-B: the corrections asked for are listed below, each with its status in words", async () => {
  api.get.mockImplementation((url) => Promise.resolve(url === '/me/identity-requests' ? {data:{items:[whole]}}
    : {data:{requests:[{id:'ccr_1',collection:'vet_records',horse_name:'Comet',reason:'The invoice',created_at:'2026-11-23',
      status:'unresolved',words:"The vet who wrote this isn't on EquineSync"}]}}));
  open('/my-requests?request=ccr_1');
  expect(await screen.findByTestId('clinical-receipt-ccr_1')).toHaveTextContent('A vet record · Comet');
  expect(screen.getByTestId('clinical-receipt-words-ccr_1')).toHaveTextContent("isn't on EquineSync");
  expect(screen.getByTestId('identity-receipt-hir_1')).toBeInTheDocument();
});

test('FF-06-R008-B: with no identity requests but corrections asked for, the page never says there are none',async()=>{
  byUrl(()=>Promise.resolve({data:{items:[]}}),()=>Promise.resolve({data:{requests:[{id:'ccr_2',collection:'injuries',reason:'A bruise',
    created_at:'2026-11-23',status:'pending',words:'Waiting for the barn'}],truncated:true,next:'2026-11-01T00:00:00+00:00|ccr_0'}}));
  open();
  expect(await screen.findByTestId('clinical-receipt-ccr_2')).toBeInTheDocument();
  await waitFor(()=>expect(screen.queryByTestId('my-requests-empty')).toBeNull());
  await new Promise((resolve)=>setTimeout(resolve,0));
  expect(screen.queryByTestId('my-requests-empty')).toBeNull();
  expect(screen.getByTestId('clinical-receipts-truncated')).toHaveTextContent('Every waiting request is listed');
});

test('FF-06-R008-B: a failed corrections read says so with a retry, and never reads as none asked',async()=>{
  let fail=true;
  byUrl(()=>Promise.resolve({data:{items:[whole]}}),()=>(fail?Promise.reject({response:{status:503}})
    :Promise.resolve({data:{requests:[{id:'ccr_3',collection:'vet_records',reason:'Invoice',created_at:'2026-11-23',status:'pending',words:'Waiting for the barn'}]}})));
  open();
  const failedRead=await screen.findByTestId('clinical-receipts-failed');
  expect(screen.queryByTestId('my-requests-empty')).toBeNull();   // never "none asked" beside "could not be loaded"
  fail=false;
  fireEvent.click(within(failedRead).getByText('Try again'));
  expect(await screen.findByTestId('clinical-receipt-ccr_3')).toBeInTheDocument();
});

test('FF-06-R008-B: with no identity requests and a failed corrections read, it never says none were asked',async()=>{
  byUrl(()=>Promise.resolve({data:{items:[]}}),()=>Promise.reject({response:{status:503}}));
  open();
  await screen.findByTestId('clinical-receipts-failed');
  await new Promise((resolve)=>setTimeout(resolve,0));
  expect(screen.queryByTestId('my-requests-empty')).toBeNull();
});

test('FF-06-R008-B: a waiting request is withdrawn from here, and older receipts are a page away',async()=>{
  const first={data:{requests:[{id:'ccr_5',collection:'injuries',reason:'A bruise',created_at:'2026-11-23',status:'pending',words:'Waiting for the barn'}],
    truncated:true,next:'2026-11-01T00:00:00+00:00|ccr_4'}};
  const olderPage={data:{requests:[{id:'ccr_1',collection:'vet_records',reason:'Invoice',created_at:'2026-10-01',status:'declined',words:'Not changed. It matched'}],truncated:false,next:null}};
  api.get.mockImplementation((url,config)=>Promise.resolve(url==='/me/identity-requests'?{data:{items:[]}}:(config?.params?.before?olderPage:first)));
  api.post.mockResolvedValue({data:{}});
  open();
  fireEvent.click(await screen.findByTestId('clinical-receipts-older'));
  expect(await screen.findByTestId('clinical-receipt-ccr_1')).toHaveTextContent('Not changed. It matched');
  expect(api.get).toHaveBeenCalledWith('/me/clinical-correction-requests',{params:{before:'2026-11-01T00:00:00+00:00|ccr_4'}});
  expect(screen.queryByTestId('clinical-receipts-older')).toBeNull();   // nothing older left
  expect(screen.queryByTestId('clinical-receipt-withdraw-ccr_1')).toBeNull();   // only a waiting request
  fireEvent.click(screen.getByTestId('clinical-receipt-withdraw-ccr_5'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/clinical-correction-requests/ccr_5/withdraw'));
});

test('FF-06-R008-B: an older page asked for before a withdrawal is dropped, and the refreshed list and cursor stand',async()=>{
  const waitingRow={id:'ccr_5',collection:'injuries',reason:'A bruise',created_at:'2026-11-23',status:'pending',words:'Waiting for the barn'};
  const olderRow={id:'ccr_1',collection:'vet_records',reason:'Invoice',created_at:'2026-10-01',status:'declined',words:'Not changed. It matched'};
  let withdrawn=false;const pending=[];
  api.get.mockImplementation((url,config)=>{
    if(url==='/me/identity-requests')return Promise.resolve({data:{items:[]}});
    if(config?.params?.before)return new Promise((resolve)=>{pending.push({before:config.params.before,resolve});});
    return Promise.resolve({data:{requests:[withdrawn?{...waitingRow,status:'withdrawn',words:'Withdrawn.'}:waitingRow],truncated:true,
      next:withdrawn?'cursor-after':'cursor-before'}});
  });
  api.post.mockImplementation(()=>{withdrawn=true;return Promise.resolve({data:{}});});
  open();
  fireEvent.click(await screen.findByTestId('clinical-receipts-older'));   // still on its way
  fireEvent.click(screen.getByTestId('clinical-receipt-withdraw-ccr_5'));
  await waitFor(()=>expect(screen.getByTestId('clinical-receipt-words-ccr_5')).toHaveTextContent('Withdrawn.'));
  await act(async()=>pending[0].resolve({data:{requests:[olderRow],next:null}}));
  expect(screen.queryByTestId('clinical-receipt-ccr_1')).toBeNull();   // asked for the list before the refresh
  expect(screen.getByTestId('clinical-receipt-words-ccr_5')).toHaveTextContent('Withdrawn.');
  expect(screen.queryByTestId('clinical-receipt-withdraw-ccr_5')).toBeNull();
  fireEvent.click(screen.getByTestId('clinical-receipts-older'));   // again, from the refreshed list's cursor
  await waitFor(()=>expect(pending).toHaveLength(2));
  expect(pending[1].before).toBe('cursor-after');
  await act(async()=>pending[1].resolve({data:{requests:[olderRow],next:null}}));
  expect(await screen.findByTestId('clinical-receipt-ccr_1')).toBeInTheDocument();
});

test('FF-06-R008-B: a request that stopped waiting comes back on an older page as closed, and is listed once',async()=>{
  const waitingRow={id:'ccr_5',collection:'injuries',reason:'A bruise',created_at:'2026-09-01',status:'pending',words:'Waiting for the barn'};
  api.get.mockImplementation((url,config)=>Promise.resolve(url==='/me/identity-requests'?{data:{items:[]}}
    :(config?.params?.before?{data:{requests:[{...waitingRow,status:'declined',words:'Not changed. It was a cut'}],next:null}}
      :{data:{requests:[waitingRow],truncated:true,next:'cursor'}})));
  open();
  fireEvent.click(await screen.findByTestId('clinical-receipts-older'));
  await waitFor(()=>expect(screen.getByTestId('clinical-receipt-words-ccr_5')).toHaveTextContent('Not changed. It was a cut'));
  expect(screen.getAllByTestId('clinical-receipt-ccr_5')).toHaveLength(1);
  expect(screen.queryByTestId('clinical-receipt-withdraw-ccr_5')).toBeNull();
});
