import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
// FD-2026-10-02-43 items 6 and 8: standing privileges between barn members.
// Invoice authority: the facility's owner or manager lets a trainer void,
// refund and credit the barn's invoices. Lesson cover: one trainer offers
// another the right to act on their lessons; it counts once accepted, and
// either of them can end it.
import React, { useCallback, useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { toast } from "sonner";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";
const TONE = { active: "success", pending: "warning", declined: "neutral", revoked: "neutral" };
const STATUS = { active: "Active", pending: "Waiting for an answer", declined: "Declined", revoked: "Ended" };

function GrantRow({ grant, me, canEnd, onAct }) {
  const mine = grant.grantee_user_id === me;
  return (
    <div className="py-2.5 hairline flex items-center justify-between gap-3 flex-wrap" data-testid={`barn-grant-${grant.id}`}>
      <div className="text-[15px] text-equine-inkMuted">
        {grant.kind === "lesson_cover"
          ? <>{grant.grantee_name} may cover {grant.grantor_name}'s lessons</>
          : grant.kind === "invoice_draft_preparation" ? <>{grant.grantee_name} may prepare invoice drafts only (named by {grant.grantor_name}); no Send or financial authority</>
          : <>{grant.grantee_name} may void, refund and credit the facility's invoices (named by {grant.grantor_name})</>}
      </div>
      <div className="flex items-center gap-2">
        <StatusPill tone={TONE[grant.status] || "neutral"}>{STATUS[grant.status] || grant.status}</StatusPill>
        {grant.status === "pending" && mine && (
          <>
            <button type="button" onClick={() => onAct(grant, "accept")} className="btn-primary !py-1.5 !px-3 text-sm" data-testid={`barn-grant-accept-${grant.id}`}>Accept</button>
            <button type="button" onClick={() => onAct(grant, "decline")} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`barn-grant-decline-${grant.id}`}>Decline</button>
          </>
        )}
        {["active", "pending"].includes(grant.status) && canEnd(grant) && !(grant.status === "pending" && mine) && (
          <button type="button" onClick={() => onAct(grant, "revoke")} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`barn-grant-revoke-${grant.id}`}>End</button>
        )}
      </div>
    </div>
  );
}

