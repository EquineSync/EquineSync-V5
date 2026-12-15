import React, { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { StatusPill } from "./Primitives";
import SignInAgain from "./SignInAgain";
import { openProtectedFile } from "../lib/openProtectedFile";
import { readFailure } from "../lib/readFailure";

// FF-30-R006 F1c: where an agreement's stored signed copy stands, in words, and the two downloads for a reader the
// server says may open it. The lists carry signed_copy_status only while the signed-copies switch is on, so with
// it off this renders nothing.
export const SIGNED_COPY_LABEL = {
  kept: "Signed copy kept",
  checking: "Checking the signed copy",
  not_checked: "Signed copy could not be checked. Ask EquineSync support.",
};
const TONE = { kept: "success", checking: "warning", not_checked: "critical" };
export const TEST_SIGNATURE = "Test signature (DocuSign sandbox), not a legal signature";
export const CANNOT_OPEN = "This signed copy can't be opened right now. Try again in a moment.";
// The server's one refusal: this person may no longer open it, or it is no longer the kept copy. No reason is named.
export const NOT_AVAILABLE = "This signed copy is no longer available.";
const PARTS = [
  { part: "document", label: "Download the signed agreement (PDF)", stem: "signed-agreement" },
  { part: "certificate", label: "Download the signing certificate (PDF)", stem: "signing-certificate" },
];

export const signedCopyPath = (doc, side) => (side === "staff"
  ? `/document-signatures/requests/${doc.id}/signed-copy`
  : `/owner-portal/documents/${doc.id}/signed-copy`);

export default function SignedCopyStatus({ doc, side = "owner" }) {
  const [busy, setBusy] = useState("");
  // Why the last download didn't answer (lib/readFailure): "signedOut" (401), "refused" (403/404) or "failed".
  const [failure, setFailure] = useState("");
  // What the last download said belongs to the row it was read from: a fresh read of the list decides again.
  useEffect(() => { setFailure(""); }, [doc]);
  const label = SIGNED_COPY_LABEL[doc?.signed_copy_status];
  if (!label) return null;
  // FF-01-R006: a 401 means the sign-in has ended. Clear what was shown and say the one line every screen says.
  if (failure === "signedOut") return <SignInAgain testid={`signed-copy-${doc.id}`} />;

  const open = async ({ part, stem }) => {
    setBusy(part);
    setFailure("");
    try {
      // My Documents names the card's barn, as its other reads do; the staff route reads the signed-in barn.
      const params = side !== "staff" && doc.barn_id ? { part, barn_id: doc.barn_id } : { part };
      await openProtectedFile(signedCopyPath(doc, side), `${stem}-${doc.id}.pdf`, { requestConfig: { params } });
    } catch (error) {
      setFailure(readFailure(error));
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="mt-3 space-y-2" data-testid={`signed-copy-${doc.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <StatusPill tone={TONE[doc.signed_copy_status]}>{label}</StatusPill>
        {doc.signed_copy_test && <StatusPill tone="neutral">{TEST_SIGNATURE}</StatusPill>}
      </div>
      {doc.signed_copy_can_open && failure !== "refused" && (
        <div className="flex flex-wrap gap-2">
          {PARTS.map((item) => (
            <button
              key={item.part}
              type="button"
              disabled={busy !== ""}
              onClick={() => open(item)}
              className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2"
            >
              <Download className="w-4 h-4" aria-hidden="true" />
              {item.label}
            </button>
          ))}
        </div>
      )}
      {failure && (
        <div role="alert" className="text-[12.5px] text-equine-clay">
          {failure === "refused" ? NOT_AVAILABLE : CANNOT_OPEN}
        </div>
      )}
    </div>
  );
}
