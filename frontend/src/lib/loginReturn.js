// Only a local application location may survive sign-in. Keep its query/hash
// intact, but never return to authentication, enrollment or the admin login.
export const safeLoginReturnPath = (requestedPath) => {
  if (typeof requestedPath !== "string" || requestedPath.length > 4096 ||
      !requestedPath.startsWith("/") || requestedPath.startsWith("//") ||
      /[\\\u0000-\u0020\u007f]/.test(requestedPath)) return null;
  try {
    const url = new URL(requestedPath, "https://equinesync.invalid");
    if (url.origin !== "https://equinesync.invalid") return null;
    let path = url.pathname;
    // Encoded path delimiters/controls must not disguise an external target
    // or auth loop. Query values are preserved as opaque application data.
    for (let i = 0; i < 3; i += 1) {
      const decoded = decodeURIComponent(path);
      if (decoded === path) break;
      path = decoded;
    }
    if (/%[0-9a-f]{2}/i.test(path) || /[\\\u0000-\u0020\u007f]/.test(path) || path.startsWith("//")) return null;
    const normalized = new URL(path, "https://equinesync.invalid").pathname.toLowerCase();
    if (normalized === "/" || /^\/(?:login|logout|signup|enroll|reset-password|verify-email|accept-invite|docusign\/callback|api|static)(?:\/|$)/.test(normalized) ||
        /^\/admin\/portal(?:\/|$)/.test(normalized)) return null;
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return null;
  }
};

// A failed refresh requires a full reload to clear the expired auth tree. Store
// only the validated destination in React Router's existing history state, so
// no return URL or credentials are added to the login URL or local storage.
export const redirectToLoginAfterExpiry = (browser = typeof window === "undefined" ? null : window, { notice } = {}) => {
  // Already on a sign-in page (the app's or the Admin Portal's): nothing to reload, and a sign-in may be going on.
  if (!browser || /^\/(?:login|admin\/portal\/login)(?:\/|$)/i.test(browser.location.pathname)) return;
  const returnTo = safeLoginReturnPath(`${browser.location.pathname}${browser.location.search}${browser.location.hash}`);
  // `notice` is a reason the sign-in page shows (lib/guardianManaged.js); only the server's guardian text is passed.
  const usr = returnTo || notice ? { ...(returnTo ? { returnTo } : {}), ...(notice ? { notice } : {}) } : null;
  try {
    browser.history.replaceState({ ...browser.history.state, usr }, "", "/login");
    browser.location.reload();
  } catch {
    // Browsers that cannot retain history state still go to a safe login URL.
    browser.location.assign("/login");
  }
};
