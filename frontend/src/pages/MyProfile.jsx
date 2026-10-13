import React from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader } from "../components/Primitives";
import { resolveRoleIntakePath, ROLE_INTAKE_PATHS } from "../lib/roleLanding";

export default function MyProfile() {
  const { user } = useAuth();
  const intakePath = user?.role === "barn_owner" ? ROLE_INTAKE_PATHS.barnOwner : resolveRoleIntakePath(user);
  const canOpenProfile = intakePath.startsWith("/role-intake/");
  return (
    <div data-testid="my-profile-page">
      <PageHeader eyebrow="Your workspace" title="My Profile" subtitle="Your identity and the profile for your current role." />
      <Card>
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-6">
          <div><dt className="label-eyebrow">Name</dt><dd className="mt-1 break-words">{user?.full_name || "Not provided"}</dd></div>
          <div><dt className="label-eyebrow">Email</dt><dd className="mt-1 break-words">{user?.email || "Not provided"}</dd></div>
          <div><dt className="label-eyebrow">Current role</dt><dd className="mt-1 capitalize">{user?.role?.replace(/_/g, " ") || "Not available"}</dd></div>
          <div><dt className="label-eyebrow">Current workspace</dt><dd className="mt-1 break-words">{user?.barn_name || (user?.workspace === "private" ? "Personal workspace" : "Current facility")}</dd></div>
        </dl>
        <p className="mt-6 text-sm text-equine-inkMuted">Name and sign-in email changes are not available here yet. <Link to="/support" className="underline">Contact support</Link> for help.</p>
      </Card>
      {canOpenProfile ? <Card className="mt-6">
        <h2 className="font-display text-2xl">Your role profile</h2>
        <p className="mt-2 text-sm text-equine-inkMuted">Review and update the details in your existing role profile.</p>
        <Link className="btn-primary inline-flex mt-4" to={intakePath}>Open role profile</Link>
      </Card> : <Card className="mt-6">
        <h2 className="font-display text-2xl">Your role profile</h2>
        <p className="mt-2 text-sm text-equine-inkMuted">A separate role profile editor is not available for this role yet.</p>
      </Card>}
      <p className="mt-6 text-sm text-equine-inkMuted">Manage sign-in security in <Link to="/account" className="underline">Account</Link> and preferences in <Link to="/settings" className="underline">Settings</Link>.</p>
    </div>
  );
}
