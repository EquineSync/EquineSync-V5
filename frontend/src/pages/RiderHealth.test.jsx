import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import RiderHealth from './RiderHealth';
import RiderHealthCard from '../components/RiderHealthCard';
import {api} from '../lib/api';

// FF-48-R005 (lead, 9 Nov 2026; read-back plan part B): a rider sees their own ride readings back, turns a type off,
// and deletes by type. There is no way to turn a type on until the founder approves the consent wording. Synthetic
// data only; response shapes follow backend/routes/rider_health.py.
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},fmtDate:v=>v?String(v).slice(0,10):'—',fmtTime:v=>v?String(v).slice(11,16):'—',parseDate:v=>new Date(v),activeBarn:{get:()=>null}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'rider-1',role:'rider'}})}));

const TEXT={version:'rider-health-placeholder-v0',status:'placeholder_pending_legal_review',text:'PLACEHOLDER'};
const consents=(on)=>({consents:['workout','heart_rate','active_energy'].map(k=>({data_type:k,effective:on.includes(k),state:on.includes(k)?'grant':'revoke'}))});
const RIDE={id:'rhs_1',started_at:'2026-10-26T14:00:00+00:00',ended_at:'2026-10-26T14:20:30+00:00',
  sample_counts:{heart_rate:4,active_energy:2},missing_segments:[{from:'2026-10-26T14:10:00+00:00',to:'2026-10-26T14:15:00+00:00'}]};
const READINGS={truncated:false,collecting:{workout:true,heart_rate:false,active_energy:true},session:{...RIDE,duration_seconds:1230,
  summary:{heart_rate:{unit:'count/min',count:4,min:90,mean:120.2,max:150},active_energy:{unit:'kcal',count:2,total:19.8}},
  segments:[
    {id:'segment_0001',duration_seconds:600,readings_cut:false,readings:{heart_rate:[{at:'2026-10-26T14:01:00+00:00',value:110},{at:'2026-10-26T14:05:00+00:00',value:150},{at:'2026-10-26T14:09:00+00:00',value:131}]},
     summary:{heart_rate:{min:110,mean:130.3,max:150,count:3},active_energy:{total:19.8,count:2}}},
    {id:'segment_0002',duration_seconds:330,readings_cut:false,readings:{heart_rate:[{at:'2026-10-26T14:16:00+00:00',value:90}]},
     summary:{heart_rate:{min:90,mean:90,max:90,count:1}}}]}};

function routes({on=['workout','active_energy'],sessions=[RIDE],off=false,readings=READINGS,fail=null}={}){
  api.get.mockImplementation((url)=>{
    if(off) return Promise.reject({response:{status:404}});
    if(fail&&url===fail) return Promise.reject({response:{status:500}});
    if(url==='/rider-health/consent-text') return Promise.resolve({data:TEXT});
    if(url==='/rider-health/consents') return Promise.resolve({data:consents(on)});
    if(url==='/rider-health/sessions') return Promise.resolve({data:{sessions}});
    if(url==='/rider-health/sessions/rhs_1/readings') return Promise.resolve({data:readings});
    return Promise.reject(new Error('unexpected '+url));
  });
}
const page=()=>render(<MemoryRouter><RiderHealth/></MemoryRouter>);
const settle=()=>act(async()=>{await Promise.resolve();});
beforeEach(()=>{jest.clearAllMocks();});

