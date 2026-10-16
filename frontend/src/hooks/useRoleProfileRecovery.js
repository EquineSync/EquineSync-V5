import { useEffect, useMemo, useRef, useState } from "react";
import { activeBarn, api } from "../lib/api";
import { toast } from "sonner";
import useProtectedDraft from "./useProtectedDraft";

const messageOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || error?.message || fallback;
};

// This adapter preserves only the existing role's raw editable fields. The
// guardian consent status and all server metadata are deliberately excluded.
export default function useRoleProfileRecovery({ kind, endpoint, user, empty, profile, setProfile, setCompletion, loading, error, setSaving, onSubmit }) {
  const expectedUser = user?.id;
  const expectedBarn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  const requestConfig = useMemo(() => ({ _expectedUser: expectedUser, _expectedBarn: expectedBarn }), [expectedUser, expectedBarn]);
  const fields = Object.keys(empty).filter((key) => key !== "consent_status");
  const raw = Object.fromEntries(fields.map((key) => [key, profile[key] ?? empty[key]]));
  const [baseVersion, setBaseVersion] = useState(null);
  const [pendingSave, setPendingSave] = useState(null);
  const [saveError, setSaveError] = useState("");
  const [currentReview, setCurrentReview] = useState(null);
  const [epoch, setEpoch] = useState(0);
  const [locked, setLocked] = useState(false);
  const generation = useRef(0);
  const busy = useRef(false);
  const baseline = useRef(null);
  useEffect(() => () => { generation.current += 1; }, []);
  useEffect(() => {
    if (!loading && !error && baseVersion === null && !locked) {
      baseline.current = { ...empty, ...profile };
      setBaseVersion(profile.recovery_version || "new");
    }
  }, [loading, error, baseVersion, locked, empty, profile]);
  const recovery = useProtectedDraft({ adapter: `role_profile_${kind}`, subjectId: user?.id,
    sourceVersion: "role-profile:v1", resetToken: epoch,
    enabled: !loading && !error && baseVersion !== null,
    value: { form: raw, baseVersion, pendingSave }, label: "Role profile",
    onRestore: (saved) => {
      setProfile((current) => ({ ...current, ...saved.form }));
      setBaseVersion(saved.baseVersion || "new"); setPendingSave(saved.pendingSave || null);
      setCurrentReview(null); setSaveError("");
    },
    onDiscard: () => { setProfile(baseline.current || empty); setBaseVersion(baseline.current?.recovery_version || "new"); setPendingSave(null); setCurrentReview(null); setSaveError(""); },
    onLock: () => { generation.current += 1; busy.current = false; baseline.current = null; setBaseVersion(null); setLocked(true); setSaving(false); setProfile(empty); setCompletion({ percent: 0, missing_fields: [] }); setPendingSave(null); setCurrentReview(null); setSaveError(""); },
    onSubmit,
  });

  const acceptReceipt = async (data, current) => {
    if (data?.status !== "saved" || !data.profile?.recovery_version) throw new Error("The save receipt was not returned. Check the save before trying again.");
    await recovery.complete();
    if (!current()) return false;
    const saved = { ...empty, ...data.profile };
    baseline.current = saved; setProfile(saved); setCompletion(data.profile.completion || { percent: 0, missing_fields: [] });
    setBaseVersion(data.profile.recovery_version); setPendingSave(null); setCurrentReview(null); setEpoch((n) => n + 1);
    toast.success(data.changed_since_save ? "Your save was received. A later saved version is now shown." : "Profile saved");
    return true;
  };

  const checkSave = async () => {
    if (busy.current || locked || !pendingSave) return false;
    busy.current = true; setSaving(true); setSaveError("");
    const attempt = generation.current; const current = () => attempt === generation.current;
    try {
      const { data } = await api.get(`${endpoint}/save-receipts/${encodeURIComponent(pendingSave.request_id)}`, requestConfig);
      if (!current()) return false;
      return await acceptReceipt(data, current);
    } catch (failure) {
      if (!current()) return false;
      if (failure?.response?.data?.detail?.code === "profile_source_changed") {
        try { await recovery.preserve({ form: raw, baseVersion, pendingSave: null }); }
        catch (storageError) { if (current()) { setPendingSave(null); setSaveError(messageOf(storageError, "The rejected save was not applied. Keep this page open to preserve your input.")); } return false; }
        if (!current()) return false;
        setPendingSave(null);
      }
      setSaveError(messageOf(failure, "The save outcome is still unknown. Keep this draft held and check again."));
      return false;
    } finally { if (current()) { busy.current = false; setSaving(false); } }
  };

  const save = async (payload) => {
    if (pendingSave) return checkSave();
    if (busy.current || locked) return false;
    busy.current = true; setSaving(true); setSaveError(""); setCurrentReview(null);
    const attempt = generation.current; const current = () => attempt === generation.current;
    let submitted = false;
    try {
      const pending = { request_id: globalThis.crypto?.randomUUID?.() || `profile-${Date.now()}-${Math.random().toString(36).slice(2)}` };
      await recovery.preserve({ form: raw, baseVersion, pendingSave: pending });
      if (!current()) return false;
      setPendingSave(pending); submitted = true;
      const { data } = await api.post(`${endpoint}/save-commands`, { request_id: pending.request_id, base_version: baseVersion, profile: payload }, requestConfig);
      if (!current()) return false;
      return await acceptReceipt(data, current);
    } catch (failure) {
      if (!current()) return false;
      if (!submitted || [400, 422].includes(failure?.response?.status) || failure?.response?.data?.detail?.code === "profile_source_changed") {
        // A known validation/source rejection did not write a profile. Preserve
        // the editable input without an unresolved-command marker.
        if (submitted) {
          try { await recovery.preserve({ form: raw, baseVersion, pendingSave: null }); }
          catch (storageError) { if (current()) { setPendingSave(null); setSaveError(messageOf(storageError, "The rejected save was not applied. Keep this page open to preserve your input.")); } return false; }
        }
        if (!current()) return false;
        setPendingSave(null);
      }
      setSaveError(messageOf(failure, "The save outcome is unknown. Check the save before trying again."));
      return false;
    } finally { if (current()) { busy.current = false; setSaving(false); } }
  };

  const reviewCurrent = async () => {
    if (busy.current || locked || pendingSave) return false;
    busy.current = true; setSaving(true); setSaveError("");
    const attempt = generation.current; const current = () => attempt === generation.current;
    try {
      const { data } = await api.get(endpoint, requestConfig);
      if (!current()) return false;
      if (!data.recovery_version) throw new Error("This profile version could not be verified.");
      setCurrentReview(data);
    } catch (failure) { if (current()) setSaveError(messageOf(failure, "The current saved profile could not be loaded.")); }
    finally { if (current()) { busy.current = false; setSaving(false); } }
    return false;
  };
  const keepEdits = async () => {
    if (!currentReview || locked || pendingSave || busy.current) return false;
    busy.current = true; setSaving(true);
    const attempt = generation.current;
    try {
      await recovery.preserve({ form: raw, baseVersion: currentReview.recovery_version, pendingSave: null });
      if (attempt !== generation.current) return false;
      setBaseVersion(currentReview.recovery_version); setCurrentReview(null); setSaveError("");
      return true;
    } catch (failure) { if (attempt === generation.current) setSaveError(messageOf(failure, "Keep this page open to preserve your edits.")); return false; }
    finally { if (attempt === generation.current) { busy.current = false; setSaving(false); } }
  };
  return { recovery, generation, requestConfig, pendingSave, saveError, currentReview, locked, save, checkSave, reviewCurrent, keepEdits, fields };
}
