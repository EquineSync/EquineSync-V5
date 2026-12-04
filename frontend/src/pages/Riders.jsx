import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Plus } from "lucide-react";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill, Empty } from "../components/Primitives";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "../components/FinanceRecovery";
import QuickAddSheet from "../components/QuickAddSheet";

const ADD_FIELDS = [
  { key: "full_name", label: "Rider name", required: true, full: true, placeholder: "Rider name" },
  // F-25-1: required. A rider with no age is refused on every payment path.
  { key: "age", label: "Age", type: "number", required: true },
  { key: "skill_level", label: "Skill level", kind: "select", opts: ["beginner", "intermediate", "advanced"] },
  { key: "goals", label: "Goals / focus", full: true, kind: "textarea", rows: 2, placeholder: "Training goals" },
  { key: "emergency_contact", label: "Emergency contact", full: true, placeholder: "Phone number" },
];

export default function Riders() {
  const [riders, setRiders] = useState([]);
  const [addOpen, setAddOpen] = useState(false);
  // Safeguarding, 2 Oct 2026: an adult rider can be linked to the owner or
  // parent account that pays for them; a minor is linked through a guardian.
  const [payers, setPayers] = useState([]);

  const isAdult = (r) => String(r.minor_status || "") === "adult" || Number(r.age) >= 18;
  const [ageDraft, setAgeDraft] = useState({});
  const [accountDraft, setAccountDraft] = useState({});
  const privateForm = useMemo(() => ({ ageDraft, accountDraft }), [ageDraft, accountDraft]);
  const editor = useFinanceEditor({ adapter: "rider_financial_identity", subjectId: "rider-identities", form: privateForm,
    emptyForm: { ageDraft: {}, accountDraft: {} }, setForm: value => { setAgeDraft(value.ageDraft); setAccountDraft(value.accountDraft); }, label: "Rider age and paying account", retainOnSuccess: () => true, onLock: () => { setRiders([]); setPayers([]); setAddOpen(false); }, onSuccess: () => load() });
  const { capture, requestConfig, setError: setRecoveryError } = editor;
  useEffect(() => { const current = capture(); api.get("/invoices/payers", requestConfig).then((r) => { if (current()) setPayers(Array.isArray(r.data) ? r.data : []); }).catch(() => { if (current()) setRecoveryError("Paying accounts are unavailable."); }); }, [capture, requestConfig, setRecoveryError]);
  const saveAge = async (rider) => {
    const age = Number(ageDraft[rider.id]);
    if (!(age >= 0 && age <= 120) || !Number.isSafeInteger(age) || ageDraft[rider.id] === undefined || ageDraft[rider.id] === "") return;
    try { await editor.execute("age", { target_id: rider.id, payload: { age } }); }
    catch (err) { window.alert(err?.response?.data?.detail || "Could not save the age."); }
  };
  const setAccount = async (rider, accountId) => {
    try { await editor.execute("account", { target_id: rider.id, payload: { account_user_id: accountId || null } }); }
    catch (err) { window.alert(err?.response?.data?.detail || "Could not link the account."); }
  };

  const load = useCallback(() => { const current = capture(); return api.get("/riders", requestConfig).then((r) => { if (current()) setRiders(r.data); }).catch(() => { if (current()) setRecoveryError("Riders are unavailable."); }); }, [capture, requestConfig, setRecoveryError]);
  useEffect(() => { load(); }, [load]);

  if (editor.locked) return <p>Protected rider inputs are locked. Reopen after signing in.</p>;
  return (
    <div data-testid="riders-page">
      <PageHeader
        eyebrow="Program"
        title="Riders"
        subtitle="Track skill development, goals and lesson progress across the rider roster."
        action={
          <button
            onClick={() => setAddOpen(true)}
            data-testid="riders-add-btn"
            className="btn-primary inline-flex items-center gap-2"
          >
            <Plus className="w-4 h-4" /> Add rider
          </button>
        }
      />

      <FinanceRecovery editor={editor} />
      {riders.length === 0 ? (
        <Empty>
          <div className="font-display text-2xl text-equine-ivory mb-1">No riders yet</div>
          <div className="text-[13px] text-equine-inkMuted mb-4">Add your first rider to schedule lessons and track development goals.</div>
          <button onClick={() => setAddOpen(true)} data-testid="riders-empty-add" className="btn-primary inline-flex items-center gap-2">
            <Plus className="w-4 h-4" /> Add first rider
          </button>
        </Empty>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {riders.map((r) => (
            <Card key={r.id} data-testid={`rider-${r.id}`}>
              <div className="flex items-start justify-between mb-2">
                <div className="font-display text-2xl text-equine-ivory">{r.full_name}</div>
                {r.skill_level && <StatusPill tone="neutral">{r.skill_level}</StatusPill>}
              </div>
              <a href={`/rider-profile-links?rider=${encodeURIComponent(r.id)}`} className="text-sm underline">
                Student profile link · Rider reference {r.id}
              </a>
              {r.goals && <div className="text-[13px] text-equine-ink mt-1">Goal: {r.goals}</div>}
              {r.emergency_contact && <div className="text-[12.5px] text-equine-inkMuted mt-2">Emergency: {r.emergency_contact}</div>}
              {r.needs_age && (
                <div className="mt-3 rounded-lg border border-equine-amber/40 bg-equine-amber/10 px-3 py-2.5" data-testid={`rider-needs-age-${r.id}`}>
                  <div className="text-[12px] text-equine-inkMuted mb-2">Age needed. Until it is recorded, no payment can be taken for this rider.</div>
                  <div className="flex items-center gap-2">
                    <input type="text" inputMode="numeric" min="0" max="120" value={ageDraft[r.id] ?? ""} onChange={(e) => setAgeDraft({ ...ageDraft, [r.id]: e.target.value })} placeholder="Age" aria-label={`Age for ${r.full_name}`} className="w-24 bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-[13px] min-h-[40px]" data-testid={`rider-age-input-${r.id}`} />
                    <button type="button" disabled={editor.disabled} onClick={() => saveAge(r)} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`rider-age-save-${r.id}`}>Save age</button>
                  </div>
                </div>
              )}
              {isAdult(r) && payers.length > 0 && (
                <label className="block text-[11.5px] text-equine-inkMuted mt-3">
                  Paying account
                  <select disabled={editor.disabled} value={accountDraft[r.id] ?? r.account_user_id ?? ""} onChange={(e) => setAccountDraft(v => ({ ...v, [r.id]: e.target.value }))} className="block mt-1 w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-[13px] min-h-[40px]" data-testid={`rider-account-${r.id}`}>
                    <option value="">Not linked</option>
                    {payers.map((p) => <option key={p.id} value={p.id}>{p.full_name}</option>)}
                  </select>
                  {accountDraft[r.id] !== undefined && <button type="button" className="btn-secondary mt-2" disabled={editor.disabled} onClick={() => setAccount(r, accountDraft[r.id])}>Save paying account</button>}
                </label>
              )}
            </Card>
          ))}
        </div>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add rider"
        eyebrow="Program"
        fields={ADD_FIELDS}
        endpoint="/riders"
        submitLabel="Add rider"
        testidPrefix="riders-add"
        onCreated={load}
      />
    </div>
  );
}
