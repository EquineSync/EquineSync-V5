// FU-HLC-01 slice 1: the horse profile card's photo, and for someone who may edit the profile, its control.
// The server's ``photo`` block says where the photo comes from and whether this person may change it; this shows
// that and nothing more. Choosing a picture draws it afresh on this device as two JPEG copies and shows the display
// copy with the block's statement; "Save Photo" asks for the store's links, sends both copies, then confirms. The card
// keeps showing the saved photo until a new one is saved, so a failure leaves the earlier photo where it was.
import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../lib/api";
import { preparePhoto, PHOTO_UNREADABLE } from "../lib/photoPrepare";
import { putToIntent } from "../lib/uploads";

const messageOf = (err, fallback) => {
  if (err?.photoProblem) return err.photoProblem;
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return fallback;
};

// 44 px targets whatever the text size; a disabled secondary button looks disabled too.
const BUTTON = "min-h-[44px] disabled:opacity-50 disabled:cursor-not-allowed";

const fileOf = (copy) => ({ mime_type: "image/jpeg", byte_size: copy.blob.size, width: copy.width, height: copy.height });

/** ``onChanged(horseId)`` is called after a save or a remove, with the horse it was for. The page reads the horse
 *  again and keeps the answer only while that horse is still the one shown. */
export default function HorsePhotoControl({ horse, onChanged, prepare = preparePhoto }) {
  const photo = horse.photo || {};
  const canEdit = photo.can_edit === true;
  const hasPhoto = Boolean(photo.source) && photo.source !== "none";
  const [copies, setCopies] = useState(null);      // the two copies drawn from the chosen picture, until saved
  const [agreed, setAgreed] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const fileInput = useRef(null);
  const preview = useMemo(() => (copies ? URL.createObjectURL(copies.display.blob) : ""), [copies]);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);

  // With the switch off the server sends no photo block, and the card is drawn exactly as it was before.
  if (!horse.photo) {
    return (
      <div className="aspect-[4/3]">
        <img src={horse.photo_url} alt={horse.name} className="w-full h-full object-cover" />
      </div>
    );
  }

  const reset = () => { setCopies(null); setAgreed(false); setRemoving(false); setError(""); };

  const choose = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    reset();
    setError("");
    setBusy("Preparing the photo…");
    try {
      setCopies(await prepare(file));
    } catch (err) {
      setError(messageOf(err, PHOTO_UNREADABLE));
    } finally {
      setBusy("");
    }
  };

  const save = async () => {
    const horseId = horse.id;
    setError("");
    setBusy("Saving the photo…");
    try {
      const intent = (await api.post(`/horses/${horseId}/photo/upload-intent`, {
        display: fileOf(copies.display), thumb: fileOf(copies.thumb), statement_key: photo.statement?.key,
      })).data;
      await putToIntent(intent.uploads.display, copies.display.blob);
      await putToIntent(intent.uploads.thumb, copies.thumb.blob);
      await api.post(`/horses/${horseId}/photo/${intent.media_id}/confirm`);
      reset();
      await onChanged(horseId);
    } catch (err) {
      setError(messageOf(err, "The photo could not be saved. Try again."));
    } finally {
      setBusy("");
    }
  };

  const remove = async () => {
    const horseId = horse.id;
    setError("");
    setBusy("Removing the photo…");
    try {
      await api.delete(`/horses/${horseId}/photo`);
      reset();
      await onChanged(horseId);
    } catch (err) {
      setError(messageOf(err, "The photo could not be removed. Try again."));
    } finally {
      setBusy("");
    }
  };

  const idle = !copies && !removing;
  return (
    <div data-testid="horse-photo-card">
      <div className="aspect-[4/3] bg-equine-soft">
        {horse.photo_url ? (
          <img src={horse.photo_url} alt={horse.name} className="w-full h-full object-cover" data-testid="horse-photo" />
        ) : (
          <div className="w-full h-full flex items-center justify-center font-display text-6xl text-equine-inkMuted"
            data-testid="horse-photo-none" role="img" aria-label={`No photo of ${horse.name}`}>
            {horse.name?.[0]}
          </div>
        )}
      </div>
      {canEdit && (
        <div className="px-6 pt-4 space-y-3" data-testid="horse-photo-control">
          <input ref={fileInput} type="file" accept="image/*" className="sr-only" tabIndex={-1} aria-hidden="true"
            onChange={choose} data-testid="horse-photo-file" />
          {idle && (
            <div className="flex flex-wrap gap-2">
              <button type="button" className={`btn-secondary ${BUTTON}`} disabled={Boolean(busy)}
                onClick={() => { setError(""); fileInput.current?.click(); }} data-testid="horse-photo-add">
                {hasPhoto ? "Replace Photo" : "Add Photo"}
              </button>
              {hasPhoto && (
                <button type="button" className={`btn-secondary ${BUTTON}`} disabled={Boolean(busy)}
                  onClick={() => { setError(""); setRemoving(true); }} data-testid="horse-photo-remove">
                  Remove Photo
                </button>
              )}
            </div>
          )}
          {copies && (
            <div className="space-y-3">
              <img src={preview} alt={`New photo of ${horse.name}, not saved yet`}
                className="w-full aspect-[4/3] object-cover rounded-lg" data-testid="horse-photo-preview" />
              <label className="flex items-start gap-3 min-h-[44px] text-equine-ink">
                <input type="checkbox" className="mt-1 h-5 w-5 shrink-0" checked={agreed} disabled={Boolean(busy)}
                  onChange={(e) => setAgreed(e.target.checked)} data-testid="horse-photo-statement" />
                <span>{photo.statement?.text}</span>
              </label>
              <p className="text-sm text-equine-inkMuted">
                The photo was redrawn on this device, so details the camera saved with it, such as where it was
                taken, are not sent.
              </p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={`btn-primary ${BUTTON}`} disabled={!agreed || Boolean(busy)} onClick={save}
                  data-testid="horse-photo-save">
                  Save Photo
                </button>
                <button type="button" className={`btn-secondary ${BUTTON}`} disabled={Boolean(busy)} onClick={reset}
                  data-testid="horse-photo-cancel">
                  Cancel
                </button>
              </div>
            </div>
          )}
          {removing && (
            <div className="space-y-3">
              <p className="text-equine-ink">Remove this photo from {horse.name}&apos;s profile?</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={`btn-primary ${BUTTON}`} disabled={Boolean(busy)} onClick={remove}
                  data-testid="horse-photo-remove-confirm">
                  Remove Photo
                </button>
                <button type="button" className={`btn-secondary ${BUTTON}`} disabled={Boolean(busy)} onClick={reset}
                  data-testid="horse-photo-remove-cancel">
                  Keep the Photo
                </button>
              </div>
            </div>
          )}
          {busy && <div role="status" className="text-sm text-equine-inkMuted" data-testid="horse-photo-busy">{busy}</div>}
          {error && <div role="alert" className="text-sm text-equine-clay" data-testid="horse-photo-error">{error}</div>}
        </div>
      )}
    </div>
  );
}