test('with the switch off the page says so and the Settings card stays hidden after its check settles',async()=>{
  routes({off:true});
  page();
  expect(await screen.findByTestId('rider-health-unavailable')).toHaveTextContent('not available');
  const card=render(<MemoryRouter><RiderHealthCard/></MemoryRouter>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/rider-health/consent-text'));
  await settle();
  expect(card.queryByTestId('rider-health-card')).not.toBeInTheDocument();
});

test('the Settings card links to the page when the switch is on',async()=>{
  routes();
  render(<MemoryRouter><RiderHealthCard/></MemoryRouter>);
  expect(await screen.findByTestId('rider-health-link')).toHaveAttribute('href','/rider-health');
});

test('a failed first load is not "not available": it says so, shows nothing else, and can be retried',async()=>{
  routes({fail:'/rider-health/sessions'});
  page();
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
  expect(screen.queryByTestId('rider-health-unavailable')).not.toBeInTheDocument();
  expect(screen.queryByTestId('rider-health-choices')).not.toBeInTheDocument();
  expect(screen.queryByTestId('rider-health-rides')).not.toBeInTheDocument();
  routes();
  fireEvent.click(screen.getByRole('button',{name:'Try Again'}));
  expect(await screen.findByTestId('rider-health-rides')).toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test('choices show each state; turning one off sends a revoke; nothing turns a type on yet',async()=>{
  routes();
  api.post.mockResolvedValue({data:{}});
  page();
  const choices=await screen.findByTestId('rider-health-choices');
  expect(within(choices).getAllByText('On')).toHaveLength(2);
  expect(within(choices).getByText('Off')).toBeInTheDocument();
  expect(within(choices).getAllByRole('button').map(b=>b.textContent)).toEqual(['Turn Off','Turn Off']);
  expect(screen.getByTestId('rider-health-not-yet')).toHaveTextContent('will open for adults once the wording');
  expect(screen.getByText(/visible only to you, until you delete them/)).toBeInTheDocument();
  fireEvent.click(within(choices).getAllByRole('button',{name:'Turn Off'})[1]);
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  const [url,body]=api.post.mock.calls[0];
  expect(url).toBe('/rider-health/consents');
  expect(body).toMatchObject({data_type:'active_energy',action:'revoke',consent_text_version:null});
  expect(body.request_id).toMatch(/^[0-9a-f]{32}$/);
  expect(await screen.findByText(/Active energy is off\. EquineSync stops saving it now\./)).toBeInTheDocument();
});

test('with ride sessions off, heart rate and energy read as paused, not on',async()=>{
  routes({on:['heart_rate','active_energy']});
  page();
  const choices=await screen.findByTestId('rider-health-choices');
  expect(within(choices).getAllByText('On, paused while Ride sessions is off')).toHaveLength(2);
  expect(within(choices).queryByText('On')).not.toBeInTheDocument();
});

test('a ride shows plain numbers, its gap in words, one heart-rate line per part, and a table',async()=>{
  routes();
  page();
  const rides=await screen.findByTestId('rider-health-rides');
  expect(rides).toHaveTextContent('Heart rate and Active energy');
  expect(rides).toHaveTextContent('5 min not recorded');
  fireEvent.click(within(rides).getByRole('button'));
  const ride=await screen.findByTestId('rider-health-ride');
  const words='Heart rate: lowest 90, average 120.2, highest 150 beats per minute (4 readings).';
  expect(within(ride).getByTestId('rider-health-ride-summary')).toHaveTextContent(words);
  expect(within(ride).getByTestId('rider-health-ride-summary')).toHaveTextContent('Active energy: 19.8 kcal in total');
  expect(within(ride).getByRole('img')).toHaveAttribute('aria-label',words);
  const path=ride.querySelector('path');
  expect(path).toHaveClass('stroke-equine-navy');   // the look's navy, not a fixed colour
  expect(path).not.toHaveAttribute('stroke');
  expect(path.getAttribute('d').match(/M/g)).toHaveLength(1);   // part 1 is a line; the pause is not drawn through
  expect(within(ride).getAllByTestId('rider-health-hr-dot')).toHaveLength(1);   // part 2 has one reading: a dot
  expect(ride.querySelector('figcaption')).toHaveAttribute('aria-hidden','true');
  expect(within(ride).getByTestId('rider-health-stopped-note')).toHaveTextContent('Heart rate is not being saved now');
  fireEvent.click(within(ride).getByRole('button',{name:/show the numbers by part/i}));
  const table=within(ride).getByTestId('rider-health-ride-table');
  expect(table).toHaveTextContent('110 / 130.3 / 150');
  expect(table).toHaveTextContent('90 / 90 / 90');
  expect(table).toHaveTextContent('19.8 kcal');
  expect(screen.queryByText(/zone|score|normal|healthy/i)).not.toBeInTheDocument();
});

test('deleting asks first, takes focus, says it cannot be undone, and reports readings and rides',async()=>{
  routes();
  api.post.mockResolvedValue({data:{deleted:{samples:6,sessions:1},data_types:['workout']}});
  page();
  const del=await screen.findByTestId('rider-health-delete');
  fireEvent.click(within(del).getByRole('button',{name:'Delete ride sessions'}));
  const confirm=within(del).getByTestId('rider-health-delete-confirm');
  expect(confirm).toHaveTextContent('Delete all your ride sessions and every reading in them? This cannot be undone.');
  expect(within(confirm).getByRole('button',{name:'Keep Them'})).toHaveFocus();   // the safe choice: a double Enter keeps the data
  expect(api.post).not.toHaveBeenCalled();
  await act(async()=>{fireEvent.click(within(confirm).getByRole('button',{name:'Delete'}));});
  expect(api.post).toHaveBeenCalledWith('/rider-health/data/delete',expect.objectContaining({data_types:['workout']}));
  expect(await within(del).findByRole('status')).toHaveTextContent('Deleted. 6 readings and 1 ride removed.');
  await waitFor(()=>expect(within(del).getByRole('button',{name:'Delete ride sessions'})).toHaveFocus());
});

test('a failed delete deletes nothing and says so',async()=>{
  routes();
  api.post.mockRejectedValue({response:{status:500}});
  page();
  const del=await screen.findByTestId('rider-health-delete');
  fireEvent.click(within(del).getByRole('button',{name:'Delete heart rate'}));
  const keep=within(del).getByRole('button',{name:'Keep Them'});
  // While the delete is out both buttons are off. A browser drops focus from a button that turns off; jsdom keeps it, so
  // focus leaves Keep Them first: only the failure's own move (RiderHealth.jsx, the catch in run) can put it back.
  expect(keep).toHaveFocus();
  act(()=>keep.blur());
  expect(document.body).toHaveFocus();
  await act(async()=>{fireEvent.click(within(del).getByRole('button',{name:'Delete'}));});
  expect(await within(del).findByRole('alert')).toHaveTextContent('Nothing was deleted. Try again.');
  expect(within(del).queryByRole('status')).not.toBeInTheDocument();   // never a success line beside the failure
  await waitFor(()=>expect(keep).toHaveFocus());
});

test('a very long ride says only its first readings are shown',async()=>{
  routes({readings:{...READINGS,truncated:true}});
  page();
  fireEvent.click(within(await screen.findByTestId('rider-health-rides')).getByRole('button'));
  expect(await screen.findByText(/only its first readings are shown/)).toBeInTheDocument();
});

test('a failed reload after a change keeps what was shown, and an open ride refetches after a change',async()=>{
  routes();
  api.post.mockResolvedValue({data:{}});
  page();
  fireEvent.click(within(await screen.findByTestId('rider-health-rides')).getByRole('button'));
  await screen.findByTestId('rider-health-ride');
  const readingsCalls=()=>api.get.mock.calls.filter(([u])=>u==='/rider-health/sessions/rhs_1/readings').length;
  expect(readingsCalls()).toBe(1);
  fireEvent.click(within(screen.getByTestId('rider-health-choices')).getAllByRole('button',{name:'Turn Off'})[1]);
  await waitFor(()=>expect(readingsCalls()).toBe(2));          // the open ride shows the new state
  routes({fail:'/rider-health/consents'});
  fireEvent.click(within(screen.getByTestId('rider-health-choices')).getAllByRole('button',{name:'Turn Off'})[0]);
  expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  expect(screen.getByTestId('rider-health-choices')).toBeInTheDocument();   // kept, not replaced
  expect(screen.getByTestId('rider-health-rides')).toBeInTheDocument();
  // ...but the change itself shows: Ride sessions no longer reads "On" with a Turn Off button.
  const choices=screen.getByTestId('rider-health-choices');
  expect(within(choices).queryByText('On')).not.toBeInTheDocument();
  expect(within(choices).getAllByRole('button',{name:'Turn Off'})).toHaveLength(1);
});

test('a delete that went through shows at once, even when the reload after it fails',async()=>{
  routes();
  api.post.mockResolvedValue({data:{deleted:{samples:4},data_types:['heart_rate']}});
  page();
  const rides=await screen.findByTestId('rider-health-rides');
  expect(rides).toHaveTextContent('Heart rate and Active energy');
  routes({fail:'/rider-health/sessions'});
  const del=screen.getByTestId('rider-health-delete');
  fireEvent.click(within(del).getByRole('button',{name:'Delete heart rate'}));
  await act(async()=>{fireEvent.click(within(del).getByRole('button',{name:'Delete'}));});
  expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  expect(screen.getByTestId('rider-health-rides')).not.toHaveTextContent('Heart rate');
  expect(screen.getByTestId('rider-health-rides')).toHaveTextContent('Active energy');
  api.post.mockResolvedValue({data:{deleted:{samples:2,sessions:1},data_types:['workout']}});
  fireEvent.click(within(del).getByRole('button',{name:'Delete ride sessions'}));
  await act(async()=>{fireEvent.click(within(del).getByRole('button',{name:'Delete'}));});
  expect(await screen.findByTestId('rider-health-no-rides')).toBeInTheDocument();
});

test('one reading reads as one, a part still going says so, and a cut part says not all is shown',async()=>{
  const going={...RIDE,ended_at:null,state:'open'};
  const one={truncated:true,collecting:READINGS.collecting,session:{...going,duration_seconds:null,
    summary:{heart_rate:{unit:'count/min',count:1,min:90,mean:90,max:90}},
    segments:[{id:'segment_0001',state:'complete',ended_at:'2026-10-26T14:10:00+00:00',duration_seconds:600,readings_cut:true,readings:{},summary:{}},
              {id:'segment_0002',state:'open',ended_at:null,duration_seconds:null,readings_cut:false,readings:{heart_rate:[{at:'2026-10-26T14:16:00+00:00',value:90}]},
               summary:{heart_rate:{min:90,mean:90,max:90,count:1}}}]}};
  routes({sessions:[going],readings:one});
  page();
  const rides=await screen.findByTestId('rider-health-rides');
  expect(rides).toHaveTextContent('still recording');
  fireEvent.click(within(rides).getByRole('button'));
  const ride=await screen.findByTestId('rider-health-ride');
  expect(ride).toHaveTextContent('still recording');
  expect(ride).not.toHaveTextContent('length not recorded');
  expect(within(ride).getByTestId('rider-health-ride-summary')).toHaveTextContent('(1 reading).');
  fireEvent.click(within(ride).getByRole('button',{name:/show the numbers by part/i}));
  const table=within(ride).getByTestId('rider-health-ride-table');
  expect(table).toHaveTextContent('1 (not all shown)');
  expect(table).toHaveTextContent('10 min');
  expect(table).toHaveTextContent('still recording');
});

test('deleting one reading type reports readings only',async()=>{
  routes();
  api.post.mockResolvedValue({data:{deleted:{samples:4},data_types:['heart_rate']}});
  page();
  const del=await screen.findByTestId('rider-health-delete');
  fireEvent.click(within(del).getByRole('button',{name:'Delete heart rate'}));
  await act(async()=>{fireEvent.click(within(del).getByRole('button',{name:'Delete'}));});
  expect(await within(del).findByRole('status')).toHaveTextContent(/^Deleted\. 4 readings removed\.$/);
});

test('turning off is disabled while it is in flight',async()=>{
  routes();
  let finish;
  api.post.mockImplementation(()=>new Promise((resolve)=>{finish=resolve;}));
  page();
  const choices=await screen.findByTestId('rider-health-choices');
  fireEvent.click(within(choices).getAllByRole('button',{name:'Turn Off'})[0]);
  expect(within(choices).getByRole('button',{name:'Turning Off…'})).toBeDisabled();
  fireEvent.click(within(choices).getByRole('button',{name:'Turning Off…'}));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async()=>{finish({data:{}});});
});

test('the Settings card shows only when the check succeeds: a server error or no network hides it',async()=>{
  // Lead, 11 Nov 2026: a failure is not "on"; the page itself explains errors to someone who opens it.
  for (const failure of [{response:{status:500}},{request:{}}]){
    api.get.mockReset();
    api.get.mockRejectedValue(failure);
    const card=render(<MemoryRouter><RiderHealthCard/></MemoryRouter>);
    await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/rider-health/consent-text'));
    await settle();
    expect(card.queryByTestId('rider-health-card')).not.toBeInTheDocument();
    card.unmount();
  }
});

test('a closed ride never reads as still recording, even for a part it closed without an end time',async()=>{
  // close_session marks an open part "partial" and leaves its end empty.
  const closed={truncated:false,collecting:READINGS.collecting,session:{...RIDE,state:'closed',duration_seconds:null,summary:{},
    segments:[{id:'segment_0001',state:'partial',ended_at:null,duration_seconds:null,readings_cut:false,readings:{},summary:{}}]}};
  routes({readings:closed});
  page();
  fireEvent.click(within(await screen.findByTestId('rider-health-rides')).getByRole('button'));
  const ride=await screen.findByTestId('rider-health-ride');
  fireEvent.click(within(ride).getByRole('button',{name:/show the numbers by part/i}));
  expect(ride).not.toHaveTextContent('still recording');
  expect(within(ride).getByTestId('rider-health-ride-table')).toHaveTextContent('length not recorded');
  expect(ride.querySelector('p')).toHaveTextContent('length not recorded');
});

test('an older reload that finishes late does not bring deleted rides back',async()=>{
  routes();
  page();
  await screen.findByTestId('rider-health-rides');
  let releaseOld;
  const oldSessions=new Promise((resolve)=>{releaseOld=()=>resolve({data:{sessions:[RIDE]}});});
  const base=api.get.getMockImplementation();
  api.get.mockImplementation((url)=>url==='/rider-health/sessions'?oldSessions:base(url));
  api.post.mockResolvedValue({data:{}});
  fireEvent.click(within(screen.getByTestId('rider-health-choices')).getAllByRole('button',{name:'Turn Off'})[1]);   // reload 1 waits
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  api.get.mockImplementation((url)=>url==='/rider-health/sessions'?Promise.resolve({data:{sessions:[]}}):base(url));
  api.post.mockResolvedValue({data:{deleted:{samples:6,sessions:1},data_types:['workout']}});
  const del=screen.getByTestId('rider-health-delete');
  fireEvent.click(within(del).getByRole('button',{name:'Delete ride sessions'}));
  await act(async()=>{fireEvent.click(within(del).getByRole('button',{name:'Delete'}));});
  expect(await screen.findByTestId('rider-health-no-rides')).toBeInTheDocument();
  await act(async()=>{releaseOld();await Promise.resolve();});   // the older reload lands last
  expect(screen.getByTestId('rider-health-no-rides')).toBeInTheDocument();
});
