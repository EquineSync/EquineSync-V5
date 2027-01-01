import React, { useRef, useState } from "react";
import { api } from "../lib/api";

const labels = { allowance: "Agreement allowance", package: "Package credit" };

export default function LessonCoverageChoice({ lessonId, editor, onSaved, onEditing }) {
  const [view, setView] = useState(null);
  const [token, setToken] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const path = `/lessons/${encodeURIComponent(lessonId)}/coverage-choice`;

  async function request(save) {
    if (running.current) return;
    const current = editor.capture();
    running.current = true;
    setBusy(true);
    onEditing(true);
    setMessage("");
    try {
      const result = save
        ? await api.post(path, {revision: view.revision, token}, editor.requestConfig)
        : await api.get(path, editor.requestConfig);
      if (!current()) return;
      if (save) {
        setView(null);
        setToken("");
        await onSaved();
        if (current()) setMessage(`Saved coverage: ${labels[result.data.selected]}`);
      } else {
        setView(result.data);
        setToken("");
      }
    } catch {
      if (current()) {
        setView(null);
        setToken("");
        setMessage("Refresh coverage to check the current choice.");
      }
    } finally {
      running.current = false;
      if (current()) setBusy(false);
    }
  }

  function close() {
    setView(null);
    setMessage("");
    onEditing(false);
  }

  return <div>
    <button type="button" className="btn-secondary" disabled={busy || editor.locked || editor.pending}
      onClick={() => request(false)}>{view || message ? "Refresh coverage" : "Choose coverage"}</button>
    {view && <>
      {view.needs_review && <p role="status">The saved choice needs review.</p>}
      {view.selected && <p>Saved coverage: {labels[view.selected]}</p>}
      {view.options.length ? <>
        <label>Coverage for this lesson
          <select value={token} onChange={e => setToken(e.target.value)} disabled={busy}>
            <option value="">Select coverage</option>
            {view.options.map(option => <option key={option.token} value={option.token}>{labels[option.source]}</option>)}
          </select>
        </label>
        <button type="button" disabled={busy || !token} onClick={() => request(true)}>Save coverage</button>
      </> : <p>No eligible coverage choice is available.</p>}
    </>}
    {message && <p role="status">{message}</p>}
    {(view || message) && <button type="button" disabled={busy} onClick={close}>Close coverage</button>}
  </div>;
}
