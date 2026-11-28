import React, { useLayoutEffect, useState } from "react";
import useWidgetRead, { isRow, isText } from "../hooks/useWidgetRead";
import { normalizeStaffDirectory } from "../lib/staffDirectory";

const pick = answer => {
  if (!Array.isArray(answer) && !Array.isArray(answer?.items)) return null;
  const rows = normalizeStaffDirectory(answer);
  return rows.every(r => isRow(r) && isText(r.full_name)) ? rows.map(({ id, full_name }) => ({ id, full_name })) : null;
};

export default function EventStaffChoices({ scope, children }) {
  const { lock, requestConfig } = scope;
  const [trainersOnly, setTrainersOnly] = useState(false);
  const [read, retry] = useWidgetRead(trainersOnly ? "/trainer/directory" : "/staff-portal/staff-directory", pick, requestConfig);
  useLayoutEffect(() => {
    if (read.status === "signedOut") lock();
    else if (read.status === "refused" && !trainersOnly) setTrainersOnly(true);
  }, [read.status, lock, trainersOnly]);
  if (read.status === "signedOut") return null;
  return <>
    {read.status === "failed" && <p role="alert">Staff choices could not be loaded. <button type="button" onClick={retry}>Try again</button></p>}
    {read.status === "refused" && <p>Staff choices are unavailable.</p>}
    {children(read.status === "answered" ? read.rows : [])}
  </>;
}
