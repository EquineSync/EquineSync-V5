// The founder's question (6 Nov): AI reads vet names poorly on Coggins and health certificates, so it asks. The answer is
// the user's own entry. It is saved beside the draft, never sent to the model, and carried to the horse's documents.
// Only a horse's owner, or a provider for them, adds a document (D-V11), so the choice offers only horses the person owns.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

export const CERTIFICATE_DOCUMENT_KIND = { coggins: "coggins_eia", health_certificate: "cvi" };
export const isVetNameQuestion = (text) => typeof text === "string" && text.startsWith("AI has trouble reading vet names");
export const asksVetName = (job) => job?.draft_result?.care_evidence?.certificate?.veterinarian_name_clear === false && job?.review_status !== "rejected";

const holdsOwnerIds = (horse) => [horse.owner_id, horse.primary_owner_id, horse.owner_user_id, ...(horse.secondary_owner_ids || []), ...(horse.owner_user_ids || [])];
// A horse owner reads their own list; staff who keep a horse here read the barn's and pick theirs out, on the page they can open.
const readOwnHorses = async (user) => {
  if (user.role === "horse_owner") return ((await api.get("/owner/horses")).data?.items || []).filter((horse) => horse.owned || horse.guarded);
  const { data } = await api.get("/horses");
  return (Array.isArray(data) ? data : data?.items || []).filter((horse) => holdsOwnerIds(horse).includes(user.id));
};
const documentsLink = (role, horseId, jobId) => {
  const horse = encodeURIComponent(horseId), job = encodeURIComponent(jobId);
  return role === "horse_owner" ? `/owner/horses/${horse}?certificate_job=${job}#owner-horse-documents` : `/horses/${horse}?tab=care&certificate_job=${job}#staff-horse-documents`;
};
const saveError = (err) => {
  const detail = err?.response?.data?.detail;
  if (err?.response?.status === 409) return (typeof detail === "string" ? detail : detail?.message) || "This draft changed. Reload it and try again.";
  return err?.response?.status === 422 ? "Check the name and try again." : "The name was not saved. Try again.";
};

// readOnly: an earlier response in a private workflow. Its saved name can still go to the horse, even if the newer draft stops asking.
export default function CertificateVetName({ job, earlierName = "", readOnly = false }) {
  const user = useAuth()?.user;
  const asked = asksVetName(job);
  const [saved, setSaved] = useState(job?.certificate_answer?.veterinarian_name || "");
  const [name, setName] = useState(saved || earlierName);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [horses, setHorses] = useState(null);
  const [horseId, setHorseId] = useState("");
  const userId = user?.id, role = user?.role;

  useEffect(() => {
    if (!asked || !saved || !userId) return undefined;
    let live = true;
    readOwnHorses({ id: userId, role }).then((rows) => { if (live) setHorses(rows); })
      .catch(() => { if (live) setError("Your horses could not be loaded. The name is saved on this draft."); });
    return () => { live = false; };
  }, [asked, saved, userId, role]);

  if (!asked) return null;
  const question = (job.draft_result.review_questions || []).find(isVetNameQuestion) || "What is the veterinarian's name on this certificate?";
  const save = async () => {
    setBusy(true); setError("");
    try {
      const { data } = await api.post(`/ai/draft-jobs/${encodeURIComponent(job.id)}/certificate-vet-name`,
        { expected_output_version: job.output_version, veterinarian_name: name });
      setSaved(data.job.certificate_answer.veterinarian_name);
      setName(data.job.certificate_answer.veterinarian_name);
    } catch (err) { setError(saveError(err)); } finally { setBusy(false); }
  };

  return <div className="mb-4 rounded-lg border border-equine-icy/25 bg-equine-icy/5 p-3 space-y-2" data-testid={`certificate-vet-name-${job.id}`}>
    {readOnly ? <p className="text-[13px]">Vet's name you gave: {saved}</p> : <>
      <label className="block text-[13px]">{question}
        <input className="input-luxe mt-1 w-full" maxLength={160} value={name} onChange={(event) => setName(event.target.value)} data-testid={`certificate-vet-name-input-${job.id}`} />
      </label>
      <button type="button" className="btn-primary text-[12px] min-h-11 disabled:opacity-50" disabled={busy || !name.trim() || name.trim() === saved} onClick={save} data-testid={`certificate-vet-name-save-${job.id}`}>Save name</button>
    </>}
    {error && <p role="alert" className="text-[12.5px] text-equine-clay">{error}</p>}
    {!saved && earlierName && <p className="text-[12.5px]">This is the name you gave before. Save it to keep it with this draft.</p>}
    {saved && <p role="status" className="text-[12.5px]">Saved as you typed it. It is not sent to AI.</p>}
    {saved && horses?.length === 0 && <p className="text-[12.5px]">A horse's owner, or a provider for them, adds a certificate to the horse's documents. This name stays on this draft.</p>}
    {saved && horses?.length > 0 && <div className="space-y-1">
      <label className="block text-[13px]">Add this certificate to one of your horses' documents
        <select className="input-luxe mt-1 w-full" value={horseId} onChange={(event) => setHorseId(event.target.value)} data-testid={`certificate-vet-name-horse-${job.id}`}>
          <option value="">Choose a horse</option>
          {horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
        </select>
      </label>
      {horseId && <Link className="underline" to={documentsLink(role, horseId, job.id)} data-testid={`certificate-vet-name-link-${job.id}`}>Open the horse's documents</Link>}
      <p className="text-[12.5px]">You'll choose the file again there, and can use the name with one tap.</p>
    </div>}
  </div>;
}
