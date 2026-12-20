import React from "react";
import { ShieldAlert } from "lucide-react";
import { Link } from "react-router-dom";
import { Card, PageHeader } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import { resolvePostLoginPath } from "../lib/roleLanding";

export default function Forbidden() {
  const { user } = useAuth() || {};
  return (
    <div data-testid="forbidden-page">
      {/* Shown at the refused page's own address (App.js RoleProtected, and MessagingEntry at /messaging), so its feature
          home is the refused feature. */}
      <PageHeader
        homeLinks={false}
        eyebrow="Access"
        title="Permission needed"
        subtitle="This workspace is limited to roles with the right barn permissions."
      />
      <Card hover={false} className="text-center py-14">
        <ShieldAlert className="w-8 h-8 mx-auto mb-4 text-equine-clay" />
        <div className="font-display text-2xl text-equine-ink mb-2">This page is not available for your role.</div>
        <div className="text-sm text-equine-inkMuted mb-4">Use the sidebar to continue with the tools available to you.</div>
        <Link to={user ? resolvePostLoginPath(user) : "/"} className="btn-secondary min-h-[44px] inline-flex items-center" data-testid="forbidden-home">Go to your home</Link>
      </Card>
    </div>
  );
}
