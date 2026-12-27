// FF-06-R003 (Q7, Q8): each entry says who did it and who recorded it where the server names them, and opens its
// record where its page says one is shown.
import React from 'react';
import {render,screen,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
let mockActor={id:'mgr',role:'barn_manager',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import CuratedTimeline from './CuratedTimeline';
const ev=(id,extra={})=>({id,subject_horse_ids:['horse'],event_type:'task.completed',category:'feed',occurred_at:'2026-10-31T12:00:00Z',
  payload_snapshot:{title:`Feed ${id}`,outcome:'done'},...extra});
const row=async(id)=>(await screen.findByText(`Feed ${id} completed`)).closest('li');

test('one person reads By, two read Done by and Recorded by, and the system names nobody',async()=>{
  api.get.mockResolvedValue({data:{items:[ev('one',{people:{by:'Olive Hart'}}),ev('two',{people:{done_by:'Sam Lee',recorded_by:'Olive Hart'}}),
    ev('sys'),ev('kept',{people:{recorded_by:'Olive Hart'}})]}});
  render(<CuratedTimeline horseId='horse' ownerView={false}/>);
  expect(within(await row('one')).getByText('By Olive Hart')).toBeInTheDocument();
  expect(within(await row('two')).getByText('Done by Sam Lee · Recorded by Olive Hart')).toBeInTheDocument();
  expect(within(await row('sys')).queryByText(/By |Recorded by/)).not.toBeInTheDocument();
  expect(within(await row('kept')).getByText('Recorded by Olive Hart')).toBeInTheDocument();
});

test('a malformed people value names nobody and the list still reads',async()=>{
  api.get.mockResolvedValue({data:{items:[ev('a',{people:'Olive'}),ev('b',{people:{by:7,done_by:['x']}}),ev('c',{people:{by:'  '}})]}});
  render(<CuratedTimeline horseId='horse' ownerView={false}/>);
  for(const id of ['a','b','c']) expect(within(await row(id)).queryByText(/By |Recorded by/)).not.toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test('an entry opens its record where the page gives one, and only there',async()=>{
  api.get.mockResolvedValue({data:{items:[ev('vet',{category:'vet'}),ev('feed')]}});
  const recordLink=jest.fn((item)=>item.category==='vet'?'/horses/horse?tab=health':null);
  render(<MemoryRouter><CuratedTimeline horseId='horse' ownerView={false} recordLink={recordLink}/></MemoryRouter>);
  const vet=(await screen.findByText(/^Feed vet/)).closest('li');
  expect(within(vet).getByRole('link',{name:'Open Record'})).toHaveAttribute('href','/horses/horse?tab=health');
  expect(within(await row('feed')).queryByRole('link')).not.toBeInTheDocument();
  expect(recordLink).toHaveBeenCalledWith(expect.objectContaining({id:'vet'}));
});

test('with no page links an entry offers none',async()=>{
  api.get.mockResolvedValue({data:{items:[ev('vet',{category:'vet'})]}});
  render(<CuratedTimeline horseId='horse' ownerView={false}/>);
  await screen.findByText(/^Feed vet/);
  expect(screen.queryByTestId('timeline-open-record')).not.toBeInTheDocument();
});
