import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-15-R004 slice 2: the trainer lets a rider's family select a lesson horse, from the horses the trainer approves for
// that rider (GET/PUT /lesson-horse-choices/{rider_id}, founder QR-115/117). The list is the trainer's own, one per rider;
// approving a request still books the horse through every booking check, and the trainer may assign another. Only a
// trainer keeps a list: anyone else, or lessons or the option switched off, sees nothing here.
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : fallback);
};
const sameSet = (a, b) => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
const formOf = (view) => ({ enabled: Boolean(view.enabled), horse_ids: [...(view.horse_ids || [])] });
const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

export default function LessonHorseChoices({ riders = [], horses = [] }) {
  const [riderId, setRiderId] = useState(riders[0]?.id || "");
  const [view, setView] = useState(null);
  const [form, setForm] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [failed, setFailed] = useState(false);
  const [gone, setGone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const loads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setView(null); setForm(null); setNotice(null); });
  const riderName = (id) => riders.find((rider) => rider.id === id)?.full_name || "This rider";
  const chosen = riders.some((rider) => rider.id === riderId) ? riderId : riders[0]?.id || "";

  // Reads the rider's list. ``settle`` decides what the form shows from the server's row; by default, the row itself.
  const load = useCallback(async (id, settle = (row) => { setForm(formOf(row)); }, unread = null) => {
    if (!id) return;
    const current = capture();
    const turn = ++loads.current; // only the newest load may fill the form
    const latest = () => current() && turn === loads.current;
    setFailed(false); setGone(false);
    try {
      const reply = await api.get(`/lesson-horse-choices/${encodeURIComponent(id)}`, requestConfig);
      if (!latest()) return;
      if (typeof reply.data?.enabled !== "boolean" || !Array.isArray(reply.data?.horse_ids)) throw new Error("Unavailable");
      setView(reply.data);
      settle(reply.data);
    } catch (error) {
      if (!latest()) return;
      const status = error?.response?.status;
      if (status === 404 && error.response.data?.detail === "Rider not found") { setView(null); setForm(null); setGone(true); }
      else if (status === 403 || status === 404) setHidden(true); // not a trainer, or lessons or the option are off here
      else if (unread) unread(); // the caller keeps what is on screen
      else { setView(null); setForm(null); setFailed(true); }
    }
  }, [capture, requestConfig]);

  useEffect(() => { if (!locked && chosen) load(chosen); }, [load, locked, chosen]);

  const choose = (id) => { setRiderId(id); setView(null); setForm(null); setNotice(null); };
  const toggleHorse = (id) => setForm((now) => ({ ...now, horse_ids: now.horse_ids.includes(id)
    ? now.horse_ids.filter((horseId) => horseId !== id) : [...now.horse_ids, id] }));

  const saved = (row) => ({ ok: true, text: row.enabled
    ? `Saved. ${riderName(row.rider_id)}'s family can select from ${plural(row.horse_ids.length, "horse")}.`
    : `Saved. ${riderName(row.rider_id)}'s family can't select a horse, so you assign one.` });

  const save = async () => {
    if (busy || !view || !form) return;
    const current = capture();
    const sent = { enabled: form.enabled, horse_ids: form.horse_ids, version: view.version };
    const id = view.rider_id;
    setBusy(true); setNotice(null);
    try {
      const reply = await api.put(`/lesson-horse-choices/${encodeURIComponent(id)}`, sent, requestConfig);
      if (!current()) return;
      setView(reply.data); setForm(formOf(reply.data));
      setNotice(saved(reply.data));
    } catch (error) {
      if (!current()) return;
      if (error?.response && error.response.status < 500) { // refused: show the server's words, and the list as it is now
        setNotice({ ok: false, text: refusal(error, "That could not be saved. Review the list and try again.") });
        await load(id);
      } else {
        // No clear answer. This save has no request id, so read the list to learn what happened.
        await load(id, (row) => {
          if (row.version === sent.version) { // it didn't land: the edits stay, to save again
            setNotice({ ok: false, text: "We could not confirm that. Your changes are still here; save again." });
          } else if (row.enabled === sent.enabled && sameSet(row.horse_ids, sent.horse_ids)) {
            setForm(formOf(row)); setNotice(saved(row));
          } else { // changed since, and not to what was sent: never save over a list nobody here has seen
            setForm(formOf(row));
            setNotice({ ok: false, text: "This rider's lesson horses changed. Review them again." });
          }
        }, () => setNotice({ ok: false, text: "We could not confirm that, or read the list back. Your changes are still here; save again." }));
      }
    } finally {
      if (current()) setBusy(false);
    }
  };

  if (locked || hidden || riders.length === 0) return null;
  const listed = [...horses, ...(view?.horses || []).filter((horse) => !horses.some((own) => own.id === horse.id))];
  const changed = Boolean(view && form) && (form.enabled !== view.enabled || !sameSet(form.horse_ids, view.horse_ids));
  const empty = Boolean(form?.enabled) && form.horse_ids.length === 0;
  return <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6 mb-6" aria-label="Lesson Horse Choices" data-testid="lesson-horse-choices">
    <h2 className="font-semibold text-lg text-equine-ink">Lesson Horse Choices</h2>
    <p className="text-sm text-equine-inkMuted mt-1">
      Let a rider's family pick a lesson horse from the horses you approve for that rider. The list is yours: it doesn't change what
      another trainer offers. A horse you approve still goes through every booking check when you confirm the lesson, and you can assign another.
    </p>
    <label className="block mt-4">
      <span className="text-sm text-equine-inkMuted">Rider</span>
      <select className="block mt-1" value={chosen} disabled={busy} onChange={(event) => choose(event.target.value)}>
        {riders.map((rider) => <option key={rider.id} value={rider.id}>{rider.full_name}</option>)}
      </select>
    </label>
    {notice && <p role={notice.ok ? "status" : "alert"} className={notice.ok ? "mt-3 text-equine-ink" : "mt-3 text-equine-clay"}>{notice.text}</p>}
    {gone ? <p role="status" className="mt-3 text-equine-inkMuted">This rider is no longer current, so they have no lesson horses.</p>
      : failed ? <div role="alert" className="mt-3">This rider's lesson horses could not be loaded. <button className="underline" type="button" onClick={() => load(chosen)}>Try Again</button></div>
        : !view || !form ? <p role="status" className="mt-3">Loading lesson horses…</p>
          : <form className="mt-4" aria-label={`Lesson horses for ${riderName(view.rider_id)}`} onSubmit={(event) => { event.preventDefault(); save(); }}>
            <fieldset disabled={busy}>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={form.enabled} onChange={(event) => { const enabled = event.target.checked; setForm((now) => ({ ...now, enabled })); }} />
                <span>Let {riderName(view.rider_id)}'s family select a lesson horse</span>
              </label>
              <fieldset className="mt-3">
                <legend className="text-sm text-equine-inkMuted">Approved horses</legend>
                {listed.length === 0 ? <p className="text-sm text-equine-inkMuted mt-1">No horses in this barn yet.</p>
                  : <ul className="mt-1 space-y-1">
                    {listed.map((horse) => <li key={horse.id}>
                      <label className="flex items-center gap-2">
                        <input type="checkbox" checked={form.horse_ids.includes(horse.id)} onChange={() => toggleHorse(horse.id)} />
                        <span>{horse.name}</span>
                      </label>
                    </li>)}
                  </ul>}
              </fieldset>
              {!form.enabled && form.horse_ids.length > 0 && <p className="text-sm text-equine-inkMuted mt-2">While this is off the list is kept, and the family doesn't see it.</p>}
              {empty && <p className="text-sm text-equine-clay mt-2">Choose at least one horse, or turn this off.</p>}
              <button className="btn-primary mt-4" type="submit" disabled={!changed || empty}>Save Lesson Horses</button>
            </fieldset>
          </form>}
  </section>;
}
