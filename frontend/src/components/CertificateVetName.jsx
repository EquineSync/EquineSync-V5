// The founder's question (6 Nov): AI reads vet names poorly on Coggins and health certificates, so it asks. The answer is
// the user's own entry. It is saved beside the draft, never sent to the model, and carried to the horse's documents.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

export const CERTIFICATE_DOCUMENT_KIND = { coggins: "coggins_eia", health_certificate: "cvi" };

export default function CertificateVetName({ job }) {
  const role = useAuth()?.user?.role;
  const asked = job?.draft_result?.care_evidence?.certificate?.veterinarian_name_clear === false;
  const [saved, setSaved] = useState(job?.certificate_answer?.veterinarian_name || "");
  const [name, setName] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [horses, setHorses] = useState([]);
  const [horseId, setHorseId] = useState("");
  const owner = role === "horse_owner";

  useEffect(() => {
    if (!asked || !saved || !owner) return undefined;
    let live = true;
    api.get("/horses").then(({ data }) => { if (live) setHorses(Array.isArray(data) ? data : []); })
      .catch(() => { if (live) setError("Your horses could not be loaded. The name is saved on this draft."); });
    return () => { live = false; };
  }, [asked, saved, owner]);

  if (!asked) return null;
  const save = async () => {
    setBusy(true); setError("");
    try {
      const { data } = await api.post(`/ai/draft-jobs/${encodeURIComponent(job.id)}/certificate-vet-name`,
        { expected_output_version: job.output_version, veterinarian_name: name });
      setSaved(data.job.certificate_answer.veterinarian_name);
      setName(data.job.certificate_answer.veterinarian_name);
    } catch (err) {
      setError(err?.response?.status === 409 ? "This draft changed. Reload it and try again." : "The name was not saved. Try again.");
    } finally { setBusy(false); }
  };

  return <div className="mb-4 rounded-lg border border-equine-icy/25 bg-equine-icy/5 p-3 space-y-2" data-testid={`certificate-vet-name-${job.id}`}>
    <label className="block text-[13px]">Veterinarian's name, as written on the certificate
      <input className="input-luxe mt-1 w-full" maxLength={160} value={name} onChange={(event) => setName(event.target.value)} data-testid={`certificate-vet-name-input-${job.id}`} />
    </label>
    <button type="button" className="btn-primary text-[12px] min-h-11 disabled:opacity-50" disabled={busy || !name.trim() || name.trim() === saved} onClick={save} data-testid={`certificate-vet-name-save-${job.id}`}>Save name</button>
    {error && <p role="alert" className="text-[12.5px] text-equine-clay">{error}</p>}
    {saved && <p role="status" className="text-[12.5px]">Saved as you typed it. It is not sent to AI.</p>}
    {saved && !owner && <p className="text-[12.5px]">A horse's owner, or a provider for them, adds a certificate to the horse's documents. This name stays on this draft.</p>}
    {saved && owner && horses.length > 0 && <div className="space-y-1">
      <label className="block text-[13px]">Add this certificate to a horse's documents
        <select className="input-luxe mt-1 w-full" value={horseId} onChange={(event) => setHorseId(event.target.value)} data-testid={`certificate-vet-name-horse-${job.id}`}>
          <option value="">Choose a horse</option>
          {horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
        </select>
      </label>
      {horseId && <Link className="underline" to={`/owner/horses/${encodeURIComponent(horseId)}?certificate_job=${encodeURIComponent(job.id)}`} data-testid={`certificate-vet-name-link-${job.id}`}>Open the horse's documents</Link>}
      <p className="text-[12.5px]">You'll choose the file again there. The name is filled in for you.</p>
    </div>}
  </div>;
}
