import { useOperationalContext } from "../hooks/useOperationalRecovery";
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
// FD-2026-10-02-43 item 7: a horse's owner decides what fellow barn members
// see beyond the basics (name, breed, colour, photo, stall). Barn staff and the
// horse's own people always see the full record; this card does not change that.
import React, { useCallback, useEffect, useState } from "react";
import { Eye } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { Card } from "./Primitives";

export default function HorseSharingCard({ className = "" }) {
  const [horses, setHorses] = useState([]);
  const { capture, requestConfig } = useOperationalContext(() => setHorses([]));
  const load = useCallback(async () => {
    const current = capture(); if (!current()) return;
    try { const response = await api.get("/horses/member-sharing", requestConfig); if (current()) setHorses(Array.isArray(response.data) ? response.data : []); }
    catch { if (current()) setHorses([]); }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  if (!horses.length) return null;


  return (
    <Card className={className} data-testid="horse-sharing-card">
      <div className="label-eyebrow">Privacy</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><Eye className="w-5 h-5 text-equine-lilac" /> What I share about my horses</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">
        Other members of the barn always see a horse's name, breed, colour, photo and stall. Everything else stays private until you turn it on here. Barn staff see the full record either way, so they can care for the horse.
      </p>
      {horses.map(horse => <HorseSharingEditor key={horse.horse_id} horse={horse} onSaved={load} />)}
    </Card>
  );
}

function HorseSharingEditor({ horse, onSaved }) {
  const [groups, setGroups] = useState(() => Object.fromEntries(horse.groups.map(group => [group.key, !!group.shared])));
  const editor = useCareEditor({ name: "access_sharing", subjectId: horse.horse_id, form: { groups }, setForm: saved => setGroups(saved.groups || {}), label: "Horse member sharing", onSuccess: () => onSaved() });
  const minor = isMinorAccount(useAuth()?.user);   // founder C103: a minor sees what's shared and changes nothing
  const save = async () => { if (editor.disabled || minor) return; if (await editor.execute("save", groups)) toast.success("Sharing choices saved"); };
  return <div className="mt-4 pt-3 hairline" data-testid={`horse-sharing-${horse.horse_id}`}>
    <div className="text-equine-ivory text-[15px] mb-2">{horse.name || "Horse"}</div>
    <CareEditorStatus editor={editor} />
    <div className="space-y-2">{horse.groups.map(group => <label key={group.key} className="flex items-center gap-2.5 min-h-[44px]">
      <input type="checkbox" checked={!!groups[group.key]} disabled={minor || editor.busy || editor.locked || Boolean(editor.pending)} onChange={e => setGroups({ ...groups, [group.key]: e.target.checked })} data-testid={`horse-sharing-${horse.horse_id}-${group.key}`} />{group.label}
    </label>)}</div>
    {minor ? <p className="text-[13px] text-equine-platinum/70 mt-3" data-testid="horse-sharing-minor">Ask your guardian or the barn to change these.</p>
      : <button type="button" className="btn-secondary mt-3" disabled={editor.disabled} onClick={save}>Save sharing choices</button>}
  </div>;
}
