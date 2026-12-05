// FF-05-R005 (R005-B): the manual fallback from guided migration. A person who would rather load their records
// themselves goes to the existing Bulk Import, which previews every row, lets them correct the CSV and preview again,
// keeps their CSV input privately for recovery, and creates official records only when they confirm the selected
// ready rows. This is plain navigation: it reads nothing, sends nothing and asks for
// no inbox permission. It goes through the router, so Setup's unsaved-input question still applies on the way out.
import React from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { ADMIN_ROLES, canAccessRole } from "../../lib/permissions";

export const BULK_IMPORT_PATH = "/settings/import";
// The roles App.js's Bulk Import route admits: permit(<BulkImport />, BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow).
// The link is shown to them only, so it never leads anyone to a page they can't open.
// MigrationManualImport.routes.test.js holds this list to the route's.
export const BULK_IMPORT_ROLES = ADMIN_ROLES;

export default function MigrationManualImport() {
  const user = useAuth()?.user;
  if (!canAccessRole(user, BULK_IMPORT_ROLES)) return null;
  return <p data-testid="migration-manual-import">
    Prefer to bring in records yourself, without the assistant? Bulk import loads a CSV of horses, owners, riders and other records: choose the record type, preview every row, and correct the CSV and preview again as needed. Your CSV text and file are kept privately so the work can be recovered. Official records are created only when you confirm the selected ready rows.{" "}
    <Link className="underline" to={BULK_IMPORT_PATH}>Open bulk import</Link>
  </p>;
}
