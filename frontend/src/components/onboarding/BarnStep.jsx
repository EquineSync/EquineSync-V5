import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { toast } from "sonner";
import { Field, Select } from "./FormPrimitives";
import useOperationalRecovery from "../../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./OperationalRecoveryStatus";
import { browserZone, zoneOptions } from "../../lib/barnZones";

const FACILITY_TYPES = [
  { v: "private",  l: "Private" },
  { v: "boarding", l: "Boarding" },
  { v: "lesson",   l: "Lesson Program" },
  { v: "training", l: "Training" },
  { v: "show",     l: "Show Barn" },
  { v: "rehab",    l: "Rehab Facility" },
  { v: "rescue",   l: "Rescue" },
];

const BarnStep = ({ onAnyChange }) => {
  const [barn, setBarn] = useState({});
  const [suggestedZone, setSuggestedZone] = useState(null);
  const [baseVersion, setBaseVersion] = useState(null);
  const [currentSource, setCurrentSource] = useState(null);
  const baseline = useRef({});
  const loadRef = useRef(null);
  const editor = useOperationalRecovery({ adapter: "onboarding_barn", action: "barn", form: barn, setForm: setBarn,
    emptyForm: baseline.current, baseVersion, setBaseVersion, enabled: Boolean(baseVersion), label: "Facility profile",
    onLock: () => { baseline.current = {}; setBarn({}); setBaseVersion(null); setCurrentSource(null); },
    onRestore: () => setCurrentSource(null),
    onSuccess: async () => { await loadRef.current?.(); toast.success("Barn profile saved"); },
  });
  const { capture, requestConfig, locked } = editor;
  const rawProfile = (data) => Object.fromEntries(["name", "facility_type", "address", "timezone", "contact_email", "contact_phone", "logo_url", "disciplines"].map(key => [key, key === "disciplines" ? (data[key] || []).join(", ") : data[key] || ""]));
  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/onboarding/sources/barn", requestConfig);
      if (!current()) return;
      setBaseVersion(data.source_version);
      // Only a barn the server says has no zone is preselected: a stored New York may be a real choice, and whoever opens this may be travelling.
      const stored = data.data.timezone_stored !== false;
      const suggestion = stored ? null : browserZone();
      setSuggestedZone(suggestion);
      const profile = rawProfile(data.data);
      baseline.current = stored ? profile : { ...profile, timezone: suggestion || "" }; // with no suggestion, nothing is picked for them
      setBarn(baseline.current);
    } catch { if (current()) editor.setError("The facility profile could not be loaded. Reopen this form to try again."); }
  // The captured request identity is stable for this mounted editor.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capture, requestConfig]);
  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  const update = (patch) => { setBarn(current => ({ ...current, ...patch })); onAnyChange?.(); };
  const save = () => editor.submit({ ...barn, disciplines: (barn.disciplines || "").split(",").map(s => s.trim()).filter(Boolean) });
  const reviewSource = async () => {
    const current = capture();
    try { const { data } = await api.get("/onboarding/sources/barn", requestConfig); if (current()) setCurrentSource(data); }
    catch { if (current()) editor.setError("Current facility values could not be loaded."); }
  };
  if (!baseVersion || locked) return <OperationalRecoveryStatus editor={editor} />;

  return (
    <div className="space-y-5" data-testid="step-barn">
      <p className="text-equine-silver/70 text-[14px]">
        Tell us about your facility. This drives branding, timezone-aware schedules and contact details for owners.
      </p>
      <OperationalRecoveryStatus editor={editor} />
      <fieldset disabled={editor.disabled} className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <Field label="Barn name" value={barn.name} onChange={(v) => update({ name: v })} placeholder="Barn name" testid="barn-name" />
        <Select label="Facility type" value={barn.facility_type} onChange={(v) => update({ facility_type: v })} options={FACILITY_TYPES} testid="barn-type" />
        <Field label="Address" value={barn.address} onChange={(v) => update({ address: v })} placeholder="Barn address" testid="barn-address" />
        <Select label="Timezone" value={barn.timezone} onChange={(v) => update({ timezone: v })} options={zoneOptions(barn.timezone).map((z) => ({ v: z, l: z }))} testid="barn-tz" />
        {suggestedZone && barn.timezone === suggestedZone && <p className="text-[12.5px] text-equine-silver/70 md:col-start-2" data-testid="barn-tz-suggested">Suggested from this device. Save to use it.</p>}
        <Field label="Contact email" type="email" value={barn.contact_email} onChange={(v) => update({ contact_email: v })} placeholder="contact@your-domain.com" testid="barn-email" />
        <Field label="Contact phone" value={barn.contact_phone} onChange={(v) => update({ contact_phone: v })} placeholder="Phone number" testid="barn-phone" />
        <Field label="Logo URL" value={barn.logo_url} onChange={(v) => update({ logo_url: v })} placeholder="https://…" testid="barn-logo" />
        <Field
          label="Disciplines (comma-sep)"
          value={barn.disciplines || ""}
          onChange={(v) => update({ disciplines: v })}
          placeholder="Show Jumping, Dressage, Hunters"
          testid="barn-disc"
        />
      </fieldset>
      <button onClick={save} disabled={editor.disabled} className="btn-primary" data-testid="barn-save">
        {editor.busy ? "Saving…" : "Save profile"}
      </button>
      <button type="button" className="btn-secondary ml-3" disabled={editor.disabled} onClick={reviewSource}>Review current saved values</button>
      {currentSource && <div className="border rounded p-3 space-y-2">
        <p>Review the current facility values before applying your unfinished edits to this version.</p>
        <dl>{Object.entries(rawProfile(currentSource.data)).map(([key, value]) => <div key={key}><dt>{key.replace(/_/g, " ")}</dt><dd className="whitespace-pre-wrap break-words">{value || "—"}</dd></div>)}</dl>
        <button type="button" className="btn-secondary" disabled={editor.disabled} onClick={async () => {
          const current = capture();
          try { await editor.recovery.preserve({ form: barn, baseVersion: currentSource.source_version, pendingCreate: null });
            if (current()) { setBaseVersion(currentSource.source_version); setCurrentSource(null); }
          } catch (error) { if (current()) editor.setError(error.message); }
        }}>Keep my edits against this version</button>
      </div>}
    </div>
  );
};

export default BarnStep;
