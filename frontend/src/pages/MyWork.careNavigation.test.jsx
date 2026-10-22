import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),patch:jest.fn(),post:jest.fn()}}));
import {api} from '../lib/api';
import MyWork from './MyWork';
beforeEach(()=>{jest.clearAllMocks();api.get.mockResolvedValue({data:{tasks:[],shifts:[],handoffs:[],time_entries:[]}});api.patch.mockResolvedValue({data:{}});});
test('empty personal assignments have an ordinary separate entry to shared barn care',async()=>{
 render(<MemoryRouter><MyWork/></MemoryRouter>);await screen.findByText('No tasks assigned.');
 expect(screen.getByRole('link',{name:'Shared barn care'})).toHaveAttribute('href','/today');
 expect(screen.getByText(/Personal assignments appear here/)).toBeInTheDocument();
 expect(api.get).toHaveBeenCalledWith('/staff-portal/my-work');expect(api.post).not.toHaveBeenCalled();
});
test('personal assignments retain their own status endpoint without treating shared work as assigned',async()=>{
 api.get.mockResolvedValue({data:{tasks:[{id:'personal',data:{title:'Assigned tack check',status:'open'}}]}});
 render(<MemoryRouter><MyWork/></MemoryRouter>);await screen.findByText('Assigned tack check');
 fireEvent.click(screen.getByRole('button',{name:'Complete'}));
 await waitFor(()=>expect(api.patch).toHaveBeenCalledWith('/staff-portal/tasks/personal/status',{data:{status:'complete'}}));
 expect(screen.queryByText('No tasks assigned.')).not.toBeInTheDocument();
 expect(screen.getByRole('link',{name:'Shared barn care'})).toHaveAttribute('href','/today');
 expect(api.post).not.toHaveBeenCalled();
});
