import { useCallback, useEffect, useRef, useState } from "react";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useInputRecovery } from "../context/InputRecoveryContext";
import { ProtectedDraftSession, recoveryError } from "../lib/protectedDraftJournal";
import { createParticipantPreparation, inspectParticipantPreparation, admitParticipantDispatch, bindParticipantCompletion } from "../lib/participantReplyDispatch";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

// The statuses in which a draft is never ready, whatever else holds.
const NOT_READY = ["preparing", "unavailable", "error", "conflict", "locked", "completed"];

// value contains only the adapter's registered raw fields. onSubmit must
// return true only after its own validation/confirmation and known outcome.
// isEmptyCopy(saved), optional: whether a kept copy holds nothing to bring back. Such a copy is not restored or
// announced, and the kept copy then follows the form back to empty, so cleared or sent words do not return.
// A copy that holds a submitted action whose outcome is not known, or one not yet queued to send (a daily check keeps
// its queued command as `submission`, with no state): it is not deleted, and leaving asks about it even when nothing
// was typed this visit, so the person checks it first. The server refuses to discard a stored copy holding any of
// these.
const holdsUnresolvedAction = (value) => Boolean(value?.pendingApply || value?.pendingSave || value?.pendingCreate
  || value?.pendingConfirmation || value?.sendAttempt || Object.keys(value?.attempts || {}).length
  || value?.submission);
const notYetQueued = (value) => Boolean(value?.submission && !value.submission.state);
// What a kept copy holds of the person's input, for following the form back to empty: its form where the editor keeps
// one, otherwise the whole copy less any action it holds (the AI draft review keeps its edits at the top, FF-05-R006).
const HELD_ACTIONS = ["pendingApply", "pendingSave", "pendingCreate", "pendingConfirmation", "sendAttempt", "attempts", "submission"];
const inputOf = (copy) => (copy && Object.prototype.hasOwnProperty.call(copy, "form") ? copy.form
  : Object.fromEntries(Object.entries(copy || {}).filter(([field]) => !HELD_ACTIONS.includes(field))));
const NOT_YET_QUEUED = "This draft holds an action that is not yet queued to send. Submit it again (the same details "
  + "are used) or save the draft. It can't be deleted until then.";
// The same held action where the form says it can't submit it (a daily check its device already sent or dismissed,
// which its drawer then checks with the server, #1700): Delete Draft's refusal doesn't send the person to Submit.
const NOT_SENDABLE = "This draft holds an action that can't be sent again from here. Stay to review it. It can't be "
  + "deleted until then.";

