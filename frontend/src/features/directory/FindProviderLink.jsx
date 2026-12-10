import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { Card } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { SEARCH } from "./directoryShared";

// FF-27-R004: the way in to the directory search (/directory) from a page each role already reaches. It shows only
// after GET /directory/providers?limit=1 has answered with a list, so a switch that is off (404), a refusal, a blip
// or a foreign answer never leaves a link to an empty page.
export default function FindProviderLink({ className = "mb-8" }) {
  const [shown, setShown] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => setShown(false));

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(SEARCH, { ...requestConfig, params: { limit: 1 } });
      if (current()) setShown(Array.isArray(data?.items));
    } catch {
      if (current()) setShown(false);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  if (!shown) return null;
  return (
    <Card hover={false} className={className} data-testid="find-provider">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h2 className="font-display text-2xl text-equine-ink">Find a provider</h2>
          <p className="text-[12.5px] text-equine-inkMuted mt-1">
            Search vets, farriers and other providers who chose to list themselves in the directory.
          </p>
        </div>
        <Link to="/directory" className="btn-secondary text-[12px]" data-testid="find-provider-link">Find a provider</Link>
      </div>
    </Card>
  );
}
