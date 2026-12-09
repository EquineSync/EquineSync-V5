import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { api, activeBarn } from "../lib/api";
import { Card, PageHeader } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import ProviderPredecessorRecords from "../components/ProviderPredecessorRecords";
import { MyLedgerAccessCard } from "../components/HorseLedgerAccessPanel";
import ProviderLocationRoster from "../components/ProviderLocationRoster";

// FF-46-R009 part C: where a handover's acceptance notice lands the successor (core/provider_succession.py links
// here). It lists the horses shared with this provider and, on any an owner has handed over to them, offers the previous
// provider's records on that horse, labelled as theirs and read-only. Those load when opened: a successor to a whole
// practice can hold hundreds, and each horse's read is a large one. Grant-scoped by the API.
export default function ProviderHorses() {
  const { user } = useAuth();
  return <ProviderHorsesWorkspace key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id, user?.role])} />;
}

function HorseRow({ horse, handedOver }) {
  const [open, setOpen] = useState(false);
  return (
    <li data-testid={`provider-horse-${horse.id}`}>
      <Card hover={false}>
        <div className="text-equine-ink font-display text-xl leading-tight">{horse.name || "A horse"}</div>
        {context(horse) && <div className="text-[12.5px] text-equine-inkMuted mt-1">{context(horse)}</div>}
        {handedOver && (
          <button type="button" className="btn-secondary mt-3" aria-expanded={open} onClick={() => setOpen((now) => !now)} data-testid={`provider-horse-records-${horse.id}`}>
            {open ? "Hide earlier records" : "Show earlier records"}
          </button>
        )}
        {handedOver && open && <div className="mt-3"><ProviderPredecessorRecords horseId={horse.id} /></div>}
      </Card>
    </li>
  );
}

const context = (horse) => [horse.status, horse.discipline, horse.breed].filter(Boolean).map((value) => String(value).replace(/_/g, " ")).join(" · ");

function ProviderHorsesWorkspace() {
  const [horses, setHorses] = useState(null);
  const [error, setError] = useState(null);
  const [handovers, setHandovers] = useState(false);
  const [received, setReceived] = useState([]);
  const [receivedFailed, setReceivedFailed] = useState(false);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setHorses(null); setError(null); setReceived([]); setReceivedFailed(false); });

  const loadReceived = useCallback(async () => {
    const current = capture();
    setReceivedFailed(false);
    try {
      const { data } = await api.get("/service-provider/succession/received", requestConfig);
      if (current()) setReceived(data?.horses || []);
    } catch (err) {
      if (!current()) return;
      if ([403, 404].includes(err?.response?.status)) setReceived([]);   // off, or not a provider
      else setReceivedFailed(true);
    }
  }, [capture, requestConfig]);

  const load = useCallback(async () => {
    const current = capture();
    setError(null);
    try {
      const { data } = await api.get("/service-provider/operating-center", requestConfig);
      if (!current()) return;
      setHorses(data?.shared_horses || []);
      setHandovers(Boolean(data?.handovers_enabled));
      if (data?.handovers_enabled) await loadReceived();
    } catch (err) {
      if (current()) setError(err?.response?.data?.detail || "Could not load your shared horses.");
    }
  }, [capture, requestConfig, loadReceived]);
  useEffect(() => { load(); }, [load]);

  if (locked) return <div role="status" data-testid="provider-horses-locked">Sign in again to view your horses.</div>;
  const shared = new Set((horses || []).map((horse) => horse.id));
  const handedOver = new Set(received.map((horse) => horse.id));
  const rows = [...(horses || []), ...received.filter((horse) => !shared.has(horse.id))];   // the roster has a limit
  return (
    <div className="max-w-4xl mx-auto pb-20 lg:pb-8" data-testid="provider-horses">
      <PageHeader
        eyebrow="Provider Home"
        title="Horse records"
        subtitle={handovers
          ? "Horses shared with you. When an owner accepts a handover of their horse's care to you, you can open the previous provider's records on that horse here, labelled as theirs."
          : "Horses shared with you."}
      />
      {/* Providers 5b: access an owner shared through the ledger, and asking for more time on it (nothing when none). */}
      <MyLedgerAccessCard askForTime className="equine-card p-6 mb-6" />
      {/* FF-26-R001: the complete roster by location, where the server has it (nothing shows where it does not). */}
      <ProviderLocationRoster />
      {error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Shared horses unavailable</div>
            <div className="text-[13px] text-equine-inkMuted mb-3">{error}</div>
            <button type="button" className="btn-secondary" onClick={() => load()}>Try again</button>
          </div>
        </Card>
      ) : !horses ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading shared horses...</div></Card>
      ) : (
        <div className="space-y-4">
          {receivedFailed && (
            <p className="text-[13px] text-equine-clay" role="status" data-testid="provider-horses-records-failed">
              Earlier provider records could not be loaded. <button type="button" className="underline" onClick={() => loadReceived()}>Try again</button>
            </p>
          )}
          {rows.length === 0 ? (
            <Card hover={false}>
              <div className="py-10 text-center text-[13px] text-equine-inkMuted" data-testid="provider-horses-empty">
                {handovers ? "No horses are shared with you yet. Facility-approved access and accepted handovers will appear here." : "No horses are shared with you yet. Facility-approved access will appear here."}
              </div>
            </Card>
          ) : (
            <ul className="space-y-4" data-testid="provider-horses-list">
              {rows.map((horse) => <HorseRow key={horse.id} horse={horse} handedOver={handedOver.has(horse.id)} />)}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
