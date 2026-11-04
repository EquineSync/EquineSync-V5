import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";

/**
 * Final pre-launch review — calm "you're ready to ride" summary.
 * Pure read-only, fetches every collection in parallel and presents
 * counts. No mutations, no analytics.
 */
const ReviewStep = ({ requestConfig }) => {
  const [data, setData] = useState(null);

  useEffect(() => {
    let live = true;
    Promise.all([
      api.get("/barn", requestConfig),
      api.get("/locations", requestConfig),
      api.get("/owners", requestConfig),
      api.get("/horses", requestConfig),
      api.get("/riders", requestConfig),
      api.get("/feed-templates", requestConfig),
      api.get("/inventory", requestConfig),
      api.get("/barn-location-share", requestConfig),
      api.get("/feature-modules/stall-map", requestConfig),
      api.get("/feature-modules/pasture-schedule", requestConfig),
      api.get("/feature-modules/supply-inventory", requestConfig),
      api.get("/feature-modules/equipment", requestConfig),
      api.get("/invites", requestConfig),
      api.get("/recurring-schedules", requestConfig),
    ]).then(([barn, locations, owners, horses, riders, feeds, inv, share, stalls, pastures, supplies, equipment, staff, sched]) => {
      if (!live) return;
      setData({
        barn: barn.data, locations: locations.data, owners: owners.data,
        horses: horses.data, riders: riders.data, feeds: feeds.data,
        inv: inv.data, share: share.data, stalls: stalls.data.records || [],
        pastures: pastures.data.records || [], supplies: supplies.data.records || [],
        equipment: equipment.data.records || [], staff: staff.data, sched: sched.data,
      });
    }).catch(() => { if (live) setData({ failed: true }); });
    return () => { live = false; };
  }, [requestConfig]);

  if (data?.failed) return <p role="alert">Saved setup records could not be loaded. Reopen this step to retry; no records have been changed.</p>;
  if (!data) return <div className="text-equine-platinum/60">Loading review…</div>;

  const summary = [
    { label: "Locations",            value: data.locations.length, hint: "stalls / paddocks / arenas" },
    { label: "Owners",               value: data.owners.length,    hint: "clients" },
    { label: "Horses",               value: data.horses.length,    hint: "active in barn" },
    { label: "Riders",               value: data.riders.length,    hint: "active program" },
    { label: "Feed templates",       value: data.feeds.length,     hint: "daily meals" },
    { label: "Inventory items",      value: data.inv.length,       hint: "tracked stock" },
    { label: "Stall assignments",    value: data.stalls.length,    hint: data.share?.enabled ? "shared board on" : "shared board off" },
    { label: "Pasture plans",        value: data.pastures.length,  hint: "turnout visibility" },
    { label: "Supply records",       value: data.supplies.length,  hint: "feed / hay / bedding" },
    { label: "Equipment records",    value: data.equipment.length, hint: "tack and tools" },
    { label: "Staff invites",        value: data.staff.length,     hint: "team" },
    { label: "Recurring schedules",  value: data.sched.length,     hint: "routines" },
  ];

  return (
    <div data-testid="step-review">
      <p className="text-equine-silver/70 text-[14px] mb-5">
        Final review before launching daily operations. You can continue adding records anytime from each module.
      </p>
      <div className="mb-5">
        <div className="label-eyebrow mb-1">Barn</div>
        <div className="font-display text-2xl text-equine-ivory">{data.barn.name || "Unnamed barn"}</div>
        <div className="text-[13px] text-equine-platinum/70 mt-0.5">
          {data.barn.facility_type} · {data.barn.address || "—"} · {data.barn.timezone_stored === false ? "Time zone not set" : data.barn.timezone}
        </div>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {summary.map((s) => (
          <div key={s.label} className="rounded-xl bg-equine-soft border border-equine-graphite/40 p-4">
            <div className="label-eyebrow">{s.label}</div>
            <div className="font-display text-3xl text-equine-ivory mt-1">{s.value}</div>
            <div className="text-[11.5px] text-equine-platinum/60 mt-0.5">{s.hint}</div>
          </div>
        ))}
      </div>
      <div className="mt-6 p-4 rounded-xl bg-equine-steel/15 border border-equine-steel/40">
        <div className="text-equine-ivory text-[14px] font-medium mb-1">Review your saved setup.</div>
        <div className="text-[12.5px] text-equine-platinum/70">
          These counts describe saved records. Private drafts and unresolved actions are not included. Use the setup readiness checks above before launching; saving a draft does not complete setup.
        </div>
      </div>
    </div>
  );
};

export default ReviewStep;
