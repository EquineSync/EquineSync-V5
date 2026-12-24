import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "../components/CareEditorStatus";
// FD-2026-10-05-49: move a horse to a new facility or a new trainer. The owner
// stays the owner. The passport and a cleaned copy of the care history go with
// the horse; the barn it leaves keeps its own records until it deletes them.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRightLeft, Search } from "lucide-react";
import { toast } from "sonner";
import { fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { Card, PageHeader, StatusPill } from "../components/Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";
const STATUS = {
  awaiting_owner: "Waiting for the owner", awaiting_destination: "Waiting for the new barn",
  awaiting_new_trainer: "Waiting for the new trainer", awaiting_release: "Waiting for the current trainer",
  completed: "Completed", declined: "Declined", cancelled: "Cancelled",
};
const TONE = { completed: "success", declined: "neutral", cancelled: "neutral" };
// The clinical archive (the lead on #1672, 8028475205 and 8033271976): the old barn's removal archives the horse's health
// records for at least seven years, out of its sight, keeps a visit another horse still needs here, and deletes the rest.
export const retainedRemovalConfirm = (horse) => `Remove what you kept about ${horse}? Its vet, farrier, injury, medication and wellness records are kept for at least seven years, and your barn won't see them. A vet or farrier visit shared with another horse whose records you still keep stays, for that horse. Its daily checks, alerts and feed tasks are deleted. This can't be undone.`;

export const OWNER_OUTCOME = {
  moved_with_horse: "The owner's account moved to the new barn with the horse. They are no longer a member of the old barn, which can invite them again.",
  stays_other_horses: "The owner has another horse still at the old barn, so their account stays there and they have been added to the new barn as well. They switch between the two with the \"Working in\" menu at the bottom of the side menu.",
  already_at_destination: "The owner's account was already at the new barn.",
  stays_other_role: "The owner has another role at the old barn (for example rider or parent), so their account stays there and they have been added to the new barn as an owner.",
  stays_staff: "The owner works at the old barn, so their account stays there and they have been added to the new barn as an owner.",
  account_elsewhere: "The owner's account belongs to a different barn and was not moved. If this was their last horse at the old barn, their owner membership there has ended.",
  no_account: "The owner has no account yet; the new barn can invite them.",
};

const EMPTY_DECISION = {verb:"",reason:""};
const EMPTY_MOVE = {kind:"facility",horseId:"",query:"",barn:null,trainerId:"",note:""};

function MoveRow({ move, onSaved, minor }) {
  const [form,setForm]=useState(EMPTY_DECISION);
  const editor=useCareEditor({name:"horse_move_action",subjectId:move.id,form,setForm,emptyForm:EMPTY_DECISION,label:"Horse move decision",onSuccess:onSaved});
  const onAct=async(row,verb)=>{
    if(verb==="decline"){setForm({...form,verb});return;}
    if(["approve","delete-my-training","delete-retained"].includes(verb)&&!window.confirm(verb === "delete-retained" ? retainedRemovalConfirm(row.horse_name) : verb.startsWith("delete") ? `Permanently remove only the eligible records for ${row.horse_name}? This cannot be undone.` : `Confirm this current move decision for ${row.horse_name}?`))return;
    await editor.execute(verb,{...(["approve","delete-my-training","delete-retained"].includes(verb)?{confirmed:true}:{})});
  };
  const where = move.kind === "facility"
    ? `to ${move.destination_barn_name || "another barn"}`
    : `to trainer ${move.to_trainer_name || ""}${move.from_trainer_name ? ` from ${move.from_trainer_name}` : ""}`;
  return (
    <div className="py-3 hairline" data-testid={`horse-move-${move.id}`}>
      <CareEditorStatus editor={editor} />
      {form.verb==="decline" && <div><label>Reason (optional)<input disabled={editor.busy || editor.pending || editor.locked} value={form.reason} onChange={e=>setForm({...form,reason:e.target.value})} className={input} /></label><button type="button" disabled={editor.disabled} onClick={()=>editor.execute("decline",{reason:form.reason.trim()||null})}>Confirm decline</button><button type="button" onClick={()=>editor.guardLeave(()=>setForm({...form,verb:""}))}>Keep open</button></div>}
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[15px] text-equine-ivory">{move.horse_name || "Horse"} <span className="text-equine-inkMuted">{where}</span></div>
          <div className="text-sm text-equine-inkMuted mt-0.5">Started {fmtDate(move.created_at)} by {move.initiated_by_name}{move.note ? ` · ${move.note}` : ""}{move.decline_reason ? ` · ${move.decline_reason}` : ""}</div>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <StatusPill tone={TONE[move.status] || "warning"}>{STATUS[move.status] || move.status}</StatusPill>
          {move.can_answer && !minor && (
            <>
              <button type="button" disabled={editor.disabled} onClick={() => onAct(move, "approve")} className="btn-primary !py-1.5 !px-3 text-sm" data-testid={`horse-move-approve-${move.id}`}>{move.status === "awaiting_destination" ? "Accept the horse" : "Agree"}</button>
              <button type="button" disabled={editor.disabled} onClick={() => onAct(move, "decline")} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`horse-move-decline-${move.id}`}>Decline</button>
            </>
          )}
          {move.can_cancel && !minor && <button type="button" disabled={editor.disabled} onClick={() => onAct(move, "cancel")} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`horse-move-cancel-${move.id}`}>Cancel</button>}
          {move.can_delete_own_training && <button type="button" disabled={editor.disabled} onClick={() => onAct(move, "delete-my-training")} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`horse-move-delete-training-${move.id}`}>Delete my training records</button>}
          {move.can_delete_retained && <button type="button" disabled={editor.disabled} onClick={() => onAct(move, "delete-retained")} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`horse-move-delete-${move.id}`}>Remove the Records We Kept</button>}
        </div>
      </div>
      {move.status === "completed" && move.kind === "facility" && move.owner_account_outcome && (
        <div className={`text-sm mt-2 ${move.owner_account_outcome === "stays_other_horses" ? "text-equine-ink font-medium" : "text-equine-inkMuted"}`} data-testid={`horse-move-owner-${move.id}`}>
          {OWNER_OUTCOME[move.owner_account_outcome]}
        </div>
      )}
      {move.retained_deleted_at && <div className="text-sm text-equine-inkMuted mt-1" data-testid={`horse-move-retained-${move.id}`}>The old barn removed what it kept on {fmtDate(move.retained_deleted_at)}. Its health records are kept for at least seven years, out of the barn's sight.</div>}
      {/* The lead on #1672 (8023155691): one neutral sentence when a legal hold kept records back, never the hold. */}
      {!move.retained_deleted_at && move.retained_kept_back > 0 && <div className="text-sm text-equine-inkMuted mt-1" data-testid={`horse-move-kept-back-${move.id}`}>Some records must be kept for now and were not deleted.</div>}
    </div>
  );
}

