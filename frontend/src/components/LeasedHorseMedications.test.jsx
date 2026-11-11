// Founder answer 11, 9 Nov 2026: an active lessee sees the medication list and the medication given list.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'lessee',role:'rider',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import LeasedHorseMedications from './LeasedHorseMedications';

const err=(status)=>Object.assign(new Error('x'),{response:{status}});
let grantNo=0;
const at=(id,name,extra={})=>({id:`g-${id}-${++grantNo}`,barn_id:'barn',horse_id:id,horse:{id,name,barn_id:'barn'},...extra});
const grants={items:[at('h1','Bella'),
                     at('h2','Pending Pete',{awaiting_agreement:true}),
                     at('h1','Bella')]};  // a second grant on one horse: one block
const meds={items:[{id:'m1',name:'Bute',dosage:'1g',route:'oral',frequency:'pm',times:['18:00'],notes:'With feed'}]};
const doses={items:[{id:'c1',kind:'medication',medication:'Bute',dose:'2',unit:'g',outcome:'done',given_at:'2026-11-09T08:00:00Z',
                     given_by:{name:'Gina Groom',profile_type:'Groom'}}]};
const route=({g=grants,m=meds,d=doses}={})=>api.get.mockImplementation((path)=>{
  const v=path==='/me/leasee-grants'?g:path.includes('/lessee-medications')?m:path.includes('/medications-given')?d:err(404);
  return v instanceof Error?Promise.reject(v):Promise.resolve({data:v});
});
beforeEach(()=>jest.clearAllMocks());

test('an active lease shows both lists for its horse, once',async()=>{
  route();
  render(<LeasedHorseMedications/>);
  expect(await screen.findByTestId('lessee-medication-m1')).toHaveTextContent('Bute');
  expect(screen.getByTestId('lessee-medication-m1')).toHaveTextContent('Dose: 1g');
  expect(screen.getByTestId('lessee-medication-m1')).toHaveTextContent('Times: 18:00');
  expect(screen.getByTestId('lessee-medication-m1')).toHaveTextContent('Notes: With feed');
  expect(await screen.findByTestId('owner-dose-c1')).toHaveTextContent('Gina Groom, Groom');
  expect(screen.getAllByTestId('leased-horse-h1')).toHaveLength(1);
  expect(screen.queryByTestId('leased-horse-h2')).toBeNull();  // a lease not yet in effect
  expect(api.get).not.toHaveBeenCalledWith('/horse-ledger/h2/lessee-medications');
  expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/medications-given',expect.objectContaining({params:{days:30,limit:50}}));
});

test('no lease, or no lease read, shows nothing',async()=>{
  route({g:{items:[]}});
  const {container}=render(<LeasedHorseMedications/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/me/leasee-grants'));
  expect(container).toBeEmptyDOMElement();
  jest.clearAllMocks();
  route({g:err(500)});
  const second=render(<LeasedHorseMedications/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/me/leasee-grants'));
  expect(second.container).toBeEmptyDOMElement();
});

test('a list the server does not offer is left out; the given list switched off leaves the medication list',async()=>{
  route({d:err(404)});
  render(<LeasedHorseMedications/>);
  expect(await screen.findByTestId('lessee-medication-m1')).toBeInTheDocument();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/medications-given',expect.anything()));
  expect(screen.queryByTestId('lessee-medications-given-h1')).toBeNull();
});

test('a lease the server no longer reads (404) shows no medication list',async()=>{
  route({m:err(404),d:err(404)});
  render(<LeasedHorseMedications/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/lessee-medications'));
  expect(screen.queryByTestId('lessee-medication-list-h1')).toBeNull();
});

test('a failed read says so and can be tried again',async()=>{
  let calls=0;
  api.get.mockImplementation((path)=>{
    if(path==='/me/leasee-grants')return Promise.resolve({data:grants});
    if(path.includes('/lessee-medications'))return ++calls===1?Promise.reject(err(500)):Promise.resolve({data:meds});
    return Promise.reject(err(404));
  });
  render(<LeasedHorseMedications/>);
  fireEvent.click(await screen.findByRole('button',{name:'Try loading medications again'}));
  expect(await screen.findByTestId('lessee-medication-m1')).toBeInTheDocument();
});

test('only strings are shown',async()=>{
  route({m:{items:[{id:'m2',name:{x:1},dosage:5,notes:['PRIVATE'],times:'08:00'}]}});
  render(<LeasedHorseMedications/>);
  const row=await screen.findByTestId('lessee-medication-m2');
  expect(row).toHaveTextContent('Medication');
  expect(row).not.toHaveTextContent('PRIVATE');
  expect(row).not.toHaveTextContent('5');
});

test('a lease at another barn, or on a horse that has moved away, is not listed',async()=>{
  route({g:{items:[at('h3','Elsewhere',{barn_id:'barn-2',horse:{id:'h3',name:'Elsewhere',barn_id:'barn-2'}}),
                   at('h4','Moved',{horse:{id:'h4',name:'Moved',barn_id:'barn-2'}})]}});
  const {container}=render(<LeasedHorseMedications/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/me/leasee-grants'));
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test('each horse is a heading over its two lists',async()=>{
  route();
  render(<LeasedHorseMedications/>);
  expect(await screen.findByRole('heading',{level:3,name:'Bella'})).toBeInTheDocument();
  expect(await screen.findByRole('heading',{level:4,name:'Medications'})).toBeInTheDocument();
  expect(await screen.findByRole('heading',{level:4,name:'Medication and supplements given'})).toBeInTheDocument();
});
