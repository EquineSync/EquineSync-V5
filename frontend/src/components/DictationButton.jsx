import React, { useEffect, useRef, useState } from "react";
import { cancelDictation, dictationOffer, newCaptureId, startDictation, stopDictation } from "../native/dictation";

// FF-48-R002: deliberate-start dictation on this iPhone. While it listens the
// card says so and shows what it heard; Stop puts the words in the box, Cancel
// throws them away, and leaving the screen stops it and keeps what was heard
// as a private draft. Nothing is sent until the person creates the draft.
// Renders nothing unless the server switch and the device both allow it.
export default function DictationButton({ disabled, onText }) {
  const [offer, setOffer] = useState(null);
  const [state, setState] = useState("idle"); // idle | starting | preparing | listening | stopping
  const [heard, setHeard] = useState("");
  const [message, setMessage] = useState("");
  const listener = useRef(null);
  const segments = useRef([]);

  useEffect(() => {
    let live = true;
    dictationOffer().then((result) => { if (live) setOffer(result); });
    return () => {
      live = false;
      // Leaving the page never leaves the microphone on.
      if (listener.current) { listener.current.remove(); listener.current = null; cancelDictation().catch(() => {}); }
    };
  }, []);
  if (!offer?.available) return null;

  const done = () => {
    if (listener.current) listener.current.remove();
    listener.current = null;
    segments.current = [];
    setHeard("");
    setState("idle");
  };

  const start = async () => {
    setMessage("");
    setState("starting");
    segments.current = [];
    try {
      listener.current = await startDictation(newCaptureId(), (event) => {
        if (event.type === "preparing") setState("preparing");
        if (event.type === "listening") setState("listening");
        if (event.type === "segment") {
          segments.current = [...segments.current, event.text];
          setHeard(segments.current.join(" "));
        }
        if (event.type === "partial") setHeard([...segments.current, event.text].join(" "));
        if (event.type === "interrupted") {
          if (event.text) onText(event.text);
          setMessage(event.reason === "time_limit"
            ? "Dictation stopped after 5 minutes. What it heard is in the box; nothing has been sent."
            : "Dictation stopped when the app left the screen. What it heard is in the box; nothing has been sent.");
          done();
        }
      });
      setState((now) => (now === "starting" ? "listening" : now));
    } catch (error) {
      done();
      setMessage(error?.code === "microphone_denied"
        ? "Microphone access is off for EquineSync. Turn it on in Settings, or type the note."
        : "Dictation could not start. Type the note instead.");
    }
  };

  const stop = async () => {
    setState("stopping");
    try {
      const result = await stopDictation();
      if (result.text) onText(result.text);
      else setMessage("Nothing was heard.");
    } catch {
      setMessage("Dictation stopped. Type the note if anything is missing.");
    }
    done();
  };

  const cancel = async () => {
    await cancelDictation().catch(() => {});
    done();
    setMessage("Dictation cancelled; nothing was kept.");
  };

  const active = state !== "idle";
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
            <button type="button" className="btn-primary min-h-[44px]" disabled={state === "stopping" || state === "starting"} onClick={stop}
              data-testid="dictation-stop">Stop</button>
            <button type="button" className="btn-secondary min-h-[44px]" disabled={state === "stopping"} onClick={cancel}
              data-testid="dictation-cancel">Cancel</button>
          </div>
        </div>
      )}
      {message && <div className="mt-1 text-[12px] text-equine-inkMuted" data-testid="dictation-message">{message}</div>}
    </div>
  );
}
