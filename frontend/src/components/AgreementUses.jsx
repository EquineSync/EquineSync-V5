import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import AllowanceCount from "./AllowanceCount";
import AllowanceUses from "./AllowanceUses";

// FF-14-R010 (c): on Trainer Agreements, the person who pays for an agreement sees the lessons it was used on, under
// the version in force, in My Lessons' own words. The server decides who pays now and which version that is, and
// answers 404 to anyone else and while counting is off: then nothing shows. It is a read of its own, so a failure
// never hides the terms. ``children`` gets what to show under a version, and what to show when the read failed.
export default function AgreementUses({ agreementId, wanted, requestConfig, children }) {
  const [found, setFound] = useState(null);   // null: nothing to show; false: the read failed
  useEffect(() => {
    let live = true;
    setFound(null);
    const load = async () => {
      try {
        const { data } = await api.get(`/billing/trainer-bindings/agreements/${encodeURIComponent(agreementId)}/uses`, requestConfig);
        if (data?.agreement_id !== agreementId || !data.allowance || typeof data.version !== "number") throw new Error("Invalid uses response");
        if (live) setFound(data);
      } catch (e) {
        if (live) setFound(e?.response?.status === 404 ? null : false);
      }
    };
    if (wanted) load();
    return () => { live = false; };
  }, [agreementId, wanted, requestConfig]);
  const under = (version) => found && found.version === version ? <div className="my-3" data-testid={`agreement-uses-${agreementId}`}>
    <AllowanceCount row={found.allowance} />
    <AllowanceUses row={found.allowance} zone={found.barn_timezone} requestConfig={requestConfig} />
  </div> : null;
  // My Lessons' own line for a list it couldn't load says the count above stands; here the count is missing too.
  const failed = found === false
    ? <p role="status" className="my-3">The list of uses couldn't be loaded. Reload agreements to try again.</p> : null;
  return children(under, failed);
}
