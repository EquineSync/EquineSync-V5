import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";

export default function RiderEvidenceRead({ path, pick, config, onExpiry, label, children }) {
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    const load = async () => {
      try {
        const response = await api.get(path, config);
        if (current) {
          const rows = pick(response?.data);
          setRead(rows ? { status: "answered", rows } : { status: "failed" });
        }
      } catch (error) {
        const status = readFailure(error);
        // Expiry belongs to the sign-in that requested the data, even if this panel has closed.
        if (status === "signedOut") onExpiry();
        else if (current) setRead({ status });
      }
    };
    load();
    return () => { current = false; };
  }, [path, pick, config, onExpiry, attempt]);

  if (read.status === "refused") return <p role="status">{label} is unavailable.</p>;
  if (read.status === "failed") return <div role="alert">{label} could not be loaded.{" "}
    <button type="button" className="btn-secondary" disabled={read.retrying} onClick={() => {
      setRead({ status: "failed", retrying: true });
      setAttempt(value => value + 1);
    }}>Try again</button></div>;
  if (read.status !== "answered") return <p role="status">Loading {label.toLowerCase()}…</p>;
  return children(read.rows);
}
