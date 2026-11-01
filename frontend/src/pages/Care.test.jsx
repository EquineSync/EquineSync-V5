// FF-09-R009: the Care home groups the day's care work; the choice and the day live in the address.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter,Route,Routes,useLocation} from 'react-router-dom';
let mockActor={id:'groom-1',role:'groom',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),put:jest.fn(()=>Promise.resolve({data:{}}))},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import Care from './Care';

const Where=()=>{const l=useLocation();return <div data-testid="where">{l.pathname+l.search}</div>;};
const page=(entry='/care')=>render(<MemoryRouter initialEntries={[entry]}><Routes><Route path="/care" element={<><Care/><Where/></>}/></Routes></MemoryRouter>);
const view={view:'horse',date:'2026-11-01',groups:[{key:'horse:h1',label:'Comet',kind:'horse',horse_id:'h1',occurrence_ids:['t1']}],
  occurrences:{t1:{id:'t1',title:'AM feed',status:'completed',scheduled_at:'2026-11-01T12:00:00Z'}}};
const err=(status)=>Object.assign(new Error('x'),{response:{status}});
beforeEach(()=>jest.clearAllMocks());

const route=(v)=>api.get.mockImplementation((url)=>Promise.resolve({data:url==='/horses'?[{id:'h1',name:'Comet'},{id:'h2',name:'Juno'}]:v}));

test('groups the day and links each horse to its care plan and care history',async()=>{
  route(view);
  page();
  expect(await screen.findByTestId('care-group-horse:h1')).toHaveTextContent('AM feed');
  expect(screen.getByTestId('care-plan-link-h1')).toHaveAttribute('href','/horses/h1?tab=care#care-plan');
  expect(screen.getByTestId('care-history-link-h1')).toHaveAttribute('href','/horses/h1?tab=care#care-history');
});

test('the view and the day are kept in the address, so Back returns to the same list',async()=>{
  route(view);
  page('/care?view=location&date=2026-10-30');
  await screen.findByTestId('care-group-horse:h1');
  expect(api.get).toHaveBeenCalledWith('/care/views',expect.objectContaining({params:{view:'location',date:'2026-10-30'}}));
  fireEvent.click(screen.getByTestId('care-view-assignee'));
  expect(screen.getByTestId('care-view-assignee')).toHaveAttribute('aria-selected','true');  // follows the click at once
  await waitFor(()=>expect(screen.getByTestId('where')).toHaveTextContent('/care?view=assignee&date=2026-10-30'));
  expect(api.put).toHaveBeenCalledWith('/care/views/preference',{view:'assignee'});
});

test('switched off or refused: a safe unavailable state with a way home, and no records',async()=>{
  for(const [status,text] of [[404,'Care views are not switched on yet'],[403,"This isn't available to you"]]){
    api.get.mockRejectedValueOnce(err(status));
    const {unmount}=page();
    expect(await screen.findByTestId('unavailable-state')).toHaveTextContent(text);
    expect(screen.getByTestId('unavailable-home')).toHaveAttribute('href');
    expect(screen.queryByTestId('care-group-horse:h1')).toBeNull();
    unmount();
  }
});


test('by location, each task names its horses with a link to their history and any planned or stale place',async()=>{
  route({view:'location',date:'2026-11-01',groups:[{key:'location:pasture:North',label:'North',kind:'pasture',occurrence_ids:['t2'],
    planned_for_horse:{h2:{pasture:'South',status:'planned'}},stale_for_horse:{h1:{reason:'turnout end time has passed'}}}],
    occurrences:{t2:{id:'t2',title:'Check rugs',status:'cancelled',outcome:'partially_done',linked_horse_ids:['h1','h2']}}});
  page('/care?view=location');
  const row=await screen.findByTestId('care-occurrence-t2');
  await waitFor(()=>expect(screen.getByTestId('care-occurrence-horse-t2-h1')).toHaveAttribute('href','/horses/h1?tab=care#care-history'));
  expect(row).toHaveTextContent('planned: South');
  expect(row).toHaveTextContent('location may be out of date');
  expect(row).toHaveTextContent('Cancelled · partially done');
});
