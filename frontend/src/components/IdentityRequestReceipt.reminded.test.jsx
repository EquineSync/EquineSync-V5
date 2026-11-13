// Founder answer 18, part A: the requester's receipt says the barn reminded the owner.
import React from 'react';
import {render,screen} from '@testing-library/react';
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),fmtDate:(s)=>String(s).slice(0,10)}));
import IdentityRequestReceipt from './IdentityRequestReceipt';

test('a waiting request the barn reminded the owner about says so',()=>{
  render(<ul><IdentityRequestReceipt row={{id:'r1',status:'pending',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},
    reason:'Registry paper',created_at:'2026-11-09',notification:{state:'notified'},last_reminded_at:'2026-11-10T04:00:00Z',access:'current'}}/></ul>);
  expect(screen.getByTestId('identity-receipt-reminded-r1')).toHaveTextContent('The barn reminded the owner 2026-11-10.');
});
