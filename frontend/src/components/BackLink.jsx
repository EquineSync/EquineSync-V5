import React from "react";
import { ArrowLeft } from "lucide-react";
import { Link, useInRouterContext, useNavigate } from "react-router-dom";
import { useReturnTarget } from "../lib/navigationOrigin";

// FF-01-R002: the app-wide Back. Nothing renders when the page is already the
// feature's home and was not opened from another in-app page. A page opened
// from the target goes back through history; otherwise the new entry is marked
// so it records no origin (the page left is not offered as a way "back").
function RoutedBackLink() {
  const target = useReturnTarget();
  const navigate = useNavigate();
  if (!target) return null;
  const onClick = (event) => {
    if (!target.steps || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(-target.steps);
  };
  return (
    <Link to={target.to} state={{ appBack: true }} onClick={onClick} data-testid="app-back"
      data-origin={target.origin ? "page" : "home"}
      title={target.origin ? "Back to the page you came from" : "Back to this feature's home"}
      className="inline-flex items-center gap-2 min-h-[44px] mb-3 text-[13px] text-equine-platinum/70 hover:text-equine-ivory focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4">
      <ArrowLeft className="w-4 h-4" aria-hidden="true" /> Back
    </Link>
  );
}

export default function BackLink() {
  return useInRouterContext() ? <RoutedBackLink /> : null;
}
