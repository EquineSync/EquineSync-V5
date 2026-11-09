// The founder's question (6 Nov): AI reads vet names poorly on Coggins and health certificates, so it asks. The answer is
// the user's own entry. It is saved beside the draft and never sent to the model. Their horse's documents section offers it
// when a certificate is added (D-V11: only a horse's owner, or a provider for them, adds one).
import React, { useState } from "react";
import { api } from "../lib/api";

export const CERTIFICATE_DOCUMENT_KIND = { coggins: "coggins_eia", health_certificate: "cvi" };
export const isVetNameQuestion = (text) => typeof text === "string" && text.startsWith("AI has trouble reading vet names");
export const asksVetName = (job) => job?.draft_result?.care_evidence?.certificate?.veterinarian_name_clear === false && job?.review_status !== "rejected";

const saveError = (err) => {
  const detail = err?.response?.data?.detail, status = err?.response?.status;
  if (status === 409) return (typeof detail === "string" ? detail : detail?.message) || "This draft changed. Reload it and try again.";
  if (status === 404) return "This draft is no longer available.";
  return status === 422 ? "Check the name and try again." : "The name was not saved. Try again.";
};

export default function CertificateVetName({ job, earlierName = "" }) {
  const [answer, setAnswer] = useState(job?.certificate_answer || null);
  const saved = answer?.veterinarian_name || "";
  const [name, setName] = useState(saved || earlierName);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (!asksVetName(job)) return null;
  const testid = `certificate-vet-name-${job.id}`;
  if (job.certificate_filed) return <p className="mb-4 text-[13px]" data-testid={testid}>This certificate's vet's name, {job.certificate_filed.veterinarian_name}, is on the horse's documents as you typed it. Correct it there.</p>;
  const question = (job.draft_result.review_questions || []).find(isVetNameQuestion) || "What is the veterinarian's name on this certificate?";
  const save = async () => {
    setBusy(true); setError("");
    try {
      const { data } = await api.post(`/ai/draft-jobs/${encodeURIComponent(job.id)}/certificate-vet-name`,
        { expected_output_version: job.output_version, veterinarian_name: name });
      setAnswer(data.job.certificate_answer);
      setName(data.job.certificate_answer.veterinarian_name);
    } catch (err) { setError(saveError(err)); } finally { setBusy(false); }
  };

  return <div className="mb-4 rounded-lg border border-equine-icy/25 bg-equine-icy/5 p-3 space-y-2" data-testid={testid}>
    <label className="block text-[13px]">{question}
      <input className="input-luxe mt-1 w-full" maxLength={160} value={name} onChange={(event) => setName(event.target.value)} data-testid={`${testid}-input`} />
    </label>
    <button type="button" className="btn-primary text-[12px] min-h-11 disabled:opacity-50" disabled={busy || !name.trim() || name.trim() === saved} onClick={save} data-testid={`${testid}-save`}>Save name</button>
    {error && <p role="alert" className="text-[12.5px] text-equine-clay">{error}</p>}
    {!saved && earlierName && name === earlierName && <p className="text-[12.5px]">This is the name you gave before. Save it to keep it with this draft.</p>}
    {saved && <p role="status" className="text-[12.5px]">Saved as you typed it. It is not sent to AI. When you add this certificate to one of your horses' documents, the name is offered there for 30 days. If you can't add it, because a horse's owner or their provider does that, the name stays with this draft.</p>}
  </div>;
}
