import React, { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import useNotificationSettings from "../hooks/useNotificationSettings";
import { activeBarn } from "../lib/api";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import { Card } from "./Primitives";

const defaults = { paperwork_renewal_days: "" };
const fromServer = (data) => data?.paperwork_renewal_stored === false ? defaults : data;

export default function PaperworkRenewalCard(props) {
  const { user } = useAuth();
  return <PaperworkRenewalEditor key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id])} {...props} />;
}

function PaperworkRenewalEditor({ className }) {
  const { hash } = useLocation();
  const [offered, setOffered] = useState(null);
  const { form, setForm, loaded, loadError, editor, reload } = useNotificationSettings({
    adapter: "paperwork_renewal",
    url: "/barn",
    label: "Paperwork renewal",
    defaults,
    fromServer,
    onRead: data => setOffered(data?.paperwork_renewal_enabled === true),
    loadAfterSource: true,
  });
  const unavailable = offered === false || editor.sourceStatus === 404 || editor.sourceStatus === 403;
  useEffect(() => {
    if (offered && !unavailable && hash === "#paperwork-renewal") {
      document.getElementById("paperwork-renewal")?.scrollIntoView?.();
    }
  }, [hash, offered, unavailable]);
  if (unavailable || (offered === null && !editor.sourceError && !loadError)) {
    return editor.pending ? <OperationalRecoveryStatus editor={editor} /> : null;
  }
  const days = Number(form.paperwork_renewal_days);
  const valid = Number.isSafeInteger(days) && days > 0;
  const reviewing = editor.pending ? null : editor.sourceReview;
  const reviewedDays = reviewing?.review[0]?.values?.paperwork_renewal_days;
  const save = async (event) => {
    event.preventDefault();
    if (!offered || !valid || editor.disabled || editor.error) return;
    if (await editor.execute("save", { paperwork_renewal_days: days })) {
      toast.success("Paperwork renewal saved");
    }
  };

  return (
    <Card className={className} id="paperwork-renewal">
      <h3 className="font-display text-2xl text-equine-ivory">Paperwork renewal</h3>
      <p className="mt-2 max-w-xl text-sm text-equine-inkMuted" id="paperwork-renewal-description">
        This interval applies to waivers and registered acknowledgments in paperwork review.
        Until you save a barn interval, paperwork review uses renewal periods from current templates, with a default of 365 days.
        When several templates share the current version, review uses the longest recorded period.
        Save 365 days to set yearly renewal for the barn.
      </p>
      <OperationalRecoveryStatus editor={editor} />
      {loadError && (
        <div>
          <p role="alert">{loadError}</p>
          <button type="button" className="btn-secondary" disabled={editor.locked} onClick={reload}>Reload paperwork renewal</button>
        </div>
      )}
      {editor.sourceError && <p role="alert">{editor.sourceError}</p>}
      {!editor.pending && !reviewing && (editor.sourceError || editor.error) && (
        <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.reviewSource}>
          Review current renewal interval
        </button>
      )}
      {reviewing && (
        <div className="mt-2">
          <p>{reviewedDays == null ? "This barn uses template renewal periods." : `The barn's saved interval is ${reviewedDays} days.`}</p>
          <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.acceptReviewedSource}>
            Continue with my entry
          </button>
        </div>
      )}
      {loaded && offered && (
        <form onSubmit={save} className="mt-4">
          <fieldset disabled={editor.disabled || Boolean(editor.error) || Boolean(loadError) || Boolean(reviewing)} className="flex flex-wrap items-end gap-3">
            <label className="block">
              <span className="block text-sm mb-1.5">Paperwork renewal days</span>
              <input
                type="number"
                min={1}
                max={Number.MAX_SAFE_INTEGER}
                step={1}
                required
                placeholder="Set a number of days"
                aria-describedby="paperwork-renewal-description"
                value={form.paperwork_renewal_days}
                onChange={event => setForm({ paperwork_renewal_days: event.target.value })}
                className="w-full rounded-lg border border-equine-graphite/60 bg-equine-soft px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none"
              />
            </label>
            <button type="submit" disabled={!valid || editor.disabled || Boolean(loadError)} className="btn-primary disabled:opacity-50">
              {editor.busy ? "Saving…" : "Save paperwork renewal"}
            </button>
          </fieldset>
        </form>
      )}
    </Card>
  );
}
