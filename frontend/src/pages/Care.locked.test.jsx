// FF-09-R009: when the signed-in account changes under the page, Care drops the day and asks for a fresh sign-in.
import React from 'react';
import {render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'groom-1',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),put:jest.fn()},activeBarn:{get:()=>'barn'}}));
jest.mock('../hooks/useCareRead',()=>{
  const React=require('react');
  return (onLock)=>{
    React.useEffect(()=>{onLock();},[]);  // eslint-disable-line react-hooks/exhaustive-deps
    return React.useCallback(()=>new Promise(()=>{}),[]);
  };
});
import Care from './Care';

test('a changed account says sign in again, not that care is off or refused',async()=>{
  render(<MemoryRouter initialEntries={['/care']}><Care/></MemoryRouter>);
  expect(await screen.findByRole('status')).toHaveTextContent('Sign in again to view care.');
  expect(screen.queryByTestId('unavailable-state')).toBeNull();
});
