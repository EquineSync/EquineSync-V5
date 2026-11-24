// FF-10-R009: why a care screen's read didn't answer. A refusal (403/404) is said in neutral words, with no reason named
// and no connection hint; anything else is a failed read, which offers Try again.
export const failureKind = (err) => ([403, 404].includes(err?.response?.status) ? "refused" : "failed");

// FF-01-R006 (R006-1b), the lead (24 Nov 2026): a 401 means the sign-in has ended. For a widget's own read it is
// neither a refusal nor a failed read: the widget clears what it showed, with no stale note, and says to sign in
// again. Used by useWidgetRead and Today's own read only; failureKind above (the 1a care screens) is unchanged here
// and follows in R006-1c.
export const readFailure = (err) => (err?.response?.status === 401 ? "signedOut" : failureKind(err));
