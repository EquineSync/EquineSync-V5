import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { Card } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { readFailure } from "../../lib/readFailure";
import { refusal } from "../../lib/providerVisits";
import ReadProblem from "../../components/ReadProblem";
import { SETTINGS } from "../../lib/servicePlans";

// FF-46-R006 (founder, 28 Oct 2026): a sale ends a plan, and nothing transfers. With this on (the default) the notice
// that tells the provider their plan ended says they may offer the new owner a new plan, when they still serve the
// horse's barn. The stored range (new_owner_range_miles) is not applied yet (the server's range_note says so), so it is
// sent back unchanged and not offered here as a setting that would do nothing.
export default function ServicePlanSettings() {
  const [settings, setSettings] = useState(null);
  const [failed, setFailed] = useState(null);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState(null);   // { tone: "ok" | "error", text }
  const gate = useRef(false);
  const { capture, requestConfig } = useOperationalContext(() => { setSettings(null); setFailed(null); gate.current = false; setSaving(false); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(SETTINGS, requestConfig);
      if (current()) { setSettings(data); setFailed(null); }
    } catch (err) {
      if (current()) setFailed(readFailure(err));
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const save = async (on) => {
    if (gate.current || !settings) return;
    gate.current = true;
    const current = capture();
    setSaving(true); setNotice(null);
    try {
      const { data } = await api.put(SETTINGS, { offer_to_new_owners: on, new_owner_range_miles: settings.new_owner_range_miles }, requestConfig);
      if (!current()) return;
      setSettings(data);
      setNotice({ tone: "ok", text: "Saved." });
    } catch (err) {
      if (current()) setNotice({ tone: "error", text: refusal(err, "This setting could not be saved. Try again.") });
    } finally {
      gate.current = false;
      if (current()) setSaving(false);
    }
  };

  if (failed === "refused" || failed === "signedOut") return null;   // the list above already says why
  return (
    <Card hover={false} className="mt-8" data-testid="service-plan-settings">
      <h2 className="font-display text-xl text-equine-ink">After a Sale</h2>
      <p className="text-sm text-equine-inkMuted mt-2">
        When a horse you serve is sold, its plan with the previous owner ends and nothing transfers to the new owner.
      </p>
      {failed === "failed" && !settings ? <ReadProblem kind="failed" what="Your plan settings" testid="service-plan-settings" onRetry={load} />
        : !settings ? <div role="status" className="text-equine-inkMuted text-sm py-2">Loading…</div>
        : (
          <label className="flex items-start gap-3 mt-4 min-h-[44px]">
            <input type="checkbox" className="mt-1" checked={Boolean(settings.offer_to_new_owners)} disabled={saving}
              onChange={(event) => save(event.target.checked)} data-testid="service-plan-offer-new-owners" />
            <span className="text-sm text-equine-ink">
              Tell me I can offer the new owner a new plan, when I still serve the horse's barn. The new owner decides; it's a new plan, not this one.
            </span>
          </label>
        )}
      {notice && (
        <p role={notice.tone === "error" ? "alert" : "status"} className={`text-sm mt-2 ${notice.tone === "error" ? "text-equine-clay" : "text-equine-inkMuted"}`}
          data-testid="service-plan-settings-notice">{notice.text}</p>
      )}
    </Card>
  );
}
