import React from 'react';
import {render,screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import TrainerPayerInvoices from './TrainerPayerInvoices';
import {api} from '../lib/api';
jest.mock('../lib/api',()=>({activeBarn:{get:()=>null},api:{get:jest.fn(),post:jest.fn()}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'payer',barn_id:'barn'}})}));
const mockScope={capture:()=>1,current:()=>true,config:{_expectedUser:'payer',_expectedBarn:'barn'},locked:false};
jest.mock('../hooks/useSetupPageScope',()=>({__esModule:true,default:()=>mockScope}));
const row={id:'invoice',owner_id:'payer',total:300,currency:'USD',status:'open',due_date:'2026-10-15',service_from:'2026-10-01',service_through:'2026-10-31',items:[]};
beforeEach(()=>jest.clearAllMocks());
test('payer card shows full fee-inclusive price and labels the service amount separately',async()=>{
 api.get.mockResolvedValue({data:[{...row,financial_projection:{collectable:true,remaining_service_amount_cents:30000,quote:{buyer_price_cents:32100}}}]});render(<TrainerPayerInvoices/>);
 expect(await screen.findByTestId('trainer-invoice-payable-invoice')).toHaveTextContent('including the platform service fee: USD 321.00');
 expect(screen.getByText(/Original service amount: USD 300.00/)).toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
test('a held invoice never presents its service amount as a payable price',async()=>{
 api.get.mockResolvedValue({data:[{...row,financial_projection:{collectable:false,collection_hold:'Accepted pricing requires review',quote:null}}]});render(<TrainerPayerInvoices/>);
 expect(await screen.findByText('Payment requires review before a payable price can be confirmed.')).toBeInTheDocument();expect(screen.queryByTestId('trainer-invoice-payable-invoice')).not.toBeInTheDocument();
});

// A payment whose record couldn't be saved before Stripe was called (the lead on #1670, 7799748398): the server answers
// 503 payment_not_recorded with its words, which the card shows as they are, never an object or another fallback.
const NOT_STARTED = "Your payment didn't start, because we couldn't save a record of it. You haven't been charged. Wait a minute, refresh your bills and try again. If it happens again, contact whoever sent the bill.";
const HELD = "You haven't been charged. This bill is on hold while its record is checked. Contact whoever sent the bill.";
const notRecorded = (held) => ({ response: { status: 503, data: { detail: { code: "payment_not_recorded", message: held ? HELD : NOT_STARTED, held } } } });

test.each([[false, NOT_STARTED], [true, HELD]])("a trainer payment whose record couldn't be saved says so in the server's words (held %s)", async (held, said) => {
 const payable={...row,financial_projection:{collectable:true,remaining_service_amount_cents:30000,quote:{buyer_price_cents:32100,proceeds_cents:30000,platform_service_fee_cents:2100}}};
 api.get.mockImplementation((url)=>Promise.resolve({data:String(url).includes('payment-preview')
   ?{invoice_id:'invoice',collectable:true,collection_hold:null,financial_projection:payable.financial_projection,payment_options:{status:'ready',rails:[{rail:'card',label:'Card',discount_bps:0}]}}
   :[payable]}));
 api.post.mockRejectedValue(notRecorded(held));
 render(<TrainerPayerInvoices/>);
 await userEvent.click(await screen.findByRole('button',{name:'Review payment'}));
 await userEvent.click(await screen.findByRole('button',{name:'Continue to secure payment'}));
 expect(await screen.findByRole('alert')).toHaveTextContent(said);
 expect(screen.getByRole('alert').textContent).toBe(said);
});
