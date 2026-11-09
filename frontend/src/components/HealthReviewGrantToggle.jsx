import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import useCareRead from "../hooks/useCareRead";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-10-R007 slice 3 (founder C90): the owner's grant of document review to the barn owner. Hidden unless the
// viewer may set it and the review lane is on (the routes are not mounted while it is off, so they answer 404).
// An owner signed in at another barn cannot give it but may withdraw one that stands, so they see it only while it is on.
// Withdrawing is the owner's only control over a barn owner, so a failed save or read says so rather than going quiet.

const ENDED = {
  moved: "This ended when the horse moved. Turn it on to allow it here.",
  owner_changed: "This ended when the horse's owner changed. Turn it on to allow it.",
  granter_ended: "This ended when the account that gave it closed. Turn it on to allow it.",
  granter_cannot_act: "This stopped because the person who gave it can no longer act for this horse. Turn it on to allow it.",
};
const message = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

export default function HealthReviewGrantToggle({ horseId }) {
  const [grant, setGrant] = useState(null);
  const [unread, setUnread] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [withdrawn, setWithdrawn] = useState(false);
  const clear = useCallback(() => { setGrant(null); setWithdrawn(false); }, []);
  const scope = useOperationalContext(clear);
  const read = useCareRead(clear, horseId);
  const path = `/horses/${encodeURIComponent(horseId)}/health-review-grant`;
  const load = useCallback(() => {
    const current = scope.capture();
    return read(path).then((r) => { setGrant(r.data); setUnread(false); }).catch((e) => {
      if (!current()) return;
      const status = e?.response?.status;
      setGrant(null);
      setUnread(status !== 403 && status !== 404);
    });
    // The scope's capture is stable for this account and barn; the path is the trigger.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, read]);
  useEffect(() => { load(); }, [load]);

  const change = async (granted) => {
    const current = scope.capture();
    setSaving(true);
    setError("");
    try {
      const { data } = await api.put(path, { granted, version: grant.version }, scope.requestConfig);
      if (current()) {
        setGrant(data);
        setWithdrawn(!granted && !data.can_set);
      }
    } catch (e) {
      if (!current()) return;
      setError(message(e, granted ? "Could not turn this on. Try again." : "Could not turn this off. Try again."));
      load();
    } finally {
      setSaving(false);
    }
  };

  const failed = error && <p role="alert" className="mt-1 text-sm text-equine-clay" data-testid="health-review-grant-error">{error}</p>;
  if (unread) {
    return <>{failed}<p role="alert" className="text-sm text-equine-clay" data-testid="health-review-grant-unread">Could not load who may review this horse's documents. Refresh to try again.</p></>;
  }
  if (withdrawn) return <p role="status" className="text-sm text-equine-inkMuted" data-testid="health-review-grant-withdrawn">The barn owner can no longer review documents for this horse.</p>;
  if (!grant?.can_set && !(grant?.can_withdraw && grant?.granted)) return failed || null;
  return (
    <section className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4" data-testid="health-review-grant">
      <label className="flex min-h-11 items-center gap-3 text-sm text-equine-ink">
        <input
          type="checkbox"
          checked={grant.granted}
          disabled={saving}
          onChange={(e) => change(e.target.checked)}
          data-testid="health-review-grant-toggle"
        />
        Let the barn owner review documents uploaded for this horse
      </label>
      <p className="mt-1 text-[12.5px] text-equine-inkMuted">
        They can open and accept these documents, but not share or export them. You can turn this off at any time and it applies at once. It ends if this horse moves barns or changes owners.
      </p>
      {grant.granted && grant.set_at && <p className="mt-1 text-[12.5px] text-equine-inkMuted" data-testid="health-review-grant-since">On since {fmtDate(grant.set_at)}.</p>}
      {ENDED[grant.lapsed] && <p className="mt-1 text-[12.5px] text-equine-inkMuted" data-testid="health-review-grant-ended">{ENDED[grant.lapsed]}</p>}
      {failed}
    </section>
  );
}
