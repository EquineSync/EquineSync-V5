// Founder answer 11, 9 Nov 2026: an active lessee sees the medication list and the medication given list.
import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter,useNavigate} from 'react-router-dom';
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
// The rider dashboard, where this block lives; a link from a notice adds #leased-horse-<id>.
let go;
const Nav=()=>{go=useNavigate();return null;};
const show=(at='/dashboard/rider')=>render(<MemoryRouter initialEntries={[at]}><Nav/><LeasedHorseMedications/></MemoryRouter>);

test('an active lease shows both lists for its horse, once',async()=>{
  route();
  show();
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
  const {container}=show();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/me/leasee-grants'));
  expect(container).toBeEmptyDOMElement();
  jest.clearAllMocks();
  route({g:err(500)});
  const second=show();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/me/leasee-grants'));
  expect(second.container).toBeEmptyDOMElement();
});

test('a list the server does not offer is left out; the given list switched off leaves the medication list',async()=>{
  route({d:err(404)});
  show();
  expect(await screen.findByTestId('lessee-medication-m1')).toBeInTheDocument();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/horse-ledger/h1/medications-given',expect.anything()));
  expect(screen.queryByTestId('lessee-medications-given-h1')).toBeNull();
});

test('a lease the server no longer reads (404) shows no medication list',async()=>{
  route({m:err(404),d:err(404)});
  show();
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
  show();
  fireEvent.click(await screen.findByRole('button',{name:'Try loading medications again'}));
  expect(await screen.findByTestId('lessee-medication-m1')).toBeInTheDocument();
});

test('only strings are shown',async()=>{
  route({m:{items:[{id:'m2',name:{x:1},dosage:5,notes:['PRIVATE'],times:'08:00'}]}});
  show();
  const row=await screen.findByTestId('lessee-medication-m2');
  expect(row).toHaveTextContent('Medication');
  expect(row).not.toHaveTextContent('PRIVATE');
  expect(row).not.toHaveTextContent('5');
});

test('a lease at another barn, or on a horse that has moved away, is not listed',async()=>{
  route({g:{items:[at('h3','Elsewhere',{barn_id:'barn-2',horse:{id:'h3',name:'Elsewhere',barn_id:'barn-2'}}),
                   at('h4','Moved',{horse:{id:'h4',name:'Moved',barn_id:'barn-2'}})]}});
  const {container}=show();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/me/leasee-grants'));
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test('each horse is a heading over its two lists',async()=>{
  route();
  show();
  expect(await screen.findByRole('heading',{level:3,name:'Bella'})).toBeInTheDocument();
  expect(await screen.findByRole('heading',{level:4,name:'Medications'})).toBeInTheDocument();
  expect(await screen.findByRole('heading',{level:4,name:'Medication and supplements given'})).toBeInTheDocument();
});

// The lead's B12 ruling: a rider-role lessee asks for a care change from their leased horse's entry, with the same
// Request a change as the owner's horse pages, shown only where the services read answers (backend/core/
// care_owner_requests.py: offered_services runs the same check as sending; a lessee's list holds their own requests).
const LIST='/horses/h1/care-requests', SERVICES='/horses/h1/care-requests/services';
const careRoute=(care)=>api.get.mockImplementation((path)=>{
  if(path in care){const v=care[path];return v instanceof Error?Promise.reject(v):Promise.resolve({data:v});}
  const v=path==='/me/leasee-grants'?grants:path.includes('/lessee-medications')?meds:path.includes('/medications-given')?doses:err(404);
  return v instanceof Error?Promise.reject(v):Promise.resolve({data:v});
});

test('a rider-role lessee whose lease grants care requests is offered Request a change under that horse, told the owner is told too',async()=>{
  careRoute({[LIST]:{items:[]},[SERVICES]:{items:[{catalog_item_id:'svc-clip',description:'Body clip',listed_amount:85}],asking_as:'lessee'}});
  show();
  const horse=await screen.findByTestId('leased-horse-h1');
  expect(await within(horse).findByRole('heading',{level:4,name:'Request a change'})).toBeInTheDocument();
  expect(within(horse).getByTestId('owner-change-request-lessee')).toHaveTextContent("You're asking as this horse's lessee.");
  expect(within(horse).getByRole('heading',{level:4,name:'Change requests'})).toBeInTheDocument();
  expect(screen.getByRole('heading',{level:2,name:'Medication for horses you lease'})).toBeInTheDocument();
  // Every reader here is a lessee: their list holds only their own requests, never a visibility change.
  expect(within(horse).getByTestId('owner-change-request-list-note')).toHaveTextContent('Care changes and services you asked for with Request a change.');
  expect(horse).toHaveAttribute('id','leased-horse-h1');   // where the requester's notices open
});

test("a lessee's list note stays a lessee's while the services read fails: every reader here is a lessee",async()=>{
  careRoute({[LIST]:{items:[]},[SERVICES]:err(500)});
  show();
  const horse=await screen.findByTestId('leased-horse-h1');
  expect(await within(horse).findByTestId('owner-change-requests-asking-failed')).toBeInTheDocument();
  expect(within(horse).getByTestId('owner-change-request-list-note')).toHaveTextContent('Care changes and services you asked for with Request a change.');
});

test("a lessee's failed list names no visibility requests: a lessee can't ask for one, even with the services read failing too",async()=>{
  careRoute({[LIST]:err(500),[SERVICES]:err(500)});   // every reader here is a lessee: the services read isn't needed to know it
  show();
  const failed=await within(await screen.findByTestId('leased-horse-h1')).findByTestId('owner-change-requests-failed');
  expect(within(failed).getByRole('alert')).toHaveTextContent('Your care change and service requests could not be loaded for this horse. Try again in a moment.');
  expect(failed).not.toHaveTextContent('visibility');
});

test('a rider-role lessee whose lease does not grant care requests sees no Request a change and no list',async()=>{
  careRoute({[LIST]:err(404),[SERVICES]:err(403)});
  show();
  expect(await screen.findByTestId('lessee-medication-m1')).toBeInTheDocument();
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith(SERVICES,expect.anything()));
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith(LIST,expect.anything()));
  const horse=screen.getByTestId('leased-horse-h1');
  expect(within(horse).queryByTestId('owner-change-requests')).toBeNull();
  expect(within(horse).queryByTestId('owner-change-request-list')).toBeNull();
  expect(within(horse).queryByRole('alert')).toBeNull();
});

