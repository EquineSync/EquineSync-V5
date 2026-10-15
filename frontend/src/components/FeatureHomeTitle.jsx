import React from "react";
import { Link, useInRouterContext, useLocation } from "react-router-dom";
import { featureHomeForPath } from "../lib/featureHomes";

function RoutedTitle({ children }) {
  const { pathname } = useLocation();
  const home = featureHomeForPath(pathname);
  if (!home) return children;
  return <Link to={home} title="Open this feature's home" data-testid="feature-home-title"
    className="rounded-sm hover:underline underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4">{children}</Link>;
}

export default function FeatureHomeTitle({ children }) {
  const routed = useInRouterContext();
  return routed ? <RoutedTitle>{children}</RoutedTitle> : children;
}
