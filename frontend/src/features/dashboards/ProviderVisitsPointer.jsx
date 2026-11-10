import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { Card } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";

// The way in to /service-provider/visits from the Service Provider Center. It shows only after the request list
// has answered, so a switch that is off never leaves a link to an empty page. It reads that list alone: the visit
// list is a Premium capability, and each refusal writes an audit row, so a free-plan provider would log a denial
// on every look at their dashboard.
export default function ProviderVisitsPointer() {
  const [waiting, setWaiting] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => setWaiting(null));

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/service-provider/visit-requests", requestConfig);
      if (current()) setWaiting((data?.items || []).filter((row) => row.status === "open").length);
    } catch {
      if (current()) setWaiting(null);   // off, refused or a blip: none of them is a reason to offer the link
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  if (waiting === null) return null;
  return (
    <Card hover={false} className="mb-10" data-testid="provider-visits-pointer">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h2 className="font-display text-2xl text-equine-ink">Visits and requests</h2>
          <p className="text-[12.5px] text-equine-inkMuted mt-1" data-testid="provider-visits-pointer-count">
            {waiting === 0 ? "Answer requests from your clients and follow your visits." : `${waiting} ${waiting === 1 ? "request needs" : "requests need"} your answer.`}
          </p>
        </div>
        <Link to="/service-provider/visits" className="btn-secondary text-[12px]" data-testid="provider-visits-pointer-link">Open visits</Link>
      </div>
    </Card>
  );
}