export default function HorseMoves() {
  const [moves, setMoves] = useState([]);
  const [horses, setHorses] = useState([]);
  const [kind, setKind] = useState("facility");
  const [horseId, setHorseId] = useState("");
  const [query, setQuery] = useState("");
  const searchGeneration = useRef(0);
  useEffect(() => () => { searchGeneration.current += 1; }, []);
  const [barns, setBarns] = useState(null);
  const [barn, setBarn] = useState(null);
  const [trainers, setTrainers] = useState([]);
  const [trainerId, setTrainerId] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const editor=useCareEditor({name:"horse_move",subjectId:null,form:{kind,horseId,query,barn,trainerId,note},setForm:saved=>{setKind(saved.kind||"facility");setHorseId(saved.horseId||"");setQuery(saved.query||"");setBarn(saved.barn||null);setTrainerId(saved.trainerId||"");setNote(saved.note||"");},emptyForm:EMPTY_MOVE,label:"Start a horse move",onSuccess:()=>{setBarns(null);return load();},onLock:()=>{setMoves([]);setHorses([]);setTrainers([]);setBarns(null);}});
  const read=editor.read;

  const load = useCallback(() => read("/horse-moves").then((r) => setMoves(Array.isArray(r.data) ? r.data : [])).catch(() => setMoves([])), [read]);
  useEffect(() => { load(); read("/horses").then((r) => setHorses(Array.isArray(r.data) ? r.data : [])).catch(() => setHorses([])); }, [load,read]);
  useEffect(() => {
    let current=true; setTrainers([]);
    if (kind === "trainer" && horseId) {
      read("/horse-moves/trainers", { params: { horse_id: horseId } }).then((r) => {if(current)setTrainers(Array.isArray(r.data) ? r.data : []);}).catch(() => {if(current)setTrainers([]);});
    }
    return ()=>{current=false;};
  }, [kind, horseId,read]);

  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);
  const search = async (e) => {
    e.preventDefault(); setBarn(null);
    const generation = ++searchGeneration.current;
    try { const r = await read("/horse-moves/barns", { params: { q: query.trim() } }); if (generation === searchGeneration.current) setBarns(Array.isArray(r.data) ? r.data : []); }
    catch (err) { if (generation === searchGeneration.current) fail(err, "Could not search"); }
  };
  const start = async () => {
    setBusy(true);
    try {
      if (kind === "facility") { if(!await editor.execute("facility", { horse_id: horseId, destination_barn_id: barn.id, note: note.trim() || null }))return; }
      else { if(!await editor.execute("trainer", { horse_id: horseId, new_trainer_user_id: trainerId, note: note.trim() || null }))return; }
      toast.success("Move started");
    } catch (err) { fail(err, "Could not start the move"); }
    finally { setBusy(false); }
  };

  const ready = horseId && (kind === "facility" ? !!barn : !!trainerId);
  const minor = isMinorAccount(useAuth()?.user);   // founder C103: a minor sees the moves and acts on none
  const waiting = moves.filter((m) => m.can_answer && !minor);
  const rest = moves.filter((m) => !m.can_answer || minor);

  return (
    <div data-testid="horse-moves-page">
      <PageHeader eyebrow="Horses" title="Move a horse"
        subtitle="When a horse changes barn or trainer. The owner stays the owner. The passport and care history go with the horse; the barn it leaves keeps its own notes until it chooses to delete them." />

      {waiting.length > 0 && (
        <Card className="mb-6 !border-equine-amber/40" data-testid="horse-moves-waiting">
          <h3 className="font-display text-2xl text-equine-ivory">Waiting on you</h3>
          {waiting.map((m) => <MoveRow key={m.id} move={m} onSaved={load} minor={minor} />)}
        </Card>
      )}

      <CareEditorStatus editor={editor} /><Card data-testid="horse-moves-start">
        {minor && <p className="text-sm text-equine-inkMuted mb-2" data-testid="horse-moves-minor">A minor can't start a move. Ask your guardian or the barn.</p>}
        <fieldset disabled={minor || busy || editor.busy || editor.pending || editor.locked}><h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><ArrowRightLeft className="w-5 h-5 text-equine-lilac" /> Start a move</h3>
        <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="block"><div className="label-eyebrow mb-1.5">Horse</div>
            <select disabled={editor.busy || editor.pending || editor.locked} value={horseId} onChange={(e) => {setTrainerId("");setHorseId(e.target.value);}} className={input} data-testid="horse-moves-horse">
              <option value="">Choose a horse…</option>
              {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Moving to</div>
            <select disabled={editor.busy || editor.pending || editor.locked} value={kind} onChange={(e) => {setTrainerId("");setKind(e.target.value);}} className={input} data-testid="horse-moves-kind">
              <option value="facility">A new barn</option>
              <option value="trainer">A new trainer at the same barn</option>
            </select></label>
        </div>

        {kind === "facility" && (
          <div className="mt-3">
            <form onSubmit={search} className="flex gap-2 flex-wrap items-end">
              <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">New barn's name (3 letters or more)</div>
                <input disabled={editor.busy || editor.pending || editor.locked} value={query} onChange={(e) => { searchGeneration.current += 1; setBarns(null); setBarn(null); setQuery(e.target.value); }} className={input} data-testid="horse-moves-query" /></label>
              <button type="submit" disabled={query.trim().length < 3} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-40" data-testid="horse-moves-search"><Search className="w-4 h-4" /> Search</button>
            </form>
            {barns && barns.length === 0 && <div className="text-sm text-equine-inkMuted mt-2" data-testid="horse-moves-none">No barn found by that name. A barn has to be on EquineSync to receive a horse.</div>}
            {barns && barns.map((b) => (
              <label key={b.id} className="flex items-center gap-2.5 py-2 text-[15px] text-equine-ivory" data-testid={`horse-moves-barn-${b.id}`}>
                <input disabled={editor.busy || editor.pending || editor.locked} type="radio" name="destination" checked={barn?.id === b.id} onChange={() => setBarn(b)} /> {b.name}
              </label>
            ))}
            <p className="text-sm text-equine-inkMuted mt-2 max-w-2xl">The new barn's management accepts the horse. If you are not the owner, the owner agrees first. Stall, turnout group and trainer are cleared on arrival; staff names and costs do not travel.</p>
          </div>
        )}

        {kind === "trainer" && (
          <label className="block mt-3"><div className="label-eyebrow mb-1.5">New trainer</div>
            <select value={trainerId} onChange={(e) => setTrainerId(e.target.value)} disabled={(!horseId) || editor.busy || editor.pending || editor.locked} className={input} data-testid="horse-moves-trainer">
              <option value="">{horseId ? "Choose a trainer…" : "Choose a horse first"}</option>
              {trainers.filter((t) => !t.current).map((t) => <option key={t.id} value={t.id}>{t.full_name}</option>)}
            </select>
            <p className="text-sm text-equine-inkMuted mt-2 max-w-2xl">The new trainer accepts. If you are the new trainer asking for the horse, the current trainer or barn management releases it. The current trainer keeps their own session notes.</p>
          </label>
        )}

        <label className="block mt-3"><div className="label-eyebrow mb-1.5">A note for the others involved (optional)</div>
          <input disabled={editor.busy || editor.pending || editor.locked} value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} className={input} data-testid="horse-moves-note" /></label>
        <div className="mt-3 flex justify-end"><button type="button" disabled={!ready || busy || editor.disabled} onClick={start} className="btn-primary disabled:opacity-40" data-testid="horse-moves-submit">Start the move</button></div></fieldset>
      </Card>

      <Card className="mt-6" data-testid="horse-moves-list">
        <h3 className="font-display text-2xl text-equine-ivory">Moves</h3>
        {rest.length === 0 && <div className="text-sm text-equine-inkMuted mt-3" data-testid="horse-moves-empty">No moves yet.</div>}
        {rest.map((m) => <MoveRow key={m.id} move={m} onSaved={load} minor={minor} />)}
      </Card>
    </div>
  );
}
