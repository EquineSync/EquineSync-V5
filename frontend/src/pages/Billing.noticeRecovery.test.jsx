import React from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import Billing, { invoiceNoticeSummary, deliveryLabel } from './Billing';
import { api } from '../lib/api';
jest.mock('../lib/api', () => ({ ...jest.requireActual('../lib/api'), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock('../hooks/useProtectedDraft', () => ({ __esModule: true, default: () => ({ ready: true, status: 'ready' }) }));
jest.mock('../components/ConnectStatusPanel', () => () => null);
jest.mock('../components/BarnCatalogCard', () => () => null);
jest.mock('../components/BarnRecurringChargesCard', () => () => null);
jest.mock('../components/InvoiceFinancialReview', () => () => null);

beforeEach(() => jest.clearAllMocks());
const delivery = { protocol: 'invoice-channels-v1', request_id: 'original-request', inbox: false,
  in_app: { status: 'unknown' }, email: { status: 'provider_accepted', provider_accepted: 1 }, inbox_reconciliation_available: true };
async function show(extra={}) {
 api.get.mockResolvedValue({data:[{id:'notice',invoice_number:'INV-0001',owner_id:'payer',owner_name:'Alex',status:'open',
  sent_at:'2026-10-16T17:00:00Z',issue_date:'2026-10-15',due_date:'2026-11-02',items:[],total:25,
  last_delivery:delivery,delivery_state:'notification_unknown',financial_ledger:{entries:[]},...extra}]});
 render(<MemoryRouter><Billing/></MemoryRouter>);
 await userEvent.click(await screen.findByTestId('invoice-group-toggle-payer'));
 await userEvent.click(screen.getByTestId('invoice-expand-notice'));
 return screen.getByTestId('invoice-row-notice');
}
test.each(['pending','unknown','held'])('inbox %s never becomes a false failed claim', status => {
 const copy=invoiceNoticeSummary({...delivery,in_app:{status},email:{status:'pending'}});
 expect(copy).not.toContain('failed'); expect(copy).not.toContain('delivered');
 expect(copy).toContain(status==='pending'?'pending confirmation':status);
});
test('a notice only the guardians got says so',()=>expect(invoiceNoticeSummary({...delivery,in_app:{status:'guardian_copies'},email:{status:'pending'}})).toContain("In-app notice sent to the recipient's guardians."));
test('legacy false inbox without status stays unknown',()=>expect(invoiceNoticeSummary({inbox:false})).toContain('In-app notice outcome unknown'));
test('pending invoice does not appear sent',()=>expect(deliveryLabel({delivery_state:'notification_pending'})).toBe('Issued; notices pending confirmation'));
test('explicit repair uses original request only and never invokes Send', async()=>{
 api.post.mockResolvedValue({data:{delivery:{...delivery,inbox:true,in_app:{status:'created'}}}});
 const row=await show();
 await userEvent.click(within(row).getByTestId('repair-inbox-notice'));
 expect(await within(row).findByTestId('repair-inbox-result-notice')).toHaveTextContent('In-app notice created');
 expect(api.post.mock.calls).toEqual([['/invoices/notice/notifications/inbox/reconcile',{request_id:'original-request'}]]);
});
test('lost repair result retains same request on explicit retry; no automatic retry', async()=>{
 api.post.mockRejectedValue(new Error('response lost'));
 await show(); await userEvent.click(screen.getByTestId('repair-inbox-notice'));
 expect(await screen.findByTestId('repair-inbox-result-notice')).toHaveTextContent('remains unknown');
 expect(api.post).toHaveBeenCalledTimes(1);
 await userEvent.click(screen.getByTestId('repair-inbox-notice'));
 expect(api.post.mock.calls).toEqual(Array(2).fill(['/invoices/notice/notifications/inbox/reconcile',{request_id:'original-request'}]));
});
test.each([403,404,409])('hard denial %s is visible and never automatically retried',async status=>{
 api.post.mockRejectedValue({response:{status,data:{detail:'Current access changed'}}});
 await show();await userEvent.click(screen.getByTestId('repair-inbox-notice'));
 expect(await screen.findByTestId('repair-inbox-result-notice')).toHaveTextContent('Current access changed');
 expect(api.post).toHaveBeenCalledTimes(1);
});
test('legacy notice without safely repeatable provenance offers no repair',async()=>{
 await show({last_delivery:{inbox:false,email:{status:'unknown'}}});
 expect(screen.queryByTestId('repair-inbox-notice')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});

test.each([
 ['delivered','delivered to the recipient mail server; this does not confirm the invoice was viewed'],
 ['bounced','recipient mail server rejected it. The issued invoice is unchanged'],
 ['conflicting','delivery evidence conflicts and needs review'],
])('current %s provider evidence is visible without a send or read claim',async(status,text)=>{
 await show({email_delivery:{protocol:'invoice-email-delivery-v1',request_id:'original-request',status}});
 expect(screen.getByTestId('invoice-notice-notice')).toHaveTextContent(text);
 expect(api.post).not.toHaveBeenCalled();
});
test('an older send delivery event cannot decorate the current send',async()=>{
 await show({email_delivery:{protocol:'invoice-email-delivery-v1',request_id:'older-request',status:'delivered'}});
 expect(screen.getByTestId('invoice-notice-notice')).toHaveTextContent('delivery is not confirmed');
 expect(screen.getByTestId('invoice-notice-notice')).not.toHaveTextContent('delivered to');
 expect(api.post).not.toHaveBeenCalled();
});
test('mixed recipient outcomes retain partial delivery and no recorded view',async()=>{
 await show({email_delivery:{protocol:'invoice-email-delivery-v1',request_id:'original-request',status:'partial',delivered:1,bounced:1,unknown:1}});
 expect(screen.getByTestId('invoice-notice-notice')).toHaveTextContent('1 delivered to a mail server, 1 bounced');
 expect(screen.getByTestId('invoice-notice-notice')).toHaveTextContent('other recipients remain unconfirmed');
 expect(api.post).not.toHaveBeenCalled();
});
