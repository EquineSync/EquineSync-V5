import React, { useEffect, useRef, useState } from "react";
import { Download, FileText } from "lucide-react";
import { api, fmtDate } from "../lib/api";

// FF-30-R013 / R002: the exact agreement text this person's copy was made from (core/signer_copies.py, behind
// COMMS_FEATURES=signer_document_copies). The server checks the stored text against its hash and against the hash the
// copy recorded when it was sent; the download is that text byte for byte, so its SHA-256 is the fingerprint shown.
function refusalText(err) {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return "Couldn't load the agreement text. Try again.";
}

function fileName(title, version) {
  const base = String(title || "Agreement").replace(/[\\/:*?"<>|]+/g, " ").replace(/\s+/g, " ").trim() || "Agreement";
  return `${base} (version ${version}).txt`;
}

export default function SentAgreementText({ doc }) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [copy, setCopy] = useState(null);
  const heading = useRef(null);
  const openButton = useRef(null);
  const hidden = useRef(false);
  const regionId = `sent-text-${doc.id}`;

  useEffect(() => {
    if (open && copy) heading.current?.focus();
    else if (!open && hidden.current) openButton.current?.focus();
  }, [open, copy]);

  const show = async () => {
    hidden.current = false;
    setOpen(true);
    if (copy || loading) return;
    setLoading(true);
    setError(null);
    try {
      const { data } = await api.get(`/owner-portal/documents/${encodeURIComponent(doc.id)}/sent-text`);
      setCopy(data);
    } catch (err) {
      setError(refusalText(err));
    } finally {
      setLoading(false);
    }
  };

  const download = () => {
    const url = URL.createObjectURL(new Blob([copy.text], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName(copy.title, copy.version);
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="mt-4" data-testid={`sent-text-${doc.id}`}>
      {!open ? (
        <button type="button" ref={openButton} onClick={show} aria-controls={regionId} aria-expanded="false"
          className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
          <FileText className="w-4 h-4" aria-hidden="true" /> Read the agreement you were sent
        </button>
      ) : (
        <div id={regionId} role="region" aria-label={`The agreement you were sent: ${doc.display_name || "Agreement"}`}
          className="rounded-lg border border-equine-hairline bg-white/70 p-3 space-y-3">
          {loading && <div className="text-[13px] text-equine-inkMuted">Loading the agreement…</div>}
          {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
          {copy && (
            <>
              <h3 ref={heading} tabIndex={-1} className="font-medium text-equine-ink text-[14px] focus:outline-none">
                Version {copy.version}, as sent to you{copy.sent_at ? ` on ${fmtDate(copy.sent_at)}` : ""}
              </h3>
              <div tabIndex={0} aria-label="Agreement text"
                className="whitespace-pre-wrap break-words max-h-96 overflow-y-auto rounded-md border border-equine-hairline bg-white p-3 text-[13.5px] leading-relaxed text-equine-ink focus:outline-none focus-visible:ring-2 focus-visible:ring-equine-ink">
                {copy.text}
              </div>
              <div className="text-[12px] text-equine-inkMuted">
                This is the text your copy was made from, checked against the fingerprint it was sent with. A
                downloaded copy has the same fingerprint.
              </div>
              <div className="text-[12px] text-equine-inkMuted break-all">
                Fingerprint (SHA-256): <span className="font-mono">{copy.sha256}</span>
              </div>
            </>
          )}
          <div className="flex flex-wrap gap-2">
            {copy && (
              <button type="button" onClick={download}
                className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
                <Download className="w-4 h-4" aria-hidden="true" /> Download a copy (.txt)
              </button>
            )}
            <button type="button" onClick={() => { hidden.current = true; setOpen(false); }} aria-controls={regionId} aria-expanded="true"
              className="btn-secondary text-[12px] py-2 px-4 min-h-11">
              Hide
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
