import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import RiderHealth from './RiderHealth';
import RiderHealthCard from '../components/RiderHealthCard';
import {api} from '../lib/api';

// FF-48-R005 (lead, 9 Nov 2026; read-back plan part B): a rider sees their own ride readings back, turns a type off,
// and deletes by type. Turning a type on waits for the founder's approved consent wording. Synthetic data only.
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},fmtDate:v=>v?String(v).slice(0,10):'—',fmtTime:v=>v?String(v).slice(11,16):'—',parseDate:v=>new Date(v),activeBarn:{get:()=>null}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'rider-1',role:'rider'}})}));

const TEXT={version:'rider-health-placeholder-v0',status:'placeholder_pending_legal_review',text:'PLACEHOLDER'};
const CONSENTS={consents:[
  {data_type:'workout',effective:true,state:'grant'},
  {data_type:'heart_rate',effective:false,state:'revoke'},
  {data_type:'active_energy',effective:true,state:'grant'}]};
const RIDE={id:'rhs_1',started_at:'2026-10-26T14:00:00+00:00',ended_at:'2026-10-26T14:20:30+00:00',
  sample_counts:{heart_rate:4,active_energy:2},missing_segments:[{from:'2026-10-26T14:10:00+00:00',to:'2026-10-26T14:15:00+00:00'}]};
const READINGS={truncated:false,collecting:{workout:true,heart_rate:false,active_energy:true},session:{...RIDE,duration_seconds:1230,
  summary:{heart_rate:{unit:'count/min',count:4,min:90,mean:120.2,max:150},active_energy:{unit:'kcal',count:2,total:19.8}},
  segments:[
    {id:'segment_0001',duration_seconds:600,readings_cut:false,readings:{heart_rate:[{at:'2026-10-26T14:01:00+00:00',value:110},{at:'2026-10-26T14:05:00+00:00',value:150},{at:'2026-10-26T14:09:00+00:00',value:131}]},
     summary:{heart_rate:{min:110,mean:130.3,max:150,count:3},active_energy:{total:19.8,count:2}}},
    {id:'segment_0002',duration_seconds:330,readings_cut:false,readings:{heart_rate:[{at:'2026-10-26T14:16:00+00:00',value:90}]},
     summary:{heart_rate:{min:90,mean:90,max:90,count:1}}}]}};

function routes({text=TEXT,consents=CONSENTS,sessions=[RIDE],off=false}={}){
  api.get.mockImplementation((url)=>{
    if(off) return Promise.reject({response:{status:404}});
    if(url==='/rider-health/consent-text') return Promise.resolve({data:text});
    if(url==='/rider-health/consents') return Promise.resolve({data:consents});
    if(url==='/rider-health/sessions') return Promise.resolve({data:{sessions}});
    if(url==='/rider-health/sessions/rhs_1/readings') return Promise.resolve({data:READINGS});
    return Promise.reject(new Error('unexpected '+url));
  });
}
const page=()=>render(<MemoryRouter><RiderHealth/></MemoryRouter>);
beforeEach(()=>{jest.clearAllMocks();});

test('with the switch off the page says so and the Settings card stays hidden',async()=>{
  routes({off:true});
  page();
  expect(await screen.findByTestId('rider-health-unavailable')).toHaveTextContent('not available');
  const card=render(<MemoryRouter><RiderHealthCard/></MemoryRouter>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/rider-health/consent-text'));
  expect(card.queryByTestId('rider-health-card')).not.toBeInTheDocument();
});

test('the Settings card links to the page when the switch is on',async()=>{
  routes();
  render(<MemoryRouter><RiderHealthCard/></MemoryRouter>);
  expect(await screen.findByTestId('rider-health-link')).toHaveAttribute('href','/rider-health');
});

test('choices show each state; turning one off works; turning on waits for the approved wording',async()=>{
  routes();
  api.post.mockResolvedValue({data:{}});
  page();
  const choices=await screen.findByTestId('rider-health-choices');
  expect(within(choices).getAllByText('On')).toHaveLength(2);
  expect(within(choices).getByText('Off')).toBeInTheDocument();
  expect(within(choices).queryByRole('button',{name:/turn on/i})).not.toBeInTheDocument();
  expect(screen.getByTestId('rider-health-not-yet')).toHaveTextContent('once the wording');
  expect(screen.getByText(/visible only to you, until you delete them/)).toBeInTheDocument();
  fireEvent.click(within(choices).getAllByRole('button',{name:'Turn off'})[1]);
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/rider-health/consents',expect.objectContaining({data_type:'active_energy',action:'revoke'})));
  expect(await screen.findByText(/Active energy is off\. EquineSync stops saving it now\./)).toBeInTheDocument();
});

test('a ride shows plain numbers, its gap in words, a heart-rate line with a text equivalent, and a table',async()=>{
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
  expect(ride.querySelector('path')).toHaveAttribute('stroke','#2E3448');
  // Heart rate is off but its readings still show, with the reason in words.
  expect(within(ride).getByTestId('rider-health-stopped-note')).toHaveTextContent('Heart rate is off');
  fireEvent.click(within(ride).getByRole('button',{name:/show the numbers by part/i}));
  const table=within(ride).getByTestId('rider-health-ride-table');
  expect(table).toHaveTextContent('110 / 130.3 / 150');
  expect(table).toHaveTextContent('90 / 90 / 90');
  expect(table).toHaveTextContent('19.8 kcal');
  expect(screen.queryByText(/zone|score|normal|healthy/i)).not.toBeInTheDocument();
});

test('deleting a type asks first, says it cannot be undone, and reports what was removed',async()=>{
  routes();
  api.post.mockResolvedValue({data:{deleted:{heart_rate:4}}});
  page();
  const del=await screen.findByTestId('rider-health-delete');
  fireEvent.click(within(del).getByRole('button',{name:'Delete heart rate'}));
  expect(within(del).getByRole('alertdialog')).toHaveTextContent('Delete all your saved heart rate readings? This cannot be undone.');
  expect(api.post).not.toHaveBeenCalled();
  await act(async()=>{fireEvent.click(within(del).getByRole('button',{name:'Delete'}));});
  expect(api.post).toHaveBeenCalledWith('/rider-health/data/delete',expect.objectContaining({data_types:['heart_rate']}));
  expect(api.post.mock.calls[0][1].request_id).toMatch(/^[0-9a-z]{16,64}$/);
  expect(await within(del).findByRole('status')).toHaveTextContent('Deleted. 4 records removed.');
});

test('a very long ride says only its first readings are shown',async()=>{
  routes();
  api.get.mockImplementation((url)=>{
    if(url==='/rider-health/sessions/rhs_1/readings') return Promise.resolve({data:{...READINGS,truncated:true}});
    if(url==='/rider-health/consent-text') return Promise.resolve({data:TEXT});
    if(url==='/rider-health/consents') return Promise.resolve({data:CONSENTS});
    return Promise.resolve({data:{sessions:[RIDE]}});
  });
  page();
  fireEvent.click(within(await screen.findByTestId('rider-health-rides')).getByRole('button'));
  expect(await screen.findByText(/only its first readings are shown/)).toBeInTheDocument();
});