test("a notice's link lands on its horse's entry once the entry shows, and again each time it is followed",async()=>{
  const scroll=jest.fn(); const before=Element.prototype.scrollIntoView; Element.prototype.scrollIntoView=scroll;
  try{
    route();
    show('/dashboard/rider#leased-horse-h1');
    await screen.findByTestId('leased-horse-h1');
    await waitFor(()=>expect(scroll).toHaveBeenCalledTimes(1));
    expect(scroll.mock.instances[0]).toBe(screen.getByTestId('leased-horse-h1'));
    act(()=>go('/dashboard/rider#leased-horse-h1'));   // the bell's link again, on the same page
    await waitFor(()=>expect(scroll).toHaveBeenCalledTimes(2));
    expect(scroll.mock.instances[1]).toBe(screen.getByTestId('leased-horse-h1'));
  }finally{Element.prototype.scrollIntoView=before;}
});

test('a link to a horse that is not listed here lands nowhere',async()=>{
  const scroll=jest.fn(); const before=Element.prototype.scrollIntoView; Element.prototype.scrollIntoView=scroll;
  try{
    route();
    show('/dashboard/rider#leased-horse-h9');
    await screen.findByTestId('leased-horse-h1');
    await act(()=>new Promise((resolve)=>setTimeout(resolve,0)));
    expect(scroll).not.toHaveBeenCalled();
  }finally{Element.prototype.scrollIntoView=before;}
});

test('two leased horses each get their own Request a change and list, with headings that name only their own section',async()=>{
  const two={items:[at('h1','Bella'),at('h5','Comet')]};
  const care={'/horses/h1/care-requests':{items:[]},'/horses/h5/care-requests':{items:[]},
    '/horses/h1/care-requests/services':{items:[],asking_as:'lessee'},'/horses/h5/care-requests/services':{items:[],asking_as:'lessee'}};
  api.get.mockImplementation((path)=>{
    if(path in care)return Promise.resolve({data:care[path]});
    const v=path==='/me/leasee-grants'?two:path.includes('/lessee-medications')?meds:path.includes('/medications-given')?doses:err(404);
    return v instanceof Error?Promise.reject(v):Promise.resolve({data:v});
  });
  show();
  const lists=await screen.findAllByTestId('owner-change-request-list');
  expect(lists).toHaveLength(2);
  const ids=lists.map((list)=>list.getAttribute('aria-labelledby'));
  expect(new Set(ids).size).toBe(2);
  lists.forEach((list,i)=>{
    const heading=document.getElementById(ids[i]);
    expect(list.contains(heading)).toBe(true);
    expect(heading).toHaveTextContent('Change requests');
  });
});
