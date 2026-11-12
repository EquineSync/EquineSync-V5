// FF-09-R009 / FF-08-R009: a link the person may not follow, or a record that is not theirs to see, shows this:
// no record contents, and a way home they are allowed to use. Search is never the only way back.
import React from "react";
import { Link } from "react-router-dom";
import { ShieldAlert } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { resolvePostLoginPath } from "../lib/roleLanding";
import { Card } from "./Primitives";

// FF-01-R010: featureHome ({ to, label }) adds a way back to the feature the link came from, beside the role home.
export default function UnavailableState({ title = "This isn't available to you", message, testid = "unavailable-state", featureHome }) {
  const { user } = useAuth() || {};
  const home = user ? resolvePostLoginPath(user) : "/";
  return (
    <Card hover={false} className="text-center py-12" data-testid={testid}>
      <ShieldAlert className="w-8 h-8 mx-auto mb-4 text-equine-clay" aria-hidden="true" />
      <div className="font-display text-2xl text-equine-ink mb-2">{title}</div>
      {message && <div className="text-[13px] text-equine-inkMuted mb-4">{message}</div>}
      <Link to={home} className="btn-secondary min-h-[44px] inline-flex items-center" data-testid="unavailable-home">Go to your home</Link>
      {featureHome && <Link to={featureHome.to} className="btn-secondary min-h-[44px] inline-flex items-center ml-3" data-testid="unavailable-feature-home">{featureHome.label}</Link>}
    </Card>
  );
}
