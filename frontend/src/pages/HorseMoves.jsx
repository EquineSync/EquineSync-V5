// FD-2026-10-05-49: move a horse to a new facility or a new trainer. The owner
// stays the owner. The passport and a cleaned copy of the care history go with
// the horse; the barn it leaves keeps its own records until it deletes them.
import React, { useCallback, useEffect, useState } from "react";
import { ArrowRightLeft, Search } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
const STATUS = {
  awaiting_owner: "Waiting for the owner", awaiting_destination: "Waiting for the new barn",
  awaiting_new_trainer: "Waiting for the new trainer", awaiting_release: "Waiting for the current trainer",
  completed: "Completed", declined: "Declined", cancelled: "Cancelled",
};
const TONE = { completed: "success", declined: "neutral", cancelled: "neutral" };
export const OWNER_OUTCOME = {
  moved_with_horse: "The owner's account moved to the new barn with the horse.",
  stays_other_horses: "The owner has another horse still at the old barn, so their account stays there. They will not see this horse in the app from that account. For now the new barn can invite them at a second email address; one sign-in across several barns is not built yet.",
  already_at_destination: "The owner's account was already at the new barn.",
  account_elsewhere: "The owner's account belongs to a different barn and was not changed.",
  no_account: "The owner has no account yet; the new barn can invite them.",
};

