// FF-10-R007 slice 3 (CARE_DOCUMENT_REVIEW_ENABLED): the barn's horse documents waiting for review, oldest first. Who
// may read it is the server's rule; where the read is refused or the lane is off this shows nothing. A document is
// opened and accepted on its horse's page. Accepting means it was received and its dates recorded, nothing clinical.
// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a 5xx says "could not be loaded" with Try again, never "nothing to
// review"; a 403 or 404 still shows nothing; each read says when it was made, on the barn's clock (`timezone`).
import React from "react";
import { Link } from "react-router-dom";
import { FileCheck2 } from "lucide-react";
import { fmtDate } from "../lib/api";
import useWidgetRead, { isRow, isText } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";
import WidgetReadNote from "./WidgetReadNote";
import { Card } from "./Primitives";

// The queue, only when it answered in its own shape: its items (each a record with its own id) and its full count.
const SHOWN = ["title", "kind_label", "horse_name", "horse_id", "issued_at", "expires_at", "expiry", "uploaded_by_name", "uploaded_at"];
const shownDocument = (d) => isRow(d) && SHOWN.every((field) => isText(d[field]));
const pick = (data) => (data && typeof data === "object" && !Array.isArray(data) && Array.isArray(data.items) && data.items.every(shownDocument)
  && Number.isInteger(data.count) ? data : null);

export default function DocumentReviewQueue({ className = "", timezone }) {
  const [read, reload] = useWidgetRead("/documents/review-queue", pick);
  const queue = read.rows;
  if (read.status === "loading" || read.status === "refused" || (read.status === "answered" && !queue.items.length)) return null;
  return (
    <Card hover={false} className={className} data-testid="document-review-queue">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><FileCheck2 aria-hidden="true" className="w-3.5 h-3.5 text-equine-inkMuted" /> Documents to review{queue ? ` (${queue.count})` : ""}</div>
      {read.status === "failed" && !queue && (
        <ReadProblem kind="failed" what="Documents to review" testid="document-review-queue" onRetry={reload} retrying={read.retrying} />
      )}
      {read.status === "signedOut" && <SignInAgain testid="document-review-queue" />}
      {(queue?.items || []).map((d) => (
        <div key={d.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`document-review-${d.id}`}>
          <div className="min-w-0">
            <div className="text-equine-ivory text-[13.5px] truncate">{d.title || d.kind_label}{d.horse_name ? ` · ${d.horse_name}` : ""}</div>
            <div className="text-[12px] text-equine-inkMuted">
              {d.issued_at ? `Issued ${fmtDate(d.issued_at)}` : "Issue date not given"} · {d.expires_at ? `expires ${fmtDate(d.expires_at)}` : d.expiry === "unknown" ? "expiry unknown" : "expiry not given"}
            </div>
            <div className="text-[12px] text-equine-inkMuted">Added by {d.uploaded_by_name || "the owner"}{d.uploaded_at ? ` on ${fmtDate(d.uploaded_at)}` : ""}</div>
          </div>
          <Link to={`/horses/${encodeURIComponent(d.horse_id)}?tab=care#staff-horse-documents`} aria-label={`Review ${d.title || d.kind_label}${d.horse_name ? ` for ${d.horse_name}` : ""}`}
            className="min-h-[44px] inline-flex items-center text-[12.5px] underline shrink-0" data-testid={`document-review-open-${d.id}`}>Review</Link>
        </div>
      ))}
      {queue?.truncated && <div className="text-[12px] text-equine-inkMuted pt-2" data-testid="document-review-more">The oldest {queue.items.length} are shown.</div>}
      <WidgetReadNote read={read} timezone={timezone} testid="document-review-queue" onRetry={reload} />
    </Card>
  );
}
