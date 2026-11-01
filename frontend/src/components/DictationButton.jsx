import React, { useEffect, useRef, useState } from "react";
import { cancelDictation, dictationOffer, newCaptureId, startDictation, stopDictation } from "../native/dictation";

// FF-48-R002: deliberate-start dictation on this iPhone. While it listens the
// card says so and shows what it heard; Stop puts the words in the box, Cancel
// throws them away, and leaving the screen stops it and keeps what was heard
// as a private draft. Nothing is sent until the person creates the draft.
// Renders nothing unless the server switch and the device both allow it.

// Why the phone stopped listening (Voice/DictationPlugin.swift reasons), so the card shows the actual state.
const STOPPED = {
  left_screen: "Dictation stopped because the phone locked or EquineSync left the screen. It never listens in the background.",
  audio_interrupted: "Dictation stopped because a call or another app took the audio.",
  audio_route_changed: "Dictation stopped because the microphone or headphones changed.",
  time_limit: "Dictation stopped after 5 minutes.",
  analyzer_error: "Dictation stopped because speech recognition stopped working.",
  other: "Dictation stopped.",
};

export default function DictationButton({ disabled, onText, onActiveChange }) {
  const [offer, setOffer] = useState(null);
  const [state, setState] = useState("idle"); // idle | starting | preparing | listening | stopping | cancelling
  const [heard, setHeard] = useState("");
  const [message, setMessage] = useState("");
  // The capture in hand from the moment Start is pressed, before the phone has
  // answered, so Cancel or leaving the page can always stop it.
  const capture = useRef(null);

  useEffect(() => {
    let live = true;
    dictationOffer().then((result) => { if (live) setOffer(result); });
    return () => {
      live = false;
      // Leaving the page never leaves the microphone on.
      const current = capture.current;
      capture.current = null;
      if (current) {
        current.over = true;
        if (current.handle) current.handle.remove();
        cancelDictation(current.id).catch(() => {});
      }
    };
  }, []);
  useEffect(() => { if (onActiveChange) onActiveChange(state !== "idle"); }, [state, onActiveChange]);
  if (!offer?.available) return null;

  const done = (current) => {
    if (current) {
      current.over = true;
      if (current.handle) current.handle.remove();
    }
    if (capture.current === current) capture.current = null;
    setHeard("");
    setState("idle");
  };

  const start = async () => {
    setMessage("");
    setState("starting");
    const current = { id: newCaptureId(), handle: null, over: false, segments: [] };
    capture.current = current;
    const onEvent = (event) => {
      if (current.over) return;
      if (event.type === "preparing") setState("preparing");
      if (event.type === "listening") setState("listening");
      if (event.type === "segment") {
        current.segments = [...current.segments, event.text];
        setHeard(current.segments.join(" "));
      }
      if (event.type === "partial") setHeard([...current.segments, event.text].join(" "));
      if (event.type === "interrupted") {
        if (event.text) onText(event.text);
        // FF-48-R003: say what actually stopped it; dictation never carries on in the background.
        const why = Object.prototype.hasOwnProperty.call(STOPPED, event.reason) ? STOPPED[event.reason] : STOPPED.other;
        setMessage(`${why} What it heard is in the box; nothing has been sent.`);
        done(current);
      }
    };
    try {
      const handle = await startDictation(current.id, onEvent);
      if (current.over) {
        // Cancelled or left while the phone was still starting.
        handle.remove();
        cancelDictation(current.id).catch(() => {});
        return;
      }
      current.handle = handle;
      setState((now) => (now === "starting" || now === "preparing" ? "listening" : now));
    } catch (error) {
      if (current.over) return;
      done(current);
      setMessage(error?.code === "microphone_denied"
        ? "Microphone access is off for EquineSync. Turn it on in Settings, or type the note."
        : "Dictation could not start. Type the note instead.");
    }
  };

  const stop = async () => {
    const current = capture.current;
    setState("stopping");
    try {
      const result = await stopDictation();
      if (current && !current.over) {
        if (result.text) onText(result.text);
        else setMessage("Nothing was heard.");
      }
    } catch {
      if (capture.current === current) setMessage("Dictation stopped. Type the note if anything is missing.");
    }
    // A late answer for an old capture must not reset the button for a newer one.
    if (capture.current === current) done(current);
    else if (current) current.over = true;
  };

  const cancel = async () => {
    const current = capture.current;
    if (current) current.over = true;
    setState("cancelling");
    await cancelDictation(current?.id).catch(() => {});
    done(current);
    setMessage("Dictation cancelled; nothing was kept.");
  };

  const active = state !== "idle";
  const busy = state === "stopping" || state === "cancelling";
  return (
    <div className="mt-2" data-testid="dictation">
      {!active ? (
        <button type="button" className="btn-secondary min-h-[44px]" disabled={disabled} onClick={start} data-testid="dictation-start">
          Dictate on this iPhone
        </button>
      ) : (
        <div className="rounded-lg border border-equine-clay px-3 py-2" role="status" aria-live="polite" data-testid="dictation-active">
          <div className="flex items-center gap-2 text-[13px] text-equine-clay">
            <span className="inline-block h-2.5 w-2.5 rounded-full bg-equine-clay animate-pulse" aria-hidden="true" />
            {state === "preparing" ? "Getting the on-device speech model ready..." : "Listening on this iPhone. Audio stays on the phone."}
          </div>
          {heard && <div className="mt-1 text-[13px] text-equine-ink" data-testid="dictation-heard">{heard}</div>}
          <div className="mt-2 flex gap-2">
            <button type="button" className="btn-primary min-h-[44px]" disabled={busy || state !== "listening"} onClick={stop}
              data-testid="dictation-stop">Stop</button>
            <button type="button" className="btn-secondary min-h-[44px]" disabled={state === "cancelling"} onClick={cancel}
              data-testid="dictation-cancel">Cancel</button>
          </div>
        </div>
      )}
      {message && <div className="mt-1 text-[12px] text-equine-inkMuted" data-testid="dictation-message">{message}</div>}
    </div>
  );
}
