// FF-06-R007: a waiting request whose notice state was never kept (a commit whose answer was lost, a restart) reads as
// not told, with words that say only what is known: nobody can confirm the owner was told.
import React from 'react';
import {render,screen} from '@testing-library/react';
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),fmtDate:(s)=>String(s).slice(0,10)}));
import { NotNotified } from './IdentityRequestReceipt';

test('a request whose notice state was never kept says it could not be confirmed, and offers the retry', () => {
  render(<NotNotified row={{id:'r1',status:'pending',notification:{state:'not_notified',reason:'never_kept'}}} onRetry={() => {}} />);
  expect(screen.getByTestId('identity-not-notified-r1')).toHaveTextContent("We couldn't confirm the owner was told. Try again.");
  expect(screen.getByTestId('identity-notify-r1')).toHaveTextContent('Try notifying again');
});
