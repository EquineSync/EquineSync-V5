import React, { useLayoutEffect } from "react";
import useWidgetRead from "../hooks/useWidgetRead";

// An ended sign-in on any of the rider's reads clears the entire workspace.
export default function RiderEvidenceRead({ path, pick, config, onExpiry, label, children }) {
  const [read, retry] = useWidgetRead(path, pick, config);
  useLayoutEffect(() => {
    if (read.status === "signedOut") onExpiry();
  }, [read.status, onExpiry]);

  if (read.status === "signedOut") return null;
  if (read.status === "refused") return <p role="status">{label} is unavailable.</p>;
  if (read.status === "failed") return <div role="alert">{label} could not be loaded.{" "}
    <button type="button" className="btn-secondary" disabled={read.retrying} onClick={retry}>Try again</button></div>;
  if (read.status !== "answered") return <p role="status">Loading {label.toLowerCase()}…</p>;
  return children(read.rows);
}
