import React from "react";
import { Navigate, useLocation } from "react-router-dom";
import { safeLoginReturnPath } from "../lib/roleLanding";

export default function LoginRedirect() {
  const location = useLocation();
  const returnTo = safeLoginReturnPath(`${location.pathname}${location.search}${location.hash}`);
  return <Navigate to="/login" replace state={returnTo ? { returnTo } : null} />;
}