function MoveRow({ move, onAct }) {
  const where = move.kind === "facility"
    ? `to ${move.destination_barn_name || "another barn"}`
    : `to trainer ${move.to_trainer_name || ""}${move.from_trainer_name ? ` from ${move.from_trainer_name}` : ""}`;
  return (
    <div className="py-3 hairline" data-testid={`horse-move-${move.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[14px] text-equine-ivory">{move.horse_name || "Horse"} <span className="text-equine-platinum/70">{where}</span></div>
          <div className="text-[12px] text-equine-platinum/55 mt-0.5">Started {fmtDate(move.created_at)} by {move.initiated_by_name}{move.note ? ` · ${move.note}` : ""}{move.decline_reason ? ` · ${move.decline_reason}` : ""}</div>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <StatusPill tone={TONE[move.status] || "warning"}>{STATUS[move.status] || move.status}</StatusPill>
          {move.can_answer && (
            <>
              <button type="button" onClick={() => onAct(move, "approve")} className="btn-primary !py-1.5 !px-3 text-[12.5px]" data-testid={`horse-move-approve-${move.id}`}>{move.status === "awaiting_destination" ? "Accept the horse" : "Agree"}</button>
              <button type="button" onClick={() => onAct(move, "decline")} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`horse-move-decline-${move.id}`}>Decline</button>
            </>
          )}
          {move.can_cancel && <button type="button" onClick={() => onAct(move, "cancel")} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`horse-move-cancel-${move.id}`}>Cancel</button>}
          {move.can_delete_own_training && <button type="button" onClick={() => onAct(move, "delete-my-training")} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`horse-move-delete-training-${move.id}`}>Delete my training records</button>}
          {move.can_delete_retained && <button type="button" onClick={() => onAct(move, "delete-retained")} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`horse-move-delete-${move.id}`}>Delete the records we kept</button>}
        </div>
      </div>
      {move.status === "completed" && move.kind === "facility" && move.owner_account_outcome && (
        <div className={`text-[12.5px] mt-2 ${move.owner_account_outcome === "stays_other_horses" ? "text-equine-amber" : "text-equine-platinum/65"}`} data-testid={`horse-move-owner-${move.id}`}>
          {OWNER_OUTCOME[move.owner_account_outcome]}
        </div>
      )}
      {move.retained_deleted_at && <div className="text-[12px] text-equine-platinum/55 mt-1">The old barn deleted its kept records on {fmtDate(move.retained_deleted_at)}.</div>}
    </div>
  );
}

export default function HorseMoves() {
  const [moves, setMoves] = useState([]);
  const [horses, setHorses] = useState([]);
  const [kind, setKind] = useState("facility");
  const [horseId, setHorseId] = useState("");
  const [query, setQuery] = useState("");
  const [barns, setBarns] = useState(null);
  const [barn, setBarn] = useState(null);
  const [trainers, setTrainers] = useState([]);
  const [trainerId, setTrainerId] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => api.get("/horse-moves").then((r) => setMoves(Array.isArray(r.data) ? r.data : [])).catch(() => setMoves([])), []);
  useEffect(() => { load(); api.get("/horses").then((r) => setHorses(Array.isArray(r.data) ? r.data : [])).catch(() => setHorses([])); }, [load]);
  useEffect(() => {
    setTrainerId(""); setTrainers([]);
    if (kind === "trainer" && horseId) {
      api.get("/horse-moves/trainers", { params: { horse_id: horseId } }).then((r) => setTrainers(Array.isArray(r.data) ? r.data : [])).catch(() => setTrainers([]));
    }
  }, [kind, horseId]);

  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);
  const search = async (e) => {
    e.preventDefault(); setBarn(null);
    try { const r = await api.get("/horse-moves/barns", { params: { q: query.trim() } }); setBarns(Array.isArray(r.data) ? r.data : []); }
    catch (err) { fail(err, "Could not search"); }
  };
  const start = async () => {
    setBusy(true);
    try {
      if (kind === "facility") await api.post("/horse-moves/facility", { horse_id: horseId, destination_barn_id: barn.id, note: note.trim() || null });
      else await api.post("/horse-moves/trainer", { horse_id: horseId, new_trainer_user_id: trainerId, note: note.trim() || null });
      toast.success("Move started"); setHorseId(""); setBarn(null); setBarns(null); setQuery(""); setNote(""); setTrainerId(""); load();
    } catch (err) { fail(err, "Could not start the move"); }
    finally { setBusy(false); }
  };
  const act = async (move, verb) => {
    let body = {};
    if (verb === "decline") { const reason = window.prompt("Reason (optional, shown to the others involved)"); if (reason === null) return; body = { reason: reason.trim() || null }; }
    if (verb === "delete-my-training" && !window.confirm(`Permanently delete your own training records for ${move.horse_name}? The barn's records and other trainers' records are not affected. This cannot be undone.`)) return;
    if (verb === "delete-retained" && !window.confirm(`Permanently delete the records this barn kept about ${move.horse_name}? Trainers' own training records and the new barn's copies are not affected. This cannot be undone.`)) return;
    if (verb === "approve" && move.status === "awaiting_destination" && !window.confirm(`Accept ${move.horse_name} into this barn? Its passport and care history come with it.`)) return;
    try { await api.post(`/horse-moves/${move.id}/${verb}`, body); load(); }
    catch (err) { fail(err, "Could not save"); }
  };

  const ready = horseId && (kind === "facility" ? !!barn : !!trainerId);
  const waiting = moves.filter((m) => m.can_answer);
  const rest = moves.filter((m) => !m.can_answer);

  return (
    <div data-testid="horse-moves-page">
      <PageHeader eyebrow="Horses" title="Move a horse"
        subtitle="When a horse changes barn or trainer. The owner stays the owner. The passport and care history go with the horse; the barn it leaves keeps its own notes until it chooses to delete them." />

      {waiting.length > 0 && (
        <Card className="mb-6 !border-equine-amber/40" data-testid="horse-moves-waiting">
          <h3 className="font-display text-2xl text-equine-ivory">Waiting on you</h3>
          {waiting.map((m) => <MoveRow key={m.id} move={m} onAct={act} />)}
        </Card>
      )}

      <Card data-testid="horse-moves-start">
        <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><ArrowRightLeft className="w-5 h-5 text-equine-lilac" /> Start a move</h3>
        <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="block"><div className="label-eyebrow mb-1.5">Horse</div>
            <select value={horseId} onChange={(e) => setHorseId(e.target.value)} className={input} data-testid="horse-moves-horse">
              <option value="">Choose a horse…</option>
              {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Moving to</div>
            <select value={kind} onChange={(e) => setKind(e.target.value)} className={input} data-testid="horse-moves-kind">
              <option value="facility">A new barn</option>
              <option value="trainer">A new trainer at the same barn</option>
            </select></label>
        </div>

        {kind === "facility" && (
          <div className="mt-3">
            <form onSubmit={search} className="flex gap-2 flex-wrap items-end">
              <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">New barn's name (3 letters or more)</div>
                <input value={query} onChange={(e) => setQuery(e.target.value)} className={input} data-testid="horse-moves-query" /></label>
              <button type="submit" disabled={query.trim().length < 3} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-40" data-testid="horse-moves-search"><Search className="w-4 h-4" /> Search</button>
            </form>
            {barns && barns.length === 0 && <div className="text-[13px] text-equine-platinum/60 mt-2" data-testid="horse-moves-none">No barn found by that name. A barn has to be on EquineSync to receive a horse.</div>}
            {barns && barns.map((b) => (
              <label key={b.id} className="flex items-center gap-2.5 py-2 text-[14px] text-equine-ivory" data-testid={`horse-moves-barn-${b.id}`}>
                <input type="radio" name="destination" checked={barn?.id === b.id} onChange={() => setBarn(b)} /> {b.name}
              </label>
            ))}
            <p className="text-[12.5px] text-equine-platinum/60 mt-2 max-w-2xl">The new barn's management accepts the horse. If you are not the owner, the owner agrees first. Stall, turnout group and trainer are cleared on arrival; staff names and costs do not travel.</p>
          </div>
        )}

        {kind === "trainer" && (
          <label className="block mt-3"><div className="label-eyebrow mb-1.5">New trainer</div>
            <select value={trainerId} onChange={(e) => setTrainerId(e.target.value)} disabled={!horseId} className={input} data-testid="horse-moves-trainer">
              <option value="">{horseId ? "Choose a trainer…" : "Choose a horse first"}</option>
              {trainers.filter((t) => !t.current).map((t) => <option key={t.id} value={t.id}>{t.full_name}</option>)}
            </select>
            <p className="text-[12.5px] text-equine-platinum/60 mt-2 max-w-2xl">The new trainer accepts. If you are the new trainer asking for the horse, the current trainer or barn management releases it. The current trainer keeps their own session notes.</p>
          </label>
        )}

        <label className="block mt-3"><div className="label-eyebrow mb-1.5">A note for the others involved (optional)</div>
          <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} className={input} data-testid="horse-moves-note" /></label>
        <div className="mt-3 flex justify-end"><button type="button" disabled={!ready || busy} onClick={start} className="btn-primary disabled:opacity-40" data-testid="horse-moves-submit">Start the move</button></div>
      </Card>

      <Card className="mt-6" data-testid="horse-moves-list">
        <h3 className="font-display text-2xl text-equine-ivory">Moves</h3>
        {rest.length === 0 && <div className="text-[12.5px] text-equine-platinum/55 mt-3" data-testid="horse-moves-empty">No moves yet.</div>}
        {rest.map((m) => <MoveRow key={m.id} move={m} onAct={act} />)}
      </Card>
    </div>
  );
}
