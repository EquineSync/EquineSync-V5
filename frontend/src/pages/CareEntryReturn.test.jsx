// FF-09-R009 / FF-08-R009: a refused horse says so safely with a way home; the roster search survives Back; the
// "not available for your role" page has a permitted home link.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {Link,MemoryRouter,Route,Routes,useLocation} from 'react-router-dom';
import {NavigationOriginTracker,resetNavigationOrigins} from '../lib/navigationOrigin';
let mockActor={id:'groom-1',role:'groom',barn_id:'barn',email:'g@x.test'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn(),put:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
jest.mock('../lib/useSubscriptionUsage',()=>({useSubscriptionUsage:()=>({usage:null,refresh:jest.fn()})}));
jest.mock('../components/UsageMeter',()=>({UsageMeter:()=>null}));
jest.mock('../components/QuickAddSheet',()=>()=>null);
jest.mock('./CareLedgerTab',()=>({__esModule:true,default:()=>null,VisibilityTemplateDrawer:()=>null}));
import {api} from '../lib/api';
import HorseProfile from './HorseProfile';
import Forbidden from './Forbidden';

const err=(status)=>Object.assign(new Error('x'),{response:{status}});
const Where=()=>{const l=useLocation();return <div data-testid="where">{l.pathname+l.search}</div>;};
beforeEach(()=>{jest.clearAllMocks();resetNavigationOrigins();});

test('a horse that is not this person\'s to see: a safe state and a way home, never "Loading" for ever',async()=>{
  api.get.mockImplementation(()=>Promise.reject(err(404)));
  render(<MemoryRouter initialEntries={['/horses/h-x?tab=care']}><Routes><Route path="/horses/:id" element={<HorseProfile/>}/></Routes></MemoryRouter>);
  expect(await screen.findByTestId('unavailable-state')).toHaveTextContent("This horse isn't available to you");
  expect(screen.getByTestId('unavailable-home').getAttribute('href')).toBeTruthy();
  expect(screen.queryByText('Loading…')).toBeNull();
});

test('the roster search lives in the address, so Back from a horse returns to the same list',async()=>{
  const Horses=require('./Horses').default;
  api.get.mockImplementation((url)=>Promise.resolve({data:url.startsWith('/horses/owner-options')?[]:[{id:'h1',name:'Juniper',breed:'Arab',status:'active'}]}));
  render(<MemoryRouter initialEntries={['/horses?q=jun']}><Routes><Route path="/horses" element={<><Horses/><Where/></>}/></Routes></MemoryRouter>);
  const box=await screen.findByTestId('horse-search');
  expect(box).toHaveValue('jun');
  fireEvent.change(box,{target:{value:'juniper'}});
  expect(box).toHaveValue('juniper');  // the box keeps each keystroke at once; the address follows
  await waitFor(()=>expect(screen.getByTestId('where')).toHaveTextContent('/horses?q=juniper'));
});

test('the role-gated page offers a permitted home link',()=>{
  render(<MemoryRouter><Forbidden/></MemoryRouter>);
  expect(screen.getByTestId('forbidden-home').getAttribute('href')).toBeTruthy();
});


test('a horse that fails to load for another reason says so and can be tried again',async()=>{
  api.get.mockImplementation(()=>Promise.reject(err(500)));
  render(<MemoryRouter initialEntries={['/horses/h-y']}><Routes><Route path="/horses/:id" element={<HorseProfile/>}/></Routes></MemoryRouter>);
  const retry=await screen.findByTestId('horse-retry');
  const before=api.get.mock.calls.filter(([u])=>u==='/horses/h-y').length;
  fireEvent.click(retry);
  await waitFor(()=>expect(api.get.mock.calls.filter(([u])=>u==='/horses/h-y').length).toBe(before+1));
});


test('Back on a horse opened from the Care home returns to the same Care list',async()=>{
  api.get.mockImplementation(()=>Promise.reject(err(404)));
  render(<MemoryRouter initialEntries={['/care?view=location&date=2026-10-30']}>
    <NavigationOriginTracker identity="groom-1:groom"/>
    <Routes>
      <Route path="/care" element={<Link to="/horses/h-x?tab=care#care-history">Comet</Link>}/>
      <Route path="/horses/:id" element={<HorseProfile/>}/>
    </Routes><Where/></MemoryRouter>);
  fireEvent.click(screen.getByText('Comet'));
  const back=await screen.findByTestId('app-back');
  expect(back).toHaveAttribute('href','/care?view=location&date=2026-10-30');
  fireEvent.click(back);
  await waitFor(()=>expect(screen.getByTestId('where')).toHaveTextContent('/care?view=location&date=2026-10-30'));
});
