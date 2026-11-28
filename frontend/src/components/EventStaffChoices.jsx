import React, { useLayoutEffect } from "react";
import useWidgetRead, { isRow, isText } from "../hooks/useWidgetRead";
import { normalizeStaffDirectory } from "../lib/staffDirectory";

const pick = answer => {
  if (!Array.isArray(answer) && !Array.isArray(answer?.items)) return null;
  const rows = normalizeStaffDirectory(answer);
  return rows.every(r => isRow(r) && isText(r.full_name)) ? rows.map(({ id, full_name }) => ({ id, full_name })) : null;
};

export default function EventStaffChoices({ scope, trainersOnly = false, children }) {
  const [read, retry] = useWidgetRead(trainersOnly ? "/trainer/directory" : "/staff-portal/staff-directory", pick, scope.requestConfig);
  useLayoutEffect(() => { if (read.status === "signedOut") scope.lock(); }, [read.status, scope.lock]);
  if (read.status === "signedOut") return null;
  if (!trainersOnly && read.status === "refused") return <EventStaffChoices scope={scope} trainersOnly>{children}</EventStaffChoices>;
  return <>
    {read.status === "failed" && <p role="alert">Staff choices could not be loaded. <button type="button" onClick={retry}>Try again</button></p>}
    {read.status === "refused" && <p>Staff choices are unavailable.</p>}
    {children(read.status === "answered" ? read.rows : [])}
  </>;
}
