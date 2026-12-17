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

test.each([
  ['no-address hold', 'created', 'held', 'original-request', /email.*held/i, /email.*held/i],
  ['acceptance with pending inbox', 'pending', 'awaiting_receipt', 'original-request', /accepted|awaiting delivery/i, /accepted.*(awaiting|delivery is not confirmed)/i],
  ['acceptance with held inbox', 'held', 'awaiting_receipt', 'original-request', /accepted|awaiting delivery/i, /accepted.*(awaiting|delivery is not confirmed)/i],
  ['no recorded dispatch', 'created', null, null, /notice.*unknown/i, /email.*unknown/i],
  ['acceptance for another Send', 'created', 'awaiting_receipt', 'older-request', /notice.*unknown/i, /email.*unknown/i],
])('current invoice badge and detail agree on %s', async (scenario, inbox, emailStatus, requestId, badgeCopy, emailCopy) => {
  const evidence = emailStatus && {
    protocol: 'invoice-email-delivery-v1', request_id: requestId, status: emailStatus,
    held: Number(emailStatus === 'held'), awaiting_receipt: Number(emailStatus === 'awaiting_receipt'),
    delivered: 0, bounced: 0, conflicting: 0, not_sent: 0, unknown: 0,
  };
  const row = await show({
    due_date: '2099-11-02',
    last_delivery: {
      ...delivery, inbox: inbox === 'created', in_app: { status: inbox },
      email: { status: 'unknown' }, inbox_reconciliation_available: false,
    },
    ...(evidence ? { email_delivery: evidence } : {}),
  });
  const detail = within(row).getByTestId('invoice-notice-notice');
  const header = within(within(row).getByTestId('invoice-expand-notice').parentElement);
  const inboxCopy = { created: /in-app notice created/i, pending: /in-app notice pending/i, held: /in-app notice held/i };
  expect(detail).toHaveTextContent(inboxCopy[inbox]);
  expect(detail).toHaveTextContent(emailCopy);
  expect(header.getByText(badgeCopy)).toBeVisible();
  expect(row).not.toHaveTextContent(/sent and viewed|delivered to (?:the |a )?(?:recipient )?mail server|\bpaid\b/i);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ['open and unviewed', 'sent', 'current', 'awaiting_receipt', /sent, not viewed/i],
  ['past due and unviewed', 'sent', 'past_due', 'awaiting_receipt', /^overdue\b.*sent, not viewed/i],
  ['delivered to a mail server and unviewed', 'sent', 'current', 'delivered', /sent, not viewed/i],
  ['opened by the payer', 'viewed', 'current', 'awaiting_receipt', /sent and viewed/i],
])('a completed Send keeps the recorded invoice status alongside channel outcomes when %s', async (
  _scenario, deliveryState, agingState, emailStatus, expectedStatus,
) => {
  const row = await show({
    delivery_state: deliveryState,
    viewed_at: deliveryState === 'viewed' ? '2026-10-19T17:00:00Z' : null,
    aging_projection: {
      version: 'facility-invoice-aging-v1', basis: 'issuance_snapshot',
      issuer_timezone: 'America/Chicago', due_date: '2026-11-02', state: agingState,
    },
    last_delivery: {
      ...delivery, inbox: true, emails: 1, in_app: { status: 'created', notification_id: 'payer-bell' },
      inbox_reconciliation_available: false,
    },
    email_delivery: {
      protocol: 'invoice-email-delivery-v1', request_id: 'original-request', status: emailStatus,
      awaiting_receipt: Number(emailStatus === 'awaiting_receipt'), delivered: Number(emailStatus === 'delivered'),
      unknown: 0, held: 0, bounced: 0, conflicting: 0, not_sent: 0,
    },
  });
  const channels = within(row).getByTestId('invoice-notice-notice');
  expect(channels).toHaveTextContent(/in-app notice created/i);
  if (emailStatus === 'delivered') {
    expect(channels).toHaveTextContent(/delivered to the recipient mail server.*does not confirm.*viewed/i);
  } else {
    expect(channels).toHaveTextContent(/email accepted.*delivery is not confirmed/i);
  }
  const header = within(within(row).getByTestId('invoice-expand-notice').parentElement);
  const badge = header.getByText(expectedStatus);
  expect(badge).toBeVisible();
  expect(badge).toHaveTextContent(/in-app notice created/i);
  expect(badge).toHaveTextContent(emailStatus === 'delivered' ? /email delivered to.*mail server/i : /email accepted.*awaiting delivery/i);
  if (deliveryState === 'sent') expect(header.queryByText(/sent and viewed/i)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
