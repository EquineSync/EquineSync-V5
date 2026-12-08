import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Copy, Map as MapIcon, RefreshCw, Share2, Trees } from "lucide-react";
import { toast } from "sonner";
import useOperationalRecovery from "../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "../components/onboarding/OperationalRecoveryStatus";
import { api } from "../lib/api";
import FacilityPlacements from "../components/FacilityPlacements";
import { useAuth } from "../context/AuthContext";
import { ADMIN_ROLES } from "../lib/permissions";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";

// routes/backlog.py refuses an owner or guardian with this until the barn publishes: not a fault, so no error card.
const NOT_SHARED = "Barn location sharing is not enabled";

const toneFor = {
  occupied: "success",
  open: "info",
  hold: "warning",
  maintenance: "critical",
  planned: "info",
  active: "success",
  weather_hold: "warning",
  complete: "neutral",
};

const labelFor = (value) => String(value || "").replace(/_/g, " ");

export default function BarnLocations() {
  const { user } = useAuth();
  const canPublish = ADMIN_ROLES.includes(user?.role);
  const [board, setBoard] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [notShared, setNotShared] = useState(false);

  const [note, setNote] = useState("");
  const [baseVersion, setBaseVersion] = useState("");
  const editor = useOperationalRecovery({adapter:"onboarding_operations",subjectId:"location-share",action:"location-share",form:{note,title:board?.share?.title || "Barn Location Board"},setForm:value=>setNote(value.note || ""),emptyForm:{note:"",title:"Barn Location Board"},baseVersion,setBaseVersion,enabled:canPublish && Boolean(baseVersion) && Boolean(board),label:"Barn Location Board sharing note",
    onLock:()=>{setBoard(null);setNote("");},onSuccess:async result=>{setBaseVersion(result.source_version || "");toast.success("Sharing settings saved");await load();} });
  const saving = editor.busy;
  const editorRef=useRef(editor);editorRef.current=editor;
  const {capture,requestConfig}=editor;
  const latestRead = useRef(0);


  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    const sameContext = capture();
    const sequence = ++latestRead.current;
    const current = () => sameContext() && latestRead.current === sequence;
    try {
      const r = await api.get("/barn-location-share", requestConfig);
      if (!current()) return;
      setNotShared(false);
      setBoard(r.data);
    } catch (err) {
      if (!current()) return;
      if ([401, 403, 404].includes(err?.response?.status)) setBoard(null);
      setNotShared(err?.response?.status === 403 && err?.response?.data?.detail === NOT_SHARED);
      const detail = err?.response?.data?.detail;
      setError((typeof detail === "string" ? detail : detail?.message) || "Barn locations are not available.");
    } finally {
      if (current()) setLoading(false);
    }
  }, [capture, requestConfig]);

  useEffect(() => { load(); }, [load]);
  // Load the current source before recovery starts (it is enabled only once baseVersion and the board are
  // here), so the loaded note and title are its baseline, not an unsaved edit. A retained draft is restored
  // over them when recovery starts.
  useEffect(() => {
    if (!canPublish || baseVersion) return;
    const active=editorRef.current,current=active.capture();
    api.get("/onboarding/sources/location-share",active.requestConfig).then(r=>{if(current()){setNote(r.data.data?.note || "");setBaseVersion(r.data.source_version);}}).catch(()=>{if(current())active.setError("The current sharing source is unavailable. Refresh the page to load it before editing or publishing.");});
  },[canPublish,baseVersion]);


  const pastureByName = useMemo(() => {
    const map = new Map();
    (board?.pastures || []).forEach((row) => {
      const key = row.pasture || "Pasture TBD";
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(row);
    });
    return Array.from(map.entries());
  }, [board]);

  // Read after the await, so a second response cannot overwrite a note typed since; one review at a time.
  const baseVersionRef=useRef(baseVersion);baseVersionRef.current=baseVersion;
  const reviewing=useRef(false);
  const reviewSource = async () => {
    if(reviewing.current)return;
    reviewing.current=true;
    const current=editor.capture();
    try {
      const r=await api.get("/onboarding/sources/location-share",editor.requestConfig);
      // With no source loaded yet there is no note to keep: load it with its version, never publish over it blank.
      if(current()){if(!baseVersionRef.current)setNote(r.data.data?.note || "");setBaseVersion(r.data.source_version);editor.setError("");await load();}
    } catch {if(current())editor.setError("The current source is unavailable. Your note is retained.");}
    finally {reviewing.current=false;}
  };

  const publish = async enabled => {
    if (!baseVersion || editor.disabled) return;
    await editor.submit({enabled,title:board?.share?.title || "Barn Location Board",note},baseVersion);
  };

  const copyLink = async () => {
    const path = board?.share?.share_path || "/barn-locations";
    const url = `${window.location.origin}${path}`;
    try {
      await navigator.clipboard.writeText(url);
      toast.success("Share link copied");
    } catch {
      toast.error("Could not copy link");
    }
  };

  return (
    <div data-testid="barn-locations-page">
      <PageHeader
        eyebrow="Operations"
        title={board?.share?.title || "Barn Location Board"}
        subtitle="Stall assignments, pasture schedules, and recorded locations for horses you can view."
        action={
          <div className="flex items-center gap-3">
            {!notShared && <button onClick={copyLink} className="btn-secondary inline-flex items-center gap-2" data-testid="barn-locations-copy">
              <Copy className="w-4 h-4" /> Copy link
            </button>}
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="barn-locations-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
          </div>
        }
      />

      {canPublish && <><OperationalRecoveryStatus editor={editor} />{editor.error && !editor.pending && <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={reviewSource}>I reviewed the board; check current sharing settings</button>}</>}
      {canPublish && (
        <Card hover={false} className="mb-6 border-equine-lilac/30 bg-equine-lilac/5" data-testid="barn-locations-share-controls">
          <div className="flex flex-col xl:flex-row xl:items-end gap-4">
            <div className="flex-1">
              <div className="label-eyebrow-muted mb-1.5">Owner note</div>
              <textarea
                disabled={editor.disabled || !baseVersion || !board}
                value={note}
                onChange={(event) => setNote(event.target.value)}
                rows={2}
                placeholder="Note: Please check this board before turning horses out."
                className="w-full bg-white border border-equine-hairline rounded-lg px-3 py-2.5 text-[13px] text-equine-ink placeholder:text-equine-inkMuted outline-none focus:border-equine-lilac"
                data-testid="barn-locations-note"
              />
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => publish(true)}
                disabled={saving || editor.disabled || !baseVersion || !board}
                className="btn-primary inline-flex items-center gap-2 disabled:opacity-60"
                data-testid="barn-locations-publish"
              >
                <Share2 className="w-4 h-4" /> Publish
              </button>
              <button
                type="button"
                onClick={() => publish(false)}
                disabled={saving || editor.disabled || !baseVersion || !board}
                className="btn-secondary disabled:opacity-60"
                data-testid="barn-locations-pause"
              >
                Pause sharing
              </button>
            </div>
          </div>
        </Card>
      )}

      {loading && !board ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading barn locations...</div></Card>
      ) : notShared ? (
        <Empty>
          <MapIcon strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1" data-testid="barn-locations-not-shared">Your barn hasn't shared this yet</div>
          <div className="text-[13px] text-equine-inkMuted">The location board shows here once your barn publishes it.</div>
        </Empty>
      ) : error && !board ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Location board unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : !board ? (
        <Empty>
          <MapIcon strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No location board yet</div>
          <div className="text-[13px] text-equine-inkMuted">A barn owner can publish the shared location board here.</div>
        </Empty>
      ) : (
        <>
          {error && <p role="alert">Refresh failed. Showing the last loaded board.</p>}
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
            <Metric label="Sharing" value={board.share?.enabled ? "Live" : board.share?.updated_at ? "Paused" : "Not published"} tone={board.share?.enabled ? "success" : "warning"} />
            <Metric label="Horses on board" value={board.stats?.horses_located || 0} />
            <Metric label="Stalls" value={board.stats?.stalls || 0} />
            <Metric label="Pasture blocks" value={board.stats?.pasture_blocks || 0} />
          </div>

          {!editor.locked && board.planned_occupancy && <FacilityPlacements key={JSON.stringify([user?.id, user?.role, requestConfig?._expectedBarn, Boolean(board.planned_occupancy.placements)])} board={board.planned_occupancy} reload={load} />}

          {board.share?.note && (
            <Card hover={false} className="mb-6">
              <div className="label-eyebrow-muted mb-2">Barn note</div>
              <div className="text-[14px] text-equine-inkMuted leading-relaxed">{board.share.note}</div>
            </Card>
          )}

          <div className="grid grid-cols-1 xl:grid-cols-5 gap-6">
            <Card hover={false} className="xl:col-span-2" data-testid="barn-location-horse-list">
              <div className="label-eyebrow mb-2">Horse locations</div>
              <h2 className="font-display text-3xl text-equine-ink mb-1">Assigned and planned</h2>
              <p className="text-[12.5px] text-equine-inkMuted mb-5">Stall assignments and turnout plans as recorded. A planned turnout is a plan, not where the horse is now.</p>
              <div className="space-y-3">
                {(board.horse_locations || []).map((row) => (
                  <div key={`${row.horse_id || row.horse_name}-${row.location_type}`} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4">
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <div className="font-display text-2xl text-equine-ink">{row.horse_name}</div>
                        <div className="text-[12.5px] text-equine-inkMuted">
                          {row.location_type === "pasture"
                            ? `${row.pasture || "Pasture"} · ${row.group_name || "Group TBD"}`
                            : `${row.stall_id || "Stall TBD"} · ${row.barn_area || "Barn area TBD"}`}
                        </div>
                      </div>
                      <StatusPill tone={toneFor[row.status] || "info"}>{labelFor(row.status)}</StatusPill>
                    </div>
                    {row.location_type === "pasture" && (
                      <div className="text-[12px] text-equine-inkMuted mt-2">
                        {row.planned ? "Planned: " : ""}{row.start_time || "—"} to {row.end_time || "—"}
                      </div>
                    )}
                    {row.name_shared && <NameShared name={row.horse_name} testId="barn-location-name-shared" entry />}
                    {row.planned_turnout && (
                      <div className="text-[12px] text-equine-inkMuted mt-2" data-testid={`barn-location-planned-${row.horse_name}`}>
                        Planned turnout: {row.planned_turnout.pasture || "Pasture"} · {row.planned_turnout.start_time || "—"} to {row.planned_turnout.end_time || "—"} ({labelFor(row.planned_turnout.status)})
                      </div>
                    )}
                  </div>
                ))}
                {(board.horse_locations || []).length === 0 && <SoftEmpty text="No horse locations shared yet." />}
              </div>
            </Card>

            <Card hover={false} className="xl:col-span-3" data-testid="barn-location-stall-list">
              <div className="label-eyebrow mb-2">Stall list</div>
              <h2 className="font-display text-3xl text-equine-ink mb-5">Barn layout</h2>
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                {(board.stalls || []).map((row) => (
                  <div key={row.id} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4">
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <div className="font-display text-2xl text-equine-ink">{row.stall_id || "Stall TBD"}</div>
                        <div className="text-[12.5px] text-equine-inkMuted">{row.horse_name || "Open"} · {row.barn_area || "Barn area TBD"}</div>
                      </div>
                      <StatusPill tone={toneFor[row.status] || "neutral"}>{labelFor(row.status)}</StatusPill>
                    </div>
                    <div className="text-[12px] text-equine-inkMuted mt-2">Grid R{row.row || "—"} C{row.column || "—"}</div>
                    {row.name_shared && <NameShared name={row.horse_name} testId="barn-location-stall-name-shared" />}
                  </div>
                ))}
                {(board.stalls || []).length === 0 && <SoftEmpty text="No stalls shared yet." />}
              </div>
            </Card>
          </div>

          <Card hover={false} className="mt-6" data-testid="barn-location-pasture-map">
            <div className="flex items-center justify-between gap-4 mb-5">
              <div>
                <div className="label-eyebrow mb-2">Pasture map</div>
                <h2 className="font-display text-3xl text-equine-ink">Turnout by pasture</h2>
              </div>
              <Trees className="w-5 h-5 text-equine-lilac" />
            </div>
            <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-4">
              {pastureByName.map(([pasture, rows]) => (
                <div key={pasture} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4">
                  <div className="font-display text-2xl text-equine-ink mb-3">{pasture}</div>
                  <div className="space-y-3">
                    {rows.map((row) => (
                      <div key={row.id} className="rounded-lg border border-equine-hairline bg-white/55 p-3">
                        <div className="flex items-start justify-between gap-3 mb-1">
                          <div className="text-[13px] text-equine-ink">{row.group_name || "Group TBD"}</div>
                          <StatusPill tone={toneFor[row.status] || "info"}>{labelFor(row.status)}</StatusPill>
                        </div>
                        <div className="text-[12px] text-equine-inkMuted">{row.start_time || "—"} to {row.end_time || "—"}</div>
                        <div className="text-[12.5px] text-equine-ink mt-2">{row.horse_names?.join(", ") || "No horses listed"}</div>
                        {row.weather_rule && <div className="text-[11.5px] text-equine-inkMuted mt-2">{row.weather_rule}</div>}
                      </div>
                    ))}
                  </div>
                </div>
              ))}
              {pastureByName.length === 0 && <SoftEmpty text="No pasture blocks shared yet." />}
            </div>
          </Card>
        </>
      )}
    </div>
  );
}

