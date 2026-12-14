// FU-HLC-01 slice 1: the horse profile card's photo, and for someone who may edit the profile, its control.
// The server's ``photo`` block says where the photo comes from and whether this person may change it; this shows
// that and nothing more. Adding a photo asks for the block's statement first, draws the picture afresh on this
// device as two JPEG copies, sends them to the store's links, then asks the server to confirm.
import React, { useRef, useState } from "react";
import { api } from "../lib/api";
import { preparePhoto } from "../lib/photoPrepare";
import { putToIntent } from "../lib/uploads";

const messageOf = (err, fallback) => {
  if (err?.photoProblem) return err.photoProblem;
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return fallback;
};

const fileOf = (copy) => ({ mime_type: "image/jpeg", byte_size: copy.blob.size, width: copy.width, height: copy.height });

export default function HorsePhotoControl({ horse, onChanged, prepare = preparePhoto }) {
  const photo = horse.photo || {};
  const canEdit = photo.can_edit === true;
  const hasPhoto = Boolean(photo.source) && photo.source !== "none";
  const [step, setStep] = useState("idle");          // idle | choosing | removing
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const fileInput = useRef(null);

  const reset = () => { setStep("idle"); setAgreed(false); };

  const save = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError("");
    setBusy("Saving the photo…");
    try {
      const copies = await prepare(file);
      const intent = (await api.post(`/horses/${horse.id}/photo/upload-intent`, {
        display: fileOf(copies.display), thumb: fileOf(copies.thumb), statement_key: photo.statement?.key,
      })).data;
      await putToIntent(intent.uploads.display, copies.display.blob);
      await putToIntent(intent.uploads.thumb, copies.thumb.blob);
      await api.post(`/horses/${horse.id}/photo/${intent.media_id}/confirm`);
      reset();
      await onChanged();
    } catch (err) {
      setError(messageOf(err, "The photo could not be saved. Try again."));
    } finally {
      setBusy("");
    }
  };

  // With the switch off the server sends no photo block, and the card is drawn exactly as it was before.
  if (!horse.photo) {
    return (
      <div className="aspect-[4/3]">
        <img src={horse.photo_url} alt={horse.name} className="w-full h-full object-cover" />
      </div>
    );
  }

  const remove = async () => {
    setError("");
    setBusy("Removing the photo…");
    try {
      await api.delete(`/horses/${horse.id}/photo`);
      reset();
      await onChanged();
    } catch (err) {
      setError(messageOf(err, "The photo could not be removed. Try again."));
    } finally {
      setBusy("");
    }
  };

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
          {step === "idle" && (
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-secondary" disabled={Boolean(busy)}
                onClick={() => { setError(""); setStep("choosing"); }} data-testid="horse-photo-add">
                {hasPhoto ? "Change photo" : "Add photo"}
              </button>
              {hasPhoto && (
                <button type="button" className="btn-secondary" disabled={Boolean(busy)}
                  onClick={() => { setError(""); setStep("removing"); }} data-testid="horse-photo-remove">
                  Remove photo
                </button>
              )}
            </div>
          )}
          {step === "choosing" && (
            <div className="space-y-3">
              <label className="flex items-start gap-3 min-h-[44px] text-equine-ivory">
                <input type="checkbox" className="mt-1 h-5 w-5 shrink-0" checked={agreed} disabled={Boolean(busy)}
                  onChange={(e) => setAgreed(e.target.checked)} data-testid="horse-photo-statement" />
                <span>{photo.statement?.text}</span>
              </label>
              <p className="text-sm text-equine-inkMuted">
                The photo is redrawn on this device before it is sent, so details the camera saved with it, such as
                where it was taken, are not kept.
              </p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className="btn-primary" disabled={!agreed || Boolean(busy)}
                  onClick={() => fileInput.current?.click()} data-testid="horse-photo-choose">
                  Choose photo
                </button>
                <button type="button" className="btn-secondary" disabled={Boolean(busy)} onClick={reset}
                  data-testid="horse-photo-cancel">
                  Cancel
                </button>
              </div>
              <input ref={fileInput} type="file" accept="image/*" className="sr-only" tabIndex={-1}
                aria-label="Photo file" onChange={save} data-testid="horse-photo-file" />
            </div>
          )}
          {step === "removing" && (
            <div className="space-y-3">
              <p className="text-equine-ivory">Remove this photo from {horse.name}&apos;s profile?</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className="btn-primary" disabled={Boolean(busy)} onClick={remove}
                  data-testid="horse-photo-remove-confirm">
                  Remove
                </button>
                <button type="button" className="btn-secondary" disabled={Boolean(busy)} onClick={reset}
                  data-testid="horse-photo-remove-cancel">
                  Keep the photo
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
