import React from "react";
import { ArrowLeft } from "lucide-react";
import { Link, useInRouterContext } from "react-router-dom";
import { useReturnTarget } from "../lib/navigationOrigin";

// FF-01-R002: the app-wide Back. Nothing renders when the page is already the
// feature's home and was not opened from another in-app page.
function RoutedBackLink() {
  const target = useReturnTarget();
  if (!target) return null;
  return (
    <Link to={target.to} data-testid="app-back" data-origin={target.origin ? "page" : "home"}
      title={target.origin ? "Back to the page you came from" : "Back to this feature's home"}
      className="inline-flex items-center gap-2 min-h-[44px] mb-3 text-[13px] text-equine-platinum/70 hover:text-equine-ivory focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4">
      <ArrowLeft className="w-4 h-4" aria-hidden="true" /> Back
    </Link>
  );
}

export default function BackLink() {
  return useInRouterContext() ? <RoutedBackLink /> : null;
}
