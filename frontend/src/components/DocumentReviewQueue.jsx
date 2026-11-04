// FF-10-R007 slice 3 (CARE_DOCUMENT_REVIEW_ENABLED): the barn's horse documents waiting for review, oldest first. Who
// may read it is the server's rule; where the read is refused or the lane is off this shows nothing. A document is
// opened and accepted on its horse's page. Accepting means it was received and its dates recorded, nothing clinical.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { FileCheck2 } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import { Card } from "./Primitives";

export default function DocumentReviewQueue({ className = "" }) {
  const [queue, setQueue] = useState(null);
  useEffect(() => {
    let live = true;
    api.get("/documents/review-queue").then((r) => { if (live) setQueue(r.data); }).catch(() => { if (live) setQueue(null); });
    return () => { live = false; };
  }, []);
  if (!queue || !queue.items?.length) return null;
  return (
    <Card hover={false} className={className} data-testid="document-review-queue">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><FileCheck2 aria-hidden="true" className="w-3.5 h-3.5 text-equine-amber" /> Documents to review ({queue.count})</div>
      {queue.items.map((d) => (
        <div key={d.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`document-review-${d.id}`}>
          <div className="min-w-0">
            <div className="text-equine-ivory text-[13.5px] truncate">{d.title || d.kind_label}{d.horse_name ? ` · ${d.horse_name}` : ""}</div>
            <div className="text-[12px] text-equine-platinum/60">
              {d.issued_at ? `Issued ${fmtDate(d.issued_at)}` : "Issue date not given"} · {d.expires_at ? `expires ${fmtDate(d.expires_at)}` : d.expiry === "unknown" ? "expiry unknown" : "expiry not given"}
            </div>
            <div className="text-[12px] text-equine-platinum/50">Added by {d.uploaded_by_name || "the owner"}{d.uploaded_at ? ` on ${fmtDate(d.uploaded_at)}` : ""}</div>
          </div>
          <Link to={`/horses/${encodeURIComponent(d.horse_id)}?tab=care#staff-horse-documents`} aria-label={`Review ${d.title || d.kind_label}${d.horse_name ? ` for ${d.horse_name}` : ""}`}
            className="min-h-[44px] inline-flex items-center text-[12.5px] underline shrink-0" data-testid={`document-review-open-${d.id}`}>Review</Link>
        </div>
      ))}
      {queue.truncated && <div className="text-[12px] text-equine-platinum/50 pt-2" data-testid="document-review-more">The oldest {queue.items.length} are shown.</div>}
    </Card>
  );
}
