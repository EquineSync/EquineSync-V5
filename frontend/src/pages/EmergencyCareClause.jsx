// #1597: a barn's owner or manager, or a trainer, fills in the blanks of the approved emergency veterinary care clause.
// The words shown are the server's (POST /emergency-care-clause/preview), so what is saved is what was read. Every
// blank must be answered before anything is saved; nothing is chosen for them. A save that changes a blank is a new
// version, which every client is asked to approve again. Who has approved the current version is listed below it.
// A save names the version the page was opened on; one refused because another was saved since, or because the person
// now works in another barn, saves nothing until the page loads the clause again. The answers can't change while a
// save is on its way, and a preview that failed can be asked for again.
import React, { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Card, PageHeader } from "../components/Primitives";
import {
  APPROVER_CHOICES, SAVE_UNCONFIRMED, basedOnOf, blanksFrom, choicesFor, formFrom, noAnswer, notHere, previewClause, readMine,
  refusalOf, sameBlanks, saveClause, savedElsewhere,
} from "../lib/emergencyCareClause";
import { fmtDate } from "../lib/api";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[15px]";
const PREVIEW_WAIT_MS = 400;

function Paragraphs({ title, paragraphs, testid }) {
  return (
    <div className="space-y-3 text-[15px] leading-relaxed text-equine-ivory" data-testid={testid}>
      <div className="font-display text-xl">{title}</div>
      {paragraphs.map((p, i) => <p key={i}>{p}</p>)}
    </div>
  );
}

