import React from "react";
import { useLocation } from "react-router-dom";
import WidgetBoundary from "./WidgetBoundary";

// FF-01-R006: the guard around the page a shell draws (AppShell, the Admin Portal's AdminLayout). A page that throws
// while rendering says so here, inside the shell, so the menu and the header stay and the person can go somewhere else.
// - Going to another page clears it: each navigation has its own location.key, and the next page is drawn at once. A
//   page that did not throw is never drawn afresh by it, so a query change keeps what the page holds.
// - Try Again mounts the page afresh, as opening it again would, so its reads start again.
// - The error is reported as WidgetBoundary reports it, and is never shown to the person.
// - Scope: the page only. A throw in the shell itself, or on a page outside a shell (the public pages, sign-in, the
//   steps before the shell), is not caught here.
export default function PageBoundary({ children }) {
  const { key } = useLocation();
  return (
    <WidgetBoundary name="The page" resetKey={key} notice={(retry) => <PageProblem onRetry={retry} />}>
      {children}
    </WidgetBoundary>
  );
}

function PageProblem({ onRetry }) {
  return (
    <div role="alert" className="text-equine-clay text-base py-2 flex items-center gap-3 flex-wrap" data-testid="page-problem">
      <span>This page could not be shown. Try again, or open another page from the menu.</span>
      <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry}>Try Again</button>
    </div>
  );
}