export default function useProtectedDraft({ adapter, subjectId = null, recordId = null, sourceVersion = null, draftId, resetToken = 0, enabled = true, reviewCompletion = false, value, onRestore, onSubmit, canSubmit = true, label = "This form", dirty: dirtyOverride, isEmptyCopy, onDiscard, onLock }) {
  const auth = useAuth();
  const user = auth?.user;
  const { register, requestLeave, leaveDialogOpen, registerLeaveDialogContainer } = useInputRecovery() || {};
  const registrationId = useRef(null);
  if (!registrationId.current) registrationId.current = `draft-hook-${Math.random().toString(36).slice(2)}`;
  const session = useRef(null);
  const opened = useRef(null);
  // The session whose retained copy is being chosen (chooseConflict): until it resolves the draft is not ready and keeps
  // no save, so a save can't be sent from one copy and answered after the form holds another (the lead on #2074).
  const choosing = useRef(null);
  // How many choices each session has started: keep notes it when it begins and compares it once before it hands a save
  // back, so a choice that started (or started and finished) during any of keep's waits refuses the save (the lead).
  const choicesStarted = useRef(new WeakMap());
  const callbacks = useRef({ value, onRestore, onSubmit, canSubmit, onDiscard, dirtyOverride, isEmptyCopy, onLock });
  callbacks.current = { value, onRestore, onSubmit, canSubmit, onDiscard, dirtyOverride, isEmptyCopy, onLock };
  const baseline = useRef(JSON.stringify(value));
  const lastWritten = useRef(null);
  const participantHandoff = useRef(null);
  const settled = useRef(null);
  const holding = useRef(null);
  const dirty = useRef(false);
  // The lead on #1700 (19 Dec 2026, 7862055514): a draft restored from the account and left unchanged has nothing to
  // lose, so leaving is silent. The first form rendered from a restored copy is that copy as the form holds it; the
  // leave guard counts the form as unsaved only while it differs from it, unless it holds an action whose outcome is
  // not known (holdsUnresolvedAction), which is still asked about. Writing is unchanged.
  const restoredCopy = useRef(null), awaitingRestoredForm = useRef(false);
  const [state, setState] = useState({ status: "inactive", error: null, restored: false, ready: false });
  const [conflicts, setConflicts] = useState(null);
  const userId = user?.id || null;
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  const identity = JSON.stringify([userId, barnId, adapter, subjectId, recordId, sourceVersion, draftId, enabled, resetToken, reviewCompletion]);
  const update = useCallback((next) => {
    if (session.current?.completed) { dirty.current = false; return Promise.resolve(false); }
    const serialized = JSON.stringify(next);
    if (participantHandoff.current) {
      // The component adopts this already-preserved immutable preparation
      // after its await. Intermediate renders must not mirror its old form.
      if (serialized === participantHandoff.current) { lastWritten.current = serialized; participantHandoff.current = null; }
      return Promise.resolve(false);
    }
    // The page holds an action only after the copy saying so is saved. A render from before that doesn't hold it: kept
    // after that copy, it would take the action out of it, and the next visit would not know it had been sent. Nor does
    // such a render make the form clean. The first render that holds the action is saved as any other, with its words.
    if (holding.current) {
      if (next.pendingCreate?.request_id !== holding.current) return Promise.resolve(false);
      holding.current = null;
    }
    dirty.current = callbacks.current.dirtyOverride === undefined ? serialized !== baseline.current : Boolean(callbacks.current.dirtyOverride);
    const current = session.current;
    // The page learns that an action is settled only after the copy saying so is saved. A render from before that still
    // holds the action: kept after that copy, it would bring a finished action back as one still to check.
    if (settled.current && next.pendingCreate?.request_id === settled.current) return Promise.resolve(false);
    // A form that is empty again is written over the words kept before. Nothing else is, with nothing typed: not a newer
    // version of the record (another tab may be typing into the same copy), and not the render between an action's copy
    // and the action being held, which would take the held action out of that copy. The forms themselves are compared,
    // since what counts as empty can change with the rows on screen.
    const outdated = Boolean(callbacks.current.isEmptyCopy) && lastWritten.current !== null
      && JSON.stringify(inputOf(JSON.parse(lastWritten.current))) !== JSON.stringify(inputOf(next));
    if (!(dirty.current || outdated) || serialized === lastWritten.current || opened.current !== current || !current?.key || current.locked || current.conflicted) return Promise.resolve(false);
    lastWritten.current = serialized;
    return current.write(next).catch((error) => { lastWritten.current = null; throw error; });
  }, []);
  useEffect(() => {
    let alive = true;
    baseline.current = JSON.stringify(callbacks.current.value);
    dirty.current = false; lastWritten.current = null; opened.current = null; participantHandoff.current = null; settled.current = null; holding.current = null;
    restoredCopy.current = null; awaitingRestoredForm.current = false;
    setConflicts(null);
    if (!enabled) { setState({ status: "inactive", error: null, restored: false, ready: false }); return undefined; }
    if (!adapter || !userId) { setState({ status: "unavailable", error: "Private recovery is not available for this form in the current session.", restored: false, ready: false }); return undefined; }
    const current = new ProtectedDraftSession({ api, onState: (change) => {
      if (alive && change.status === "locked") { participantHandoff.current = null; setConflicts(null); callbacks.current.onLock?.(); }
      if (alive) setState((old) => ({ ...old, ...change, ready: opened.current === current && choosing.current !== current && !NOT_READY.includes(change.status) }));
    } });
    session.current = current;
    setState({ status: "preparing", error: null, restored: false, ready: false });
    const removeLifecycle = registerRecoveryLifecycle({ seal: async () => {
      participantHandoff.current = null;
      const sealing = current.seal();
      if (alive) setConflicts(null);
      callbacks.current.onLock?.();
      const ok = await sealing;
      if (alive) setState((old) => ({ ...old, status: "locked", ready: false }));
      return ok;
    } });
    const reconnect = () => {
      if (alive && opened.current === current && current.key && !current.locked && !current.completed) current.retryMirror().catch(() => {});
    };
    window.addEventListener("online", reconnect);
    current.open({ adapter, subject_id: subjectId, record_id: recordId, source_version: sourceVersion,
      ...(draftId ? { draft_id: draftId } : {}) }, userId, barnId, { reviewCompletion }).then((result) => {
      if (!alive || current.locked || current.sealing || !result || result.conflict || result.completed) return;
      setState((old) => ({ ...old, retainedCopies: Boolean(result.retainedCopies), ...(reviewCompletion ? { completionReviewed: result.completionReviewed === true } : {}) }));
      if (result.restored && !callbacks.current.isEmptyCopy?.(result.value)) {
        if (callbacks.current.dirtyOverride === true || (callbacks.current.dirtyOverride === undefined && JSON.stringify(callbacks.current.value) !== baseline.current)) {
          current.conflicted = true; current.state("conflict", "New input and an existing private draft both exist. Keep this page open while resolving them."); return;
        }
        opened.current = current;
        awaitingRestoredForm.current = true;
        callbacks.current.onRestore?.(result.value);
        lastWritten.current = JSON.stringify(result.value);
        dirty.current = true;
        setState((old) => ({ ...old, restored: true, ready: true }));
        current.mirror();
      } else {
        // Key import precedes the existing-copy scan. Do not write during
        // that scan: it could mistake this mount's new input for an old copy.
        opened.current = current;
        if (result.restored) { current.state("ready"); current.mirror(); }  // an empty copy: nothing to bring back
        setState((old) => ({ ...old, ready: true }));
        update(callbacks.current.value).catch(() => {});
      }
    }).catch((error) => {
      current.seal();
      // The refusal's code is kept so a form can offer the way out that refusal has (#1888: the care plan's held-save
      // exit, for plan_fields_only); the sentence shown stays the generic one.
      if (alive) setState({ status: error?.response?.status === 409 ? "conflict" : "unavailable",
        error: recoveryError(error), code: error?.response?.data?.detail?.code || null, restored: false, ready: false, openFailed: true });
    });
    return () => { alive = false; participantHandoff.current = null; window.removeEventListener("online", reconnect); removeLifecycle(); current.seal(); if (session.current === current) session.current = null; };
    // Identity is deliberately primitive: callback/options changes cannot
    // reopen a key or reset a user's draft mid-edit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity]);
  useEffect(() => { update(value).catch(() => {}); }, [value, update]);
  // The restored copy is the form as rendered by the restore's own commit, even when the form took nothing from it.
  useEffect(() => {
    if (!awaitingRestoredForm.current) return;
    awaitingRestoredForm.current = false; restoredCopy.current = JSON.stringify(callbacks.current.value);
  }, [state.restored]);
  const flush = useCallback(async () => {
    await update(callbacks.current.value);
    if (!session.current || opened.current !== session.current) throw new Error("Private recovery is still preparing or unavailable. Stay here to keep your input.");
    return session.current.flush();
  }, [update]);
  const keep = useCallback(async (next, { accountAcknowledgement = false, participantPreparation = false } = {}) => {
    const current = session.current;
    if (opened.current !== current || !current?.key || current.locked || current.sealing || current.conflicted || choosing.current === current) throw new Error("Private recovery is unavailable. Keep this page open; the action has not been submitted.");
    const choices = choicesStarted.current.get(current) || 0;
    dirty.current = true;
    if (participantPreparation) {
      if (adapter !== "participant_reply") throw new Error("This preparation is not registered for this form.");
      participantHandoff.current = JSON.stringify(next);
      await current.synchronize();
    }
    await current.write(next);
    if (participantPreparation) {
      lastWritten.current = JSON.stringify(next);
      await createParticipantPreparation(current,next);
    }
    await current.flush();
    if (accountAcknowledgement) {
      // Consequential online callers may require the exact private reference
      // acknowledged before their domain command can change its source.
      await current.synchronize();
      if (session.current !== current || opened.current !== current || !current.key || current.locked || current.sealing || current.conflicted || !current.record?.acknowledged || JSON.stringify(current.latest) !== JSON.stringify(next)) {
        throw new Error("Private account preservation was not confirmed. Keep this draft; the action has not been submitted.");
      }
    }
    // A choice of a retained copy began meanwhile, whether or not it has finished: the save is from the old copy.
    if (choosing.current === current || (choicesStarted.current.get(current) || 0) !== choices) throw new Error("Private recovery is unavailable. Keep this page open; the action has not been submitted.");
    lastWritten.current = JSON.stringify(next);
    return true;
  }, [adapter]);
  const preserve = useCallback(async (next, { holdsAction = false, ...options } = {}) => {
    // The action the last copy held and this one no longer does. If this copy is not saved, the action is still held.
    settled.current = !next.pendingCreate && lastWritten.current !== null
      ? JSON.parse(lastWritten.current).pendingCreate?.request_id || null : null;
    // holdsAction: this copy says an action is being sent, and the page takes the action up once it is saved.
    holding.current = holdsAction ? next.pendingCreate?.request_id || null : null;
    try { return await keep(next, options); } catch (error) { settled.current = null; holding.current = null; throw error; }
  }, [keep]);
  const inspectPreparedReply = useCallback(async value => {
    const current = session.current;
    if (adapter !== "participant_reply" || opened.current !== current) throw new Error("The reply preparation is unavailable.");
    return inspectParticipantPreparation(current,value);
  }, [adapter]);
  const dispatchPreparedReply = useCallback(async (value,isCurrent) => {
    const current = session.current;
    if (adapter !== "participant_reply" || opened.current !== current) throw new Error("The reply preparation is unavailable.");
    return admitParticipantDispatch(current,value,() => session.current === current && opened.current === current && isCurrent());
  }, [adapter]);
  const discard = useCallback(async () => {
    if (session.current && !session.current.conflicted && opened.current !== session.current) throw new Error("Private recovery is still preparing. Stay here until retained copies have been checked.");
    if (holdsUnresolvedAction(callbacks.current.value)) {
      const submittable = typeof callbacks.current.canSubmit === "function" ? callbacks.current.canSubmit() !== false
        : callbacks.current.canSubmit !== false;
      throw new Error(!notYetQueued(callbacks.current.value)
        ? "A submitted action has an unresolved outcome. Reconcile it before deleting this draft."
        : submittable ? NOT_YET_QUEUED : NOT_SENDABLE);
    }
    restoredCopy.current = null;
    if (!session.current?.id) { dirty.current = false; callbacks.current.onDiscard?.(); return true; }
    await session.current.discard(); dirty.current = false; holding.current = null;
    callbacks.current.onDiscard?.(); return true;
  }, []);
  const complete = useCallback(async ({ participantPreparation } = {}) => {
    dirty.current = false;
    try {
      if (participantPreparation) {
        if (adapter !== "participant_reply") throw new Error("This completion is not registered for this form.");
        await bindParticipantCompletion(session.current,participantPreparation);
      }
      return await session.current?.complete();
    }
    catch { setState((old) => ({ ...old, status: "error", error: "The action completed, but private draft cleanup needs attention. Do not submit it again." })); return false; }
    finally { participantHandoff.current = null; if (session.current) session.current.completed = true; dirty.current = false; }
  }, [adapter]);
  useEffect(() => {
    if (!register || !enabled) return undefined;
    // Unchanged: the form is the restored copy, and so is the last copy written (a reverted change whose save failed
    // is still held elsewhere). A held action, or a submitted check, is still asked about.
    const unchangedSinceRestore = () => restoredCopy.current !== null && !holdsUnresolvedAction(callbacks.current.value)
      && lastWritten.current === restoredCopy.current
      && JSON.stringify(callbacks.current.value) === restoredCopy.current;
    return register(registrationId.current, { label, dirty: () => dirty.current && !unchangedSinceRestore(),
      flush, discard, submit: () => callbacks.current.onSubmit?.(),
      canSubmit: () => typeof callbacks.current.canSubmit === "function" ? callbacks.current.canSubmit() !== false : callbacks.current.canSubmit !== false });
  }, [register, enabled, label, flush, discard, canSubmit]);
  const guardLeave = useCallback((action) => requestLeave ? requestLeave(action) : action(), [requestLeave]);
  const guardLocalLeave = useCallback((action) => requestLeave ? requestLeave(action, registrationId.current) : action(), [requestLeave]);
  const loadConflicts = useCallback(async () => {
    const current = session.current;
    const available = () => current && current === session.current && !current.locked && !current.sealing;
    if (!available()) return;
    try { const copies = await current.readConflicts(callbacks.current.value); if (available()) setConflicts(copies); }
    catch (error) { if (available()) setState((old) => ({ ...old, error: error.message || "The retained copies could not be opened." })); }
  }, []);
  const chooseConflict = useCallback(async (id) => {
    const current = session.current;
    const available = () => current && current === session.current && !current.locked && !current.sealing;
    if (!available() || choosing.current === current) return;   // a second click can't end the first choice's hold
    choosing.current = current;
    choicesStarted.current.set(current, (choicesStarted.current.get(current) || 0) + 1);
    setState((old) => ({ ...old, ready: false }));
    try {
      const restored = await current.resolveConflict(id);
      if (!available()) return;
      opened.current = current; holding.current = null;
      callbacks.current.onRestore?.(restored); lastWritten.current = JSON.stringify(restored); dirty.current = true;
      setConflicts(null); setState((old) => ({ ...old, restored: true, ready: true, retainedCopies: true }));
    } catch (error) {
      if (available()) setState((old) => ({ ...old, error: error.message || "The retained copy could not be selected.",
        ready: opened.current === current && !current.conflicted && !NOT_READY.includes(old.status) }));
    } finally {
      if (choosing.current === current) choosing.current = null;
    }
  }, []);
  return { ...state, update, preserve, flush, discard, complete, guardLeave, guardLocalLeave, leaveDialogOpen, registerLeaveDialogContainer, inspectPreparedReply, dispatchPreparedReply, conflicts, loadConflicts, chooseConflict, dirty: dirty.current };
}