export default function EmergencyCareClause() {
  const [mine, setMine] = useState(null);
  const [state, setState] = useState("loading");    // loading | ready | unavailable | failed
  const [form, setForm] = useState(formFrom(null));
  const [preview, setPreview] = useState(null);
  const [previewError, setPreviewError] = useState("");
  const [saving, setSaving] = useState(false);
  const [previewTry, setPreviewTry] = useState(0);
  const [stale, setStale] = useState(null);         // a save refused as made from what is no longer current: {code, message}

  const load = () => readMine()
    .then((data) => { setMine(data); setForm(formFrom(data?.current?.blanks)); setStale(null); setState("ready"); })
    .catch((err) => setState(notHere(err) ? "unavailable" : "failed"));
  useEffect(() => { load(); }, []);

  const party = mine?.party;
  // #1588: paragraph 3's choice, while owners can list approved and excluded vets. A version saved with it stands when
  // the lists are switched off; saving a new one then leaves it out, and the page says so.
  const excludeOffered = mine?.exclude_choice_offered === true;
  const excludeDropped = !excludeOffered && mine?.current?.blanks?.exclude_listed_providers === true;
  const blanks = useMemo(() => (party ? blanksFrom(form, party, excludeOffered) : null), [form, party, excludeOffered]);
  // The same blanks on the same wording: nothing to save. New approved wording makes a new version from the same blanks.
  const unchanged = Boolean(mine?.current) && sameBlanks(blanks, mine.current.blanks)
    && mine.current.template_version === mine.template_version;

  useEffect(() => {
    setPreview(null); setPreviewError("");
    if (!blanks) return undefined;
    let live = true;
    const wait = setTimeout(() => {
      previewClause(blanks).then((data) => { if (live) setPreview(data); })
        .catch((err) => { if (live) setPreviewError(refusalOf(err, "The clause could not be shown. Check your connection and try again.")); });
    }, PREVIEW_WAIT_MS);
    return () => { live = false; clearTimeout(wait); };
  }, [blanks, previewTry]);

  const save = async () => {
    if (!blanks || unchanged || saving || stale) return;
    setSaving(true);
    try {
      const data = await saveClause(blanks, basedOnOf(mine));
      setMine(data); setForm(formFrom(data?.current?.blanks));
      toast.success(`Saved as version ${data?.current?.version}. Your clients are asked to approve it.`);
    } catch (err) {
      if (savedElsewhere(err)) setStale({ code: err.response.data.detail.code, message: refusalOf(err, "The clause was not saved.") });
      else toast.error(noAnswer(err) ? SAVE_UNCONFIRMED : refusalOf(err, "The clause was not saved."));
    } finally {
      setSaving(false);
    }
  };

  const set = (key, value) => setForm((f) => ({ ...f, [key]: value }));
  const toggleApprover = (key) => setForm((f) => ({ ...f, default_approvers: f.default_approvers.includes(key)
    ? f.default_approvers.filter((k) => k !== key) : [...f.default_approvers, key] }));

  const header = <PageHeader eyebrow="Agreements" title="Emergency Care Clause"
    subtitle="The emergency veterinary care clause your clients approve. Fill in every blank; your clients see the finished words." />;
  if (state === "loading") return <div className="max-w-4xl mx-auto">{header}<p className="text-equine-inkMuted">Loading…</p></div>;
  if (state === "unavailable") return (
    <div className="max-w-4xl mx-auto">{header}
      <Card data-testid="emergency-care-clause-unavailable"><p className="text-[15px] text-equine-inkMuted">The emergency care clause isn't available for your account.</p></Card>
    </div>
  );
  if (state === "failed") return (
    <div className="max-w-4xl mx-auto">{header}
      <Card data-testid="emergency-care-clause-failed">
        <p role="alert" className="text-[15px] text-equine-clay">The clause could not be loaded. Check your connection and try again.</p>
        <button type="button" className="btn-secondary text-sm !py-2 !px-3 mt-3" onClick={() => { setState("loading"); load(); }}>Try Again</button>
      </Card>
    </div>
  );

  const current = mine.current;
  return (
    <div className="max-w-4xl mx-auto pb-16" data-testid="emergency-care-clause-page">
      {header}
      {current && (
        <Card className="mb-6" data-testid="emergency-care-clause-current">
          <div className="label-eyebrow mb-1">Version {current.version}, saved {fmtDate(current.created_at)}{current.created_by_name ? ` by ${current.created_by_name}` : ""}</div>
          {mine.approvals.length === 0 ? (
            <p className="text-[15px] text-equine-inkMuted" data-testid="emergency-care-clause-approvals-none">No client has approved this version yet.</p>
          ) : (
            <ul className="text-[15px] text-equine-ivory space-y-0.5" data-testid="emergency-care-clause-approvals">
              {mine.approvals.map((a) => (
                <li key={a.user_id}>
                  {a.on_behalf ? `${a.approved_by_name || "A guardian"} approved it for ${a.user_name || "their child"}`
                    : `${a.user_name || "A client"} approved it`} {fmtDate(a.approved_at)}
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}

      {stale && (
        <Card className="mb-6" data-testid="emergency-care-clause-stale">
          <p role="alert" className="text-[15px] text-equine-clay">{stale.message}</p>
          <button type="button" className="btn-secondary text-sm !py-2 !px-3 mt-3" onClick={load}>
            {stale.code === "clause_party_changed" ? "Reload" : "Load the Current Version"}
          </button>
        </Card>
      )}

      <Card className="mb-6">
        <fieldset disabled={saving} className="min-w-0">
        <h3 className="font-display text-2xl text-equine-ivory mb-3">The Blanks</h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <label className="block">
            <div className="label-eyebrow mb-1.5">Default approval limit (USD), paragraph 1</div>
            <input type="text" inputMode="decimal" value={form.default_approval_limit} className={input}
              onChange={(e) => set("default_approval_limit", e.target.value)} data-testid="clause-default-approval-limit" />
            <div className="text-sm text-equine-inkMuted mt-1">Used when an owner hasn't recorded instructions of their own.</div>
          </label>
          <label className="block">
            <div className="label-eyebrow mb-1.5">Days to reimburse you, paragraph 5</div>
            <input type="text" inputMode="numeric" value={form.reimbursement_days} className={input}
              onChange={(e) => set("reimbursement_days", e.target.value)} data-testid="clause-reimbursement-days" />
          </label>
        </div>
        {party === "barn" && (
          <fieldset className="mt-4" data-testid="clause-default-approvers">
            <legend className="label-eyebrow mb-1.5">Who may approve when the owner has recorded nothing, paragraph 1</legend>
            <div className="flex flex-wrap gap-4">
              {APPROVER_CHOICES.map((c) => (
                <label key={c.key} className="flex items-center gap-2 text-[15px] text-equine-ivory">
                  <input type="checkbox" checked={form.default_approvers.includes(c.key)} onChange={() => toggleApprover(c.key)}
                    data-testid={`clause-approver-${c.key}`} /> {c.label}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        <div className="mt-4 space-y-3">
          {choicesFor(excludeOffered).map((c) => (
            <fieldset key={c.key} data-testid={`clause-choice-${c.key}`}>
              <legend className="text-[15px] text-equine-ivory">{c.label} <span className="text-equine-inkMuted text-sm">({c.where})</span></legend>
              <div className="flex gap-4 mt-1">
                {[[true, "Include"], [false, "Leave out"]].map(([value, text]) => (
                  <label key={text} className="flex items-center gap-2 text-sm text-equine-ivory">
                    <input type="radio" name={c.key} checked={form[c.key] === value} onChange={() => set(c.key, value)}
                      data-testid={`clause-choice-${c.key}-${value ? "include" : "leave-out"}`} /> {text}
                  </label>
                ))}
              </div>
            </fieldset>
          ))}
        </div>
        {excludeDropped && (
          <p className="text-sm text-equine-inkMuted mt-3" data-testid="emergency-care-clause-exclude-dropped">
            Your current version says another vet may be called only if not listed as excluded. Saving a new version leaves
            that out, because owners can't list approved and excluded vets right now.
          </p>
        )}
        </fieldset>
      </Card>

      <Card className="mb-6" data-testid="emergency-care-clause-preview-card">
        <h3 className="font-display text-2xl text-equine-ivory mb-3">What Clients Read</h3>
        {!blanks ? (
          <p className="text-[15px] text-equine-inkMuted" data-testid="emergency-care-clause-incomplete">Answer every blank to see the finished clause.</p>
        ) : previewError ? (
          <div>
            <p role="alert" className="text-[15px] text-equine-clay" data-testid="emergency-care-clause-preview-error">{previewError}</p>
            <button type="button" className="btn-secondary text-sm !py-2 !px-3 mt-3" onClick={() => setPreviewTry((n) => n + 1)}
              data-testid="emergency-care-clause-preview-retry">Try Again</button>
          </div>
        ) : preview ? (
          <Paragraphs title={preview.title} paragraphs={preview.paragraphs} testid="emergency-care-clause-preview" />
        ) : (
          <p className="text-[15px] text-equine-inkMuted">Preparing the clause…</p>
        )}
        <div className="flex justify-end mt-4">
          <button type="button" className="btn-primary disabled:opacity-50" onClick={save}
            disabled={!blanks || !preview || unchanged || saving || Boolean(stale)} data-testid="emergency-care-clause-save">
            {saving ? "Saving…" : unchanged ? "Saved" : current ? "Save as a New Version" : "Save"}
          </button>
        </div>
      </Card>
    </div>
  );
}
