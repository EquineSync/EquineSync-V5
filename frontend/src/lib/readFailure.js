// FF-10-R009: why a care screen's read didn't answer. A refusal (403/404) is said in neutral words, with no reason named
// and no connection hint; anything else is a failed read, which offers Try again.
export const failureKind = (err) => ([403, 404].includes(err?.response?.status) ? "refused" : "failed");
