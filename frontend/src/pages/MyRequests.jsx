// Founder 14b: My Requests, the durable receipts of the horse identity changes this person asked for. A notice about a
// decision opens here (?request=<id>). Behind the server's identity_authority switch: while it is off the server answers
// 404 and this page says there is nothing to show. FF-06-R008-B: the clinical corrections the owner side asked for are
// listed below them, behind clinical_corrections (a 404 hides that section).
import React, { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import IdentityRequestReceipt from "../components/IdentityRequestReceipt";
import { ClinicalRequestReceipts } from "../components/ClinicalCorrectionRequests";

export default function MyRequests() {
  const [query] = useSearchParams();
  const wanted = query.get("request");
  const [items, setItems] = useState(undefined);
  const [failed, setFailed] = useState(false);
  const [more, setMore] = useState(false);
  const [attempt, setAttempt] = useState(0);
  // How many clinical receipts its own section lists, once it has read them: "none asked" waits for both reads.
  const [clinical, setClinical] = useState(null);
  useEffect(() => {
    let live = true;
    setFailed(false);
    api.get("/me/identity-requests").then((r) => { if (live) { setItems(r.data?.items || []); setMore(Boolean(r.data?.truncated)); } })
      .catch((err) => { if (!live) return; if (err?.response?.status === 404) setItems([]); else setFailed(true); });
    return () => { live = false; };
  }, [attempt]);
  useEffect(() => {
    if (!wanted || !items) return;
    document.querySelector(`[data-testid="identity-receipt-${CSS.escape(wanted)}"]`)?.scrollIntoView?.({ block: "center" });
  }, [wanted, items]);
  return (
    <main className="max-w-3xl mx-auto p-4 space-y-4" data-testid="my-requests">
      <div>
        <h1 className="font-display text-3xl">My requests</h1>
        <p className="text-sm text-equine-inkMuted">Changes you asked a horse's owner to make, and what came of each.</p>
      </div>
      {failed ? <div role="alert" className="text-sm space-y-2" data-testid="my-requests-failed">
        <p>Your requests could not be loaded.</p>
        <button type="button" className="btn-secondary min-h-11" onClick={() => setAttempt((n) => n + 1)}>Try again</button>
      </div>
        : items === undefined ? <p role="status" className="text-sm">Loading…</p>
          : items.length === 0 ? (clinical !== 0 ? null : <p className="text-sm" data-testid="my-requests-empty">You haven't asked for any changes.</p>)
            : <>
              <ul className="space-y-3">{items.map((row) => <IdentityRequestReceipt key={row.id} row={row} highlight={row.id === wanted} />)}</ul>
              {more && <p className="text-sm text-equine-inkMuted" data-testid="my-requests-truncated">Only your most recent requests are shown. Ask the barn for older ones.</p>}
            </>}
      <ClinicalRequestReceipts wanted={wanted} onCount={setClinical} />
    </main>
  );
}
