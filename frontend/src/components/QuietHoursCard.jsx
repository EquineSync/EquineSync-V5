// G1 WS-E (ES-FEAT-TASKS-011 quiet hours, -014 time zone): the barn's clock.
// Email and SMS notices are held during quiet hours and sent when they end;
// the inbox and critical tasks are never held. The time zone decides where
// the barn's day starts for Today and for recurring tasks.
import React from "react";
import { MoonStar } from "lucide-react";
import { toast } from "sonner";
import { activeBarn } from "../lib/api";
import {useAuth} from "../context/AuthContext";
import useNotificationSettings from "../hooks/useNotificationSettings";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import { Card } from "./Primitives";
import { zoneOptions } from "../lib/barnZones";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";

export default function QuietHoursCard(props) { const {user}=useAuth();return <QuietHoursWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id])} {...props}/>;}
// The server reads an unset zone as New York. Nobody chose that, so it shows as not set and is never saved unpicked.
const unchosenIsBlank = (data) => (data?.timezone_stored === false ? { ...data, timezone: "" } : data);

function QuietHoursWorkspace({className=""}) {
  const {form:barn,setForm:setBarn,loaded,loadError,editor}=useNotificationSettings({adapter:"notification_barn_clock",url:"/barn",label:"Barn time zone and quiet hours",fromServer:unchosenIsBlank,defaults:{timezone:"",quiet_hours_enabled:false,quiet_hours_start:"21:00",quiet_hours_end:"06:30"}});
  if(!loaded)return loadError?<p role="alert">{loadError}</p>:null;
  const set=patch=>setBarn({...barn,...patch});
  const save=async e=>{e.preventDefault();if(!barn.timezone)return;if(await editor.execute("save",barn))toast.success("Barn clock saved");};
  const busy=editor.busy;
  const tzOptions = zoneOptions(barn.timezone);
  return (
    <Card className={className} data-testid="quiet-hours-card">
      <div className="label-eyebrow">Barn clock</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><MoonStar className="w-5 h-5 text-equine-lilac" /> Time zone and quiet hours</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">The time zone decides where the barn's day starts for Today and for recurring tasks. During quiet hours, email and text notices wait until morning; the in-app inbox and critical tasks are never held.</p>
      <OperationalRecoveryStatus editor={editor}/>{editor.sourceError&&<p role="alert">{editor.sourceError}</p>}<fieldset disabled={editor.disabled}><form onSubmit={save} className="grid grid-cols-1 md:grid-cols-4 gap-3 mt-4">
        <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Time zone</div>
          <select value={barn.timezone || ""} onChange={(e) => set({ timezone: e.target.value })} data-testid="barn-timezone" className={input}>{!barn.timezone && <option value="">Not set</option>}{tzOptions.map((z) => <option key={z} value={z}>{z}</option>)}</select>
          {!barn.timezone && <span className="block text-[12.5px] text-equine-silver/70 mt-1" data-testid="barn-timezone-unset">Choose the barn's time zone to save.</span>}</label>
        <label className="flex items-end gap-2 text-[13.5px] text-equine-ivory pb-3 md:col-span-2"><input type="checkbox" checked={!!barn.quiet_hours_enabled} onChange={(e) => set({ quiet_hours_enabled: e.target.checked })} data-testid="quiet-hours-enabled" /> Hold email and text notices during quiet hours</label>
        {barn.quiet_hours_enabled && (<>
          <label className="block"><div className="label-eyebrow mb-1.5">Quiet from</div><input type="time" value={barn.quiet_hours_start || "21:00"} onChange={(e) => set({ quiet_hours_start: e.target.value })} data-testid="quiet-hours-start" className={input} /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Until</div><input type="time" value={barn.quiet_hours_end || "06:30"} onChange={(e) => set({ quiet_hours_end: e.target.value })} data-testid="quiet-hours-end" className={input} /></label>
        </>)}
        <div className="md:col-span-4 flex justify-end"><button type="submit" disabled={editor.disabled || !barn.timezone} data-testid="quiet-hours-save" className="btn-primary disabled:opacity-50">{busy ? "Saving…" : "Save barn clock"}</button></div>
      </form></fieldset>
    </Card>
  );
}
