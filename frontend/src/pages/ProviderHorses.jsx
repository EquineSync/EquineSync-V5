import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { api, activeBarn } from "../lib/api";
import { Card, PageHeader } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import ProviderPredecessorRecords from "../components/ProviderPredecessorRecords";

// FF-46-R009 part C: where a handover's acceptance notice lands the successor (core/provider_succession.py links
// here). It lists the horses shared with this provider and, under any whose owner accepted a handover of their care
// to them, the previous provider's records on that horse — labelled as theirs and read-only (ProviderPredecessorRecords,
// which shows nothing for a horse with no such records). Grant-scoped by the API; the switch gates the records read.
export default function ProviderHorses() {
  const { user } = useAuth();
  return <ProviderHorsesWorkspace key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id, user?.role])} />;
}

function ProviderHorsesWorkspace() {
  const [horses, setHorses] = useState(null);
  const [error, setError] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => { setHorses(null); setError(null); });

  const load = useCallback(async () => {
    const current = capture();
    setError(null);
    try {
      const { data } = await api.get("/service-provider/operating-center", requestConfig);
      if (current()) setHorses(data?.shared_horses || []);
    } catch (err) {
      if (current()) setError(err?.response?.data?.detail || "Could not load your shared horses.");
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  return (
    <div className="max-w-4xl mx-auto pb-20 lg:pb-8" data-testid="provider-horses">
      <PageHeader
        eyebrow="Provider Home"
        title="Horse records"
        subtitle="Horses shared with you. When an owner accepts a handover of their horse's care to you, the previous provider's records on that horse appear here, labelled as theirs and read-only."
      />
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
        <Card hover={false}><div className="py-10 text-center text-equine-inkSoft text-[13px]">Loading shared horses...</div></Card>
      ) : horses.length === 0 ? (
        <Card hover={false}>
          <div className="py-10 text-center text-[13px] text-equine-inkMuted" data-testid="provider-horses-empty">
            No horses are shared with you yet. Facility-approved access and accepted handovers will appear here.
          </div>
        </Card>
      ) : (
        <div className="space-y-6" data-testid="provider-horses-list">
          {horses.map((horse) => <ProviderPredecessorRecords key={horse.id} horseId={horse.id} />)}
        </div>
      )}
    </div>
  );
}
