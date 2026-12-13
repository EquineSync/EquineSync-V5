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

// What the notice says about signing the copy sent. It goes by this reader's own copy (copy_status): a guardian's
// copy can be voided or declined while the agreement is completed or still open. "Signed" only once their copy
// completed; nothing once their copy or the agreement is closed, or someone else's copy completed it. Any other
// status (sent, viewed, or one not known here) is open, and an open agreement may already carry this reader's
// signature (an adult signs before the barn countersigns, and no signer's own signature is recorded), so its
// wording holds whether or not they have signed yet.
const SIGNED = "completed", CLOSED = ["voided", "expired", "declined"];

function signingSentence(own, agreement) {
  if (own === SIGNED) return "The copy you were sent is the one you signed. ";
  if ([own, agreement].some(status => status === SIGNED || CLOSED.includes(status))) return "";
  return "Your signature goes on the copy you were sent, not on the current version. ";
}

function versionNotice(copy, status) {
  if (copy.newer_version_since_sent === true) {
    // Only their own copy says whether they signed it: with its status not given, the agreement's is never borrowed.
    const signing = signingSentence(copy.copy_status, status);
    // The lead (#1701 comment 7667143793): said also to a signer whose agreement is completed, whose agreement did not
    // change, so it names a newer version issued, not a change to their agreement.
    return `A newer version of this agreement has been issued since your copy was sent. Your copy is version ${copy.version}; the current version is ${copy.current_version}. `
      + `${signing}Ask the sender if you need the current one.`;
  }
  if (copy.newer_version_since_sent === false) return "This is the current version.";
  return "Whether this is the current version couldn't be checked.";
}

export default function SentAgreementText({ doc }) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [copy, setCopy] = useState(null);
  const [rechecking, setRechecking] = useState(false);
  const heading = useRef(null);
  const checks = useRef(0);
  const justLoaded = useRef(false);
  const isOpen = useRef(false);
  const regionId = `sent-text-${doc.id}`;

  // The toggle stays where it is, so focus never drops while the text loads or after a refusal; once the text first
  // arrives, focus moves to its heading.
  useEffect(() => {
    if (open && copy && justLoaded.current) {
      justLoaded.current = false;
      heading.current?.focus();
    }
  }, [open, copy]);

  const read = () => {
    const url = `/owner-portal/documents/${encodeURIComponent(doc.id)}/sent-text`;
    // FF-30-R004: a card listed from another of this person's barns names it; the server checks the membership.
    return doc.barn_id ? api.get(url, { params: { barn_id: doc.barn_id } }) : api.get(url);
  };

  // FF-30-R013 PR A: the text sent never changes, so it is kept once read, but whether it is current can change, so
  // each reopen asks again. Until the answer comes the notice says it is checking; a failed check says it couldn't be
  // checked, never the earlier answer. Only the latest check counts, and it never moves focus.
  const recheck = async () => {
    const mine = ++checks.current;
    setRechecking(true);
    let fresh = { current_version: null, newer_version_since_sent: null };
    try {
      const { data } = await read();
      if (data?.sha256 === copy.sha256) {
        fresh = { current_version: data.current_version ?? null, newer_version_since_sent: data.newer_version_since_sent ?? null,
          copy_status: data.copy_status };
      }
    } catch {
      // fresh stays unknown
    }
    if (mine !== checks.current) return;
    setCopy(current => ({ ...current, ...fresh }));
    setRechecking(false);
  };

  const toggle = async () => {
    if (open) {
      isOpen.current = false;
      setOpen(false);
      return;
    }
    isOpen.current = true;
    setOpen(true);
    if (loading) return;
    if (copy) {
      if ("newer_version_since_sent" in copy) recheck();
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const { data } = await read();
      // An answer that isn't the copy (a sign-in page, a number, a list) is a failed read, said as one: nothing that
      // isn't an object is kept, so nothing below reads into it (the lead, #1701 comment 7667143793).
      if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("The sent text answered in a shape this pane cannot read");
      // Text that arrives after it was hidden again doesn't take focus on the next open.
      justLoaded.current = isOpen.current;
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
      <button type="button" onClick={toggle} aria-controls={regionId} aria-expanded={open}
        className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
        <FileText className="w-4 h-4" aria-hidden="true" />
        {open ? "Hide the agreement you were sent" : "Read the agreement you were sent"}
      </button>
      <div id={regionId} role="region" hidden={!open}
        aria-label={`The agreement you were sent: ${doc.display_name || "Agreement"}`}
        className="mt-3 rounded-lg border border-equine-hairline bg-white/70 p-3 space-y-3">
        {loading && <div className="text-[13px] text-equine-inkMuted">Loading the agreement…</div>}
        {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
        {copy && (
          <>
            <h3 ref={heading} tabIndex={-1} className="font-medium text-equine-ink text-[14px] focus:outline-none">
              Version {copy.version}, as sent to you{copy.sent_at ? ` on ${fmtDate(copy.sent_at)}` : ""}
            </h3>
            {/* FF-30-R013 PR A (signer_copy_version_notice): in words, whether a newer version has been issued since this copy. */}
            {"newer_version_since_sent" in copy && (
              <p role="status" className="text-[12.5px] text-equine-ink">
                {rechecking ? "Checking whether this is the current version…" : versionNotice(copy, doc.status)}
              </p>
            )}
            {copy.test_mode && (
              <div className="text-[12.5px] text-equine-inkMuted">
                Test mode: this copy's email went to the test inbox, not to you.
              </div>
            )}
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
            <button type="button" onClick={download}
              className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
              <Download className="w-4 h-4" aria-hidden="true" /> Download a copy (.txt)
            </button>
          </>
        )}
      </div>
    </div>
  );
}
