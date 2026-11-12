// G1 A15 (V5F-143, AI-012): the records an AI official save wrote (work,
// task and repair tickets; inventory) were written and never read. This lists
// them for the barn with their provenance: source type, draft job, reviewer
// role, source hash. Nothing private: no note text, no filename.
import React, { useEffect, useRef, useState } from "react";
import { ClipboardCheck, PackageCheck } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const LANES = [
  { lane: "work_task_repair", title: "Work, task and repair tickets", icon: ClipboardCheck, empty: "No reviewed tickets saved yet." },
  { lane: "inventory_supply", title: "Inventory and supply records", icon: PackageCheck, empty: "No reviewed inventory saved yet." },
];

const humanize = (value) => String(value || "").replace(/_/g, " ");

export const provenanceText = (p) => [
  p?.source_type ? `from ${humanize(p.source_type)}` : null,
  p?.source_draft_job_id ? `draft ${p.source_draft_job_id}` : null,
  p?.reviewer_role ? `reviewed by ${humanize(p.reviewer_role)}` : null,
  p?.source_hash ? `source ${String(p.source_hash).slice(0, 12)}…` : null,
].filter(Boolean).join(" · ");

export default function OfficialRecordsSection({ refreshKey }) {
  const [byLane, setByLane] = useState({});
  const [fragment, setFragment] = useState(() => window.location.hash);
  const recordNodes = useRef(new Map());
  const scrolledFragment = useRef(null);

  useEffect(() => {
    const changed = () => { scrolledFragment.current = null; setFragment(window.location.hash); };
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);

  useEffect(() => {
    let live = true;
    Promise.all(LANES.map(({ lane }) => api.get(`/ai/draft-jobs/official-records?lane=${lane}`).then((r) => r.data?.records || []).catch(() => [])))
      .then((lists) => { if (live) setByLane(Object.fromEntries(LANES.map((l, i) => [l.lane, lists[i]]))); });
    return () => { live = false; };
  }, [refreshKey]);

  useEffect(() => {
    // Identity/history checks can remount this section before its records load.
    // Resolve only a card returned to this authorized section, once per fragment.
    const prefix = "#ai-official-record-";
    if (!fragment.startsWith(prefix) || scrolledFragment.current === fragment) return;
    const id = fragment.slice(prefix.length);
    const authorized = LANES.some(({ lane }) => (byLane[lane] || []).some((row) => row.id === id));
    const node = authorized && recordNodes.current.get(id);
    if (!node) return;
    node.scrollIntoView({ block: "start", behavior: "auto" });
    scrolledFragment.current = fragment;
  }, [byLane, fragment]);

  return (
    <div className="mt-10" data-testid="ai-official-records">
      <div className="label-eyebrow mb-3">Official records · saved after human review</div>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        {LANES.map(({ lane, title, icon: Icon, empty }) => {
          const rows = byLane[lane] || [];
          return (
            <Card key={lane} hover={false} data-testid={`ai-official-records-${lane}`}>
              <h3 className="font-display text-2xl text-equine-ink mb-3 flex items-center gap-2"><Icon className="w-5 h-5 text-equine-lavenderDeep" /> {title}</h3>
              {rows.length === 0 ? (
                <div className="text-[13px] text-equine-inkMuted py-4" data-testid={`ai-official-records-empty-${lane}`}>{empty}</div>
              ) : rows.map((r) => (
                <div key={r.id} id={`ai-official-record-${r.id}`} ref={(node) => { if (node) recordNodes.current.set(r.id, node); else recordNodes.current.delete(r.id); }} className="py-3 hairline" data-testid={`ai-official-record-${r.id}`}>
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-equine-ink truncate">{r.name}</div>
                      <div className="text-[12.5px] text-equine-inkMuted">
                        {lane === "inventory_supply"
                          ? [r.category ? humanize(r.category) : null, r.quantity != null ? `${r.quantity} ${r.unit || ""}`.trim() : "Current quantity unknown", r.storage_location].filter(Boolean).join(" · ")
                          : [r.type ? humanize(r.type) : null, r.priority ? `${humanize(r.priority)} priority` : null, r.due_date ? `due ${fmtDate(r.due_date)}` : null, r.assigned_role ? humanize(r.assigned_role) : null].filter(Boolean).join(" · ")}
                      </div>
                      <div className="text-[12px] text-equine-inkMuted mt-0.5" data-testid={`ai-official-record-provenance-${r.id}`}>{provenanceText(r.provenance)}</div>
                    </div>
                    <StatusPill tone={r.status === "open" || r.review_status === "official_saved" ? "success" : "neutral"}>{humanize(r.status || r.review_status)}</StatusPill>
                  </div>
                </div>
              ))}
            </Card>
          );
        })}
      </div>
    </div>
  );
}
