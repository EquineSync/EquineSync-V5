import React, { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Card, PageHeader } from "../components/Primitives";
import SignInAgain from "../components/SignInAgain";
import { operationError, useOperationalContext } from "../hooks/useOperationalRecovery";
import { api, fmtDateTime } from "../lib/api";
import { canBrowseRiderDirectory } from "../lib/riderProfiles";

const PATH = "/rider-profile-links";
const actionText = { set: "Linked", change: "Changed", remove: "Removed" };

// Both the directory and the management-only chooser read bounded pages. A late
// page from a previous view must never append names to the current one.
function usePage(path, scope, riderId) {
  const { capture, requestConfig } = scope;
  const [rows, setRows] = useState([]);
  const [next, setNext] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const epoch = useRef(0);
  const load = useCallback(async (after = null) => {
    const turn = ++epoch.current;
    const current = capture();
    setLoading(true);
    setError("");
    if (!after) { setRows([]); setNext(null); }
    try {
      const { data } = await api.get(path, { ...requestConfig, params: {
        ...(riderId ? { rider_id: riderId } : {}), ...(after ? { after } : {}),
      } });
      if (current() && turn === epoch.current) {
        setRows(previous => after ? [...previous, ...data.items] : data.items);
        setNext(data.next_after);
      }
    } catch (failure) {
      if (current() && turn === epoch.current) {
        setError(operationError(failure, "These records could not be read."));
      }
    } finally {
      if (current() && turn === epoch.current) setLoading(false);
    }
  }, [path, riderId, capture, requestConfig]);
  useEffect(() => {
    load();
    return () => { epoch.current += 1; };
  }, [load]);
  return { rows, next, loading, error, load };
}

function LinkEditor({ rider, scope, onClose, onRefresh }) {
  const options = usePage(PATH + "/students", scope);
  const [choice, setChoice] = useState(rider.profile?.id || "");
  const [attempt, setAttempt] = useState(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const gate = useRef(false);
  const same = choice === (rider.profile?.id || "") && !(rider.profile && !rider.profile.id);
  const save = async event => {
    event.preventDefault();
    if (gate.current || same || scope.locked) return;
    gate.current = true;
    setSaving(true);
    setError("");
    const current = scope.capture();
    const payload = attempt || { student_profile_id: choice || null, expected_version: rider.version,
      request_id: globalThis.crypto?.randomUUID?.() || `rider-link-${Date.now()}-${Math.random().toString(36).slice(2)}` };
    setAttempt(payload);
    try {
      await api.put(PATH + "/" + encodeURIComponent(rider.id), payload, scope.requestConfig);
      if (current()) onRefresh("Profile link saved.");
    } catch (failure) {
      if (!current()) return;
      const status = failure?.response?.status;
      if ([401, 403, 404, 409].includes(status)) {
        onRefresh("The current record must be reviewed before another change.");
      } else {
        if (status === 422) setAttempt(null);
        setError(operationError(failure, "The save could not be confirmed. Retry this same change."));
      }
    } finally {
      gate.current = false;
      if (current()) setSaving(false);
    }
  };
  return (
    <form className="mt-3 space-y-3" onSubmit={save}>
      <label className="block">Student profile
        <select className="input mt-1" value={choice} disabled={saving || Boolean(attempt)}
          onChange={event => setChoice(event.target.value)}>
          <option value="">No profile linked</option>
          {rider.profile?.id && !options.rows.some(item => item.id === rider.profile.id) &&
            <option value={rider.profile.id}>{rider.profile.name}</option>}
          {options.rows.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>
      {options.error && <p role="alert">{options.error}</p>}
      {options.error && <button type="button" className="btn-secondary" onClick={() => options.load(options.next)}>Retry profiles</button>}
      {options.next && !options.error && <button type="button" className="btn-secondary" disabled={options.loading}
        onClick={() => options.load(options.next)}>More profiles</button>}
      {options.loading && <p role="status">Reading student profiles…</p>}
      <p className="text-sm">Eligible guardians receive an in-app notice when you change this link.</p>
      {error && <p role="alert">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn-primary" disabled={saving || same || options.loading || Boolean(options.error)}>
          {attempt && !saving ? "Retry same change" : choice ? "Save link" : "Remove link"}
        </button>
        <button type="button" className="btn-secondary" onClick={onClose} disabled={saving || Boolean(attempt)}>Cancel</button>
      </div>
    </form>
  );
}

function Directory({ scope, riderId }) {
  const page = usePage(PATH, scope, riderId);
  const [editing, setEditing] = useState(null);
  const [message, setMessage] = useState("");
  const manager = ["admin", "barn_owner", "barn_manager"].includes(scope.user.role);
  const refresh = words => { setEditing(null); setMessage(words); page.load(); };
  return (
    <div>
      <PageHeader title="Rider profile links" subtitle="Student profiles linked to this barn’s rider records." />
      {message && <p role="status">{message}</p>}
      {page.error && <p role="alert">{page.error}</p>}
      {page.error && <button className="btn-secondary" onClick={() => page.load(page.next)}>Retry rider records</button>}
      {page.loading && <p role="status">Reading rider records…</p>}
      {!page.error && !page.loading && page.rows.length === 0 && <p>No current rider records.</p>}
      <div className="grid gap-4 md:grid-cols-2">
        {page.rows.map(rider => (
          <Card key={rider.id}>
            <section aria-label={rider.name}>
              <h2 className="font-display text-xl">{rider.name}</h2>
              <p>{rider.profile?.name || "No profile linked"}</p>
              {rider.last_change ? <p className="text-sm">
                {actionText[rider.last_change.action]} by {rider.last_change.by || "Name not recorded"} · {fmtDateTime(rider.last_change.at)}
              </p> : rider.profile && <p className="text-sm">Link maker and time: Not recorded</p>}
              {manager && (editing === rider.id
                ? <LinkEditor rider={rider} scope={scope} onClose={() => setEditing(null)} onRefresh={refresh} />
                : <button className="btn-secondary mt-3" disabled={editing !== null} onClick={() => { setEditing(rider.id); setMessage(""); }}>
                  {rider.profile ? "Edit link" : "Link student profile"}
                </button>)}
            </section>
          </Card>
        ))}
      </div>
      {page.next && !page.error && <button className="btn-secondary mt-4" disabled={page.loading}
        onClick={() => page.load(page.next)}>More rider records</button>}
    </div>
  );
}

export default function RiderProfileLinks() {
  const scope = useOperationalContext();
  const [params] = useSearchParams();
  const riderId = params.get("rider");
  if (scope.locked) return <SignInAgain />;
  if (!canBrowseRiderDirectory(scope.user)) return <p>Permission needed.</p>;
  return <Directory key={riderId || ""} scope={scope} riderId={riderId} />;
}
