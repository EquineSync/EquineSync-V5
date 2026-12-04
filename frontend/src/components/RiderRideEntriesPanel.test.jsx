import React from 'react';
import {act,render,screen} from '@testing-library/react';
import RiderRideEntriesPanel from './RiderRideEntriesPanel';
import {api} from '../lib/api';

// FF-48-R005 PR D (founder FF48-1, 2026-11-15T12:50:01Z: "FF48-1 duration may be shared"): on a horse's training log,
// the rides its riders added from their own device: the day and the length, never a reading, never called a lesson or
// a training session. Behind AI_FEATURES=rider_health: a 404 (switch off, or not this horse's log reader) shows nothing.
jest.mock('../lib/api',()=>({api:{get:jest.fn()},fmtDate:v=>v?String(v).slice(0,10):'—'}));
const settle=()=>act(async()=>{await Promise.resolve();await Promise.resolve();});
beforeEach(()=>{jest.clearAllMocks();});

test('lists each added ride by its day and length, labelled as the rider\'s own, with nothing else',async()=>{
  api.get.mockResolvedValue({data:{entries:[
    {id:'rre_1',horse_id:'h1',ride_date:'2026-10-26',duration_seconds:3600,added_at:'2026-10-27T08:00:00+00:00',label:'Ride added by the rider from their own device'},
    {id:'rre_2',horse_id:'h1',ride_date:'2026-10-20',duration_seconds:2730,added_at:'2026-10-21T08:00:00+00:00',label:'Ride added by the rider from their own device'}]}});
  render(<RiderRideEntriesPanel horseId="h1"/>);
  const panel=await screen.findByTestId('rider-ride-entries');
  expect(api.get).toHaveBeenCalledWith('/rider-health/horses/h1/ride-entries');
  expect(panel).toHaveTextContent('Rides added by riders');
  expect(panel).toHaveTextContent('2026-10-26 · 1 h 0 min');
  expect(panel).toHaveTextContent('2026-10-20 · 45 min 30 s');
  expect(panel).toHaveTextContent('Ride added by the rider from their own device');
  expect(panel).toHaveTextContent('These are not lessons or training sessions');
  expect(panel).not.toHaveTextContent(/heart|calor|kcal|bpm|lesson on|session with/i);
});

test.each([[{response:{status:404}}],[{response:{status:403}}]])('a refusal or the switch off shows nothing',async(failure)=>{
  api.get.mockRejectedValue(failure);
  const {container}=render(<RiderRideEntriesPanel horseId="h1"/>);
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test('no entries shows nothing',async()=>{
  api.get.mockResolvedValue({data:{entries:[]}});
  const {container}=render(<RiderRideEntriesPanel horseId="h1"/>);
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test('a failed read says so instead of hiding that rides may be missing',async()=>{
  api.get.mockRejectedValue({response:{status:500}});
  render(<RiderRideEntriesPanel horseId="h1"/>);
  expect(await screen.findByRole('alert')).toHaveTextContent('Rides added by riders could not be loaded.');
});
