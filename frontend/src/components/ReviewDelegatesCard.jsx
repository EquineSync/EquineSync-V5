import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import useCareRead from "../hooks/useCareRead";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-10-R007 slice 3 (founder C90): the barn owner delegates health-records review to managers and trainers. Hidden while
// the review lane is off or for anyone else (the routes answer 404 or 403). It reaches only horses whose owner allowed it.

const message = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

export default function ReviewDelegatesCard({ className = "" }) {
  const [people, setPeople] = useState(null);
  const [unread, setUnread] = useState(false);
  const [saving, setSaving] = useState("");
  const [error, setError] = useState("");
  const clear = useCallback(() => setPeople(null), []);
  const scope = useOperationalContext(clear);
  const read = useCareRead(clear);
  const load = useCallback(() => {
    const current = scope.capture();
    return read("/care/review-delegates").then((r) => { setPeople(r.data.people); setUnread(false); }).catch((e) => {
      if (!current()) return;
      const status = e?.response?.status;
      setPeople(null);
      setUnread(status !== 403 && status !== 404);
    });
    // The scope's capture is stable for this account and barn.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [read]);
  useEffect(() => { load(); }, [load]);

  const change = async (person, delegated) => {
    const current = scope.capture();
    setSaving(person.user_id);
    setError("");
    try {
      await api.put(`/care/review-delegates/${encodeURIComponent(person.user_id)}`, { delegated, version: person.version }, scope.requestConfig);
    } catch (e) {
      if (!current()) return;
      setError(message(e, delegated ? "Could not turn this on. Try again." : "Could not turn this off. Try again."));
    } finally {
      setSaving("");
      if (current()) load();
    }
  };

  const failed = error && <p role="alert" className="mt-2 text-sm text-equine-clay" data-testid="review-delegates-error">{error}</p>;
  if (unread) return <p role="alert" className={`text-sm text-equine-clay ${className}`} data-testid="review-delegates-unread">Could not load who reviews horse documents. Reload to try again.</p>;
  if (!people) return failed || null;
  return (
    <section className={`equine-card p-6 ${className}`} data-testid="review-delegates">
      <h2 className="text-base text-equine-ink">Who reviews horse documents</h2>
      <p className="mt-1 text-[12.5px] text-equine-inkMuted">
        These people can open and accept uploaded documents for the horses whose owner has allowed it. They can't share or export them.
      </p>
      {people.length === 0 && <p className="mt-3 text-sm text-equine-inkMuted" data-testid="review-delegates-empty">This barn has no managers or trainers yet.</p>}
      <ul className="mt-3 space-y-1">
        {people.map((person) => (
          <li key={person.user_id}>
            <label className="flex min-h-11 items-center gap-3 text-sm text-equine-ink">
              <input
                type="checkbox"
                checked={person.delegated}
                disabled={saving === person.user_id}
                onChange={(e) => change(person, e.target.checked)}
                data-testid={`review-delegate-${person.user_id}`}
              />
              <span>{person.name || "Unnamed"} <span className="text-equine-inkMuted">({person.role === "trainer" ? "trainer" : "manager"})</span></span>
              {person.delegated && person.set_at && <span className="text-[12.5px] text-equine-inkMuted">since {fmtDate(person.set_at)}</span>}
            </label>
            {person.lapsed && <p className="ml-7 text-[12.5px] text-equine-inkMuted" data-testid={`review-delegate-lapsed-${person.user_id}`}>This stopped because the person who gave it has left. Turn it on to allow it.</p>}
          </li>
        ))}
      </ul>
      {failed}
    </section>
  );
}
