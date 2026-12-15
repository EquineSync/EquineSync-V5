import React, { useCallback, useEffect, useRef, useState } from "react";
import { TackSetupsCard } from "../components/TackSetupsCard";
import EquipmentComparisonCard from "../components/EquipmentComparisonCard";
import TackLoansCard from "../components/TackLoansCard";
import OwnerTackCard from "../components/OwnerTackCard";
import { MyTackRecommendations } from "../components/TackRecommendationsCard";
import { RecurringOrdersCard } from "../components/RecurringSuppliesCard";
import { Link, Navigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";
import OwnerTemporaryRequestHistory from "./OwnerTemporaryRequestHistory";
import { useTemporaryRequestsAvailable } from "../lib/serviceRequestCapabilities";
import useCareRead from "../hooks/useCareRead";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { ownerHorsePurpose } from "../lib/ownerHorsePurposes";
import { resolveDashboardPath } from "../lib/roleLanding";
import { readFailure } from "../lib/readFailure";

export default function OwnerHorses({ care = false, purpose = null }) {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const selectedPurpose = ownerHorsePurpose(purpose);
  return <OwnerHorseList key={JSON.stringify([user?.id, barn, user?.role, selectedPurpose?.key, care])} care={care} purpose={selectedPurpose} />;
}

function OwnerHorseList({ care, purpose }) {
  const target = horse => purpose ? `${purpose.home}/${encodeURIComponent(horse.id)}` : `/owner/horses/${encodeURIComponent(horse.id)}${care ? "?from=care" : ""}`;
  const { user } = useAuth() || {};
  const [items, setItems] = useState(null);
  const [error, setError] = useState("");
  // FF-46-R005: the request history shows only where the server has temporary requests on, for a horse the person owns.
  const temporaryRequests = useTemporaryRequestsAvailable(!care && !purpose && (items || []).some(horse => horse.owned === true));
  const readEpoch = useRef(0);
  const read = useCareRead(() => setItems(null));
  const refresh = useCallback(() => {
    const epoch = ++readEpoch.current;
    setError("");
    return read("/owner/horses").then(({ data }) => {
      if (!Array.isArray(data?.items) || data.items.some(horse => !horse || typeof horse.id !== "string" || !horse.id)) throw new Error("The horse list could not be confirmed.");
      // This list also holds horses a rider rides; a rider's own are the ones marked owned, and a ward's those marked guarded.
      if (epoch === readEpoch.current) setItems(user?.role === "rider" ? data.items.filter(horse => horse.owned || horse.guarded) : data.items);
    }).catch(failure => {
      if (epoch !== readEpoch.current) return;
      // A failed re-read keeps the last list, and whatever is being typed under it, with the error beside it. A refusal
      // or an ended sign-in clears it.
      if (readFailure(failure) !== "failed") setItems(null);
      setError("Your horses could not be loaded. Try again from My Horses.");
    });
  }, [read, user?.role]);
  useEffect(() => {
    refresh();
    const resume = () => { if (document.visibilityState === "visible") refresh(); };
    window.addEventListener("focus", resume); document.addEventListener("visibilitychange", resume);
    return () => { readEpoch.current += 1; window.removeEventListener("focus", resume); document.removeEventListener("visibilitychange", resume); };
  }, [refresh]);
  // A rider who owns nothing sees no change: the list is only for a rider with a horse of their own.
  if (user?.role === "rider" && items && !items.length) return <Navigate to={resolveDashboardPath(user)} replace />;
  return <div className="max-w-4xl mx-auto space-y-5" data-testid="owner-horse-list">
    <header><h1 className="font-display text-4xl text-equine-ink"><FeatureHomeTitle>{purpose?.title || (care ? "Daily Care" : "My Horses")}</FeatureHomeTitle></h1>
      <p className="mt-2 text-equine-inkMuted">{purpose?.description || "Choose a horse to view its current care instructions, health information, training updates and requests."}</p></header>
    {!care && !purpose && <TackLoansCard className="" />}
    {!care && !purpose && <OwnerTackCard />}
    {!care && !purpose && <MyTackRecommendations />}
    {!care && !purpose && <RecurringOrdersCard horses={(items || []).filter(horse => !horse.guarded || horse.owned)} />}
    {temporaryRequests && items && <OwnerTemporaryRequestHistory horses={items} />}
    {error && <div><p role="alert">{items ? "Your horses could not be refreshed, so this list may be out of date." : error}</p><button type="button" className="btn-secondary mt-3" onClick={refresh}>Try again</button></div>}
    {items === null && error ? null : items === null ? <p role="status">Loading your horses…</p> : items.length === 0 ? <p>No horses are linked in this facility. Use your profile menu to check the active facility, or ask the barn to review your horse connection.</p> :
      <ul className="grid gap-4 sm:grid-cols-2">{items.map(horse => <li key={horse.id} className="rounded-xl border border-equine-hairline bg-equine-card p-5">
        <h2 className="font-display text-2xl"><Link to={target(horse)} className="underline underline-offset-4">{horse.name || "Horse"}</Link></h2>
        <p className="text-sm text-equine-inkMuted mt-2">{[horse.breed, horse.color, horse.stall_location].filter(Boolean).join(" · ")}</p>
        <Link className="inline-block mt-4 text-equine-ink underline underline-offset-4 min-h-[44px] py-2" to={target(horse)}>{purpose?.action || "View care"} for {horse.name || "this horse"}</Link>
        {/* FF-25-R001 (tack_setups): an owner keeps their own setups for their horse. */}
        {!care && !purpose && (!horse.guarded || horse.owned) && <div className="mt-4"><TackSetupsCard horseId={horse.id} /><EquipmentComparisonCard horseId={horse.id} /></div>}
      </li>)}</ul>}
  </div>;
}
