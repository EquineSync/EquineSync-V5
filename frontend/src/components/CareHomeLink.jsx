// FF-09-R009: Today → Care, shown only where the care views are on for this person (their preference read answers;
// any refusal or failure hides the link). Asked once per person and barn per page load.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";

const asked = new Map();

export function careViewsAvailable(userId, barnId) {
  const key = JSON.stringify([userId, barnId]);
  if (!asked.has(key)) {
    const forget = () => { asked.delete(key); return false; };
    asked.set(key, Promise.resolve().then(() => api.get("/care/views/preference"))
      .then((r) => (r && r.data && typeof r.data === "object" ? true : forget()), forget));
  }
  return asked.get(key);
}

export function forgetCareViewsAvailability() {
  asked.clear();
}

export default function CareHomeLink({ className = "" }) {
  const { user } = useAuth() || {};
  const barnId = activeBarn?.get?.() || user?.barn_id || null;
  const [on, setOn] = useState(false);
  useEffect(() => {
    let live = true;
    setOn(false);
    if (user?.id) careViewsAvailable(user.id, barnId).then((ok) => { if (live) setOn(ok); });
    return () => { live = false; };
  }, [user?.id, barnId]);
  if (!on) return null;
  return <Link to="/care" className={className} data-testid="today-care-link">Care</Link>;
}