export default function BarnGrantsCard({ user, className = "" }) {
  const [data, setData] = useState(null);
  const [invoiceTrainer, setInvoiceTrainer] = useState("");
  const [coverTrainer, setCoverTrainer] = useState("");
  const [draftStaff, setDraftStaff] = useState("");
  const editor = useCareEditor({ name: "access_barn", subjectId: null, form: { invoiceTrainer, coverTrainer, draftStaff },
    setForm: saved => { setInvoiceTrainer(saved.invoiceTrainer || ""); setCoverTrainer(saved.coverTrainer || ""); setDraftStaff(saved.draftStaff || ""); },
    label: "Barn privileges", holdsInput: saved => Boolean(saved.invoiceTrainer || saved.coverTrainer || saved.draftStaff),
    onSuccess: (_result, action) => {
      if (action === "invoice") setInvoiceTrainer(""); if (action === "cover") setCoverTrainer(""); if (action === "draft") setDraftStaff("");
      return load();
    }, onLock: () => setData(null) });
  const read = editor.read;
  const load = useCallback(() => read("/barn-grants").then((r) => setData(r.data)).catch(() => setData(null)), [read]);
  useEffect(() => { load(); }, [load]);
  if (!data) return null;

  const post = async (action, body, done) => {
    try { if (editor.disabled || !await editor.execute(action, body)) return; toast.success(done); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not save"); }
  };
  const act = (grant, verb) => post(verb, { grant_id: grant.id }, verb === "accept" ? "Accepted" : verb === "decline" ? "Declined" : "Ended");
  const me = user?.id;
  const canEndCover = (g) => data.can_grant_invoice_authority || g.grantor_user_id === me || g.grantee_user_id === me;
  const canEndInvoice = () => data.can_grant_invoice_authority;

  return (
    <Card className={className} data-testid="barn-grants-card">
      <CareEditorStatus editor={editor} /><div className="label-eyebrow">Privileges</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><KeyRound className="w-5 h-5 text-equine-lilac" /> Granted privileges</h3>

      <div className="mt-4" data-testid="barn-grants-invoice">
        <div className="text-equine-ivory text-[15px]">Invoice authority</div>
        <p className="text-equine-inkMuted text-sm mt-1 max-w-xl">
          A trainer can always void, refund and credit the invoices they raised themselves. For the facility's own invoices, the owner and manager can, and anyone else on staff only while named here.
          {!data.can_grant_invoice_authority && (data.my_invoice_authority ? " You are named for the facility's invoices now." : " You are not named for the facility's invoices.")}
        </p>
        {data.can_grant_invoice_authority && (
          <div className="mt-3 flex gap-2 flex-wrap items-end">
            <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Staff member or trainer</div>
              <select disabled={editor.busy || editor.pending || editor.locked} value={invoiceTrainer} onChange={(e) => setInvoiceTrainer(e.target.value)} className={input} data-testid="barn-grants-invoice-trainer">
                <option value="">Choose a person…</option>
                {(data.staff || data.trainers).map((t) => <option key={t.id} value={t.id}>{t.full_name}{t.role ? ` (${String(t.role).replace(/_/g, " ")})` : ""}</option>)}
              </select></label>
            <button type="button" disabled={!invoiceTrainer || editor.disabled} onClick={() => { post("invoice", { trainer_user_id: invoiceTrainer }, "Granted"); }} className="btn-primary disabled:opacity-40" data-testid="barn-grants-invoice-grant">Grant</button>
          </div>
        )}
        {data.invoice_authority.map((g) => <GrantRow key={g.id} grant={g} me={me} canEnd={canEndInvoice} onAct={act} />)}
      </div>

      <div className="mt-6" data-testid="barn-grants-draft">
        <div className="text-equine-ivory text-[15px]">Invoice draft preparation</div>
        <p className="text-equine-inkMuted text-sm mt-1">A named staff member may prepare their own invoice drafts. This does not permit Send, refunds, credits, payments or payout management.</p>
        {data.can_grant_invoice_draft_preparation && <div className="mt-3 flex gap-2 flex-wrap items-end">
          <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Staff member preparing drafts</div>
            <select disabled={editor.busy || editor.pending || editor.locked} value={draftStaff} onChange={(e) => setDraftStaff(e.target.value)} className={input} data-testid="barn-grants-draft-staff">
              <option value="">Choose a person…</option>
              {(data.staff || []).map((person) => <option key={person.id} value={person.id}>{person.full_name}</option>)}
            </select></label>
          <button type="button" disabled={!draftStaff || editor.disabled} onClick={() => post("draft", { trainer_user_id: draftStaff }, "Draft preparation granted")} className="btn-primary disabled:opacity-40" data-testid="barn-grants-draft-grant">Grant draft preparation</button>
        </div>}
        {(data.invoice_draft_preparation || []).map((grant) => <GrantRow key={grant.id} grant={grant} me={me} canEnd={() => data.can_grant_invoice_draft_preparation === true} onAct={act} />)}
      </div>

      <div className="mt-6" data-testid="barn-grants-cover">
        <div className="text-equine-ivory text-[15px]">Lesson cover</div>
        <p className="text-equine-inkMuted text-sm mt-1 max-w-xl">
          A trainer works on their own lessons. To let another trainer cover them, the trainer offers it and the other trainer accepts. Either can end it at any time.
        </p>
        {data.can_offer_lesson_cover && (
          <div className="mt-3 flex gap-2 flex-wrap items-end">
            <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Trainer who may cover my lessons</div>
              <select disabled={editor.busy || editor.pending || editor.locked} value={coverTrainer} onChange={(e) => setCoverTrainer(e.target.value)} className={input} data-testid="barn-grants-cover-trainer">
                <option value="">Choose a trainer…</option>
                {data.trainers.map((t) => <option key={t.id} value={t.id}>{t.full_name}</option>)}
              </select></label>
            <button type="button" disabled={!coverTrainer || editor.disabled} onClick={() => { post("cover", { trainer_user_id: coverTrainer }, "Offer sent"); }} className="btn-primary disabled:opacity-40" data-testid="barn-grants-cover-offer">Offer</button>
          </div>
        )}
        {data.lesson_cover.map((g) => <GrantRow key={g.id} grant={g} me={me} canEnd={canEndCover} onAct={act} />)}
        {!data.lesson_cover.length && <div className="text-sm text-equine-inkMuted mt-2">No cover arrangements yet.</div>}
      </div>
    </Card>
  );
}
