import React from 'react';
import {render,screen} from '@testing-library/react';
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