const Metric = ({ label, value, tone }) => (
  <div className="rounded-lg border border-equine-hairline bg-white/70 p-4">
    <div className="label-eyebrow-muted mb-2">{label}</div>
    <div className="flex items-end justify-between gap-3">
      <div className="font-display text-4xl text-equine-ink leading-none">{value}</div>
      {tone && <StatusPill tone={tone}>{String(value).toLowerCase()}</StatusPill>}
    </div>
  </div>
);

const SoftEmpty = ({ text }) => (
  <div className="rounded-xl border border-dashed border-equine-hairline bg-white/45 py-8 text-center text-[13px] text-equine-inkMuted">
    {text}
  </div>
);

// FF-18-R003: staff only. A row whose name more than one horse goes by is matched to none of them, and no owner sees
// it. A horse-list entry gathers a name's rows (the one it shows may be linked), so it speaks of "a row".
const NameShared = ({ name, testId, entry = false }) => (
  <div className="text-[12px] text-equine-clay mt-2" data-testid={testId}>
    {entry
      ? `More than one horse in this barn is named ${name}, and a row for ${name} isn't linked to any of them, so their owners don't see it.`
      : `More than one horse in this barn is named ${name}, so this row isn't linked to any of them and their owners don't see it.`}
    {" "}Use a barn name only one of them goes by.
  </div>
);
