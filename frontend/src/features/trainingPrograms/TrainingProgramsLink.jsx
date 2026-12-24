import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { can } from "../../lib/permissions";

// FF-13-R001: the way to the program editor from Training Sessions. Shown only to someone the program routes let
// write (training:write, by role or delegation) and only once the program list answers: with the programs switch
// off it answers 404, and to anyone else 403, and the link stays hidden.
export default function TrainingProgramsLink({ user, requestConfig }) {
  const allowed = can(user, "training:write");
  const [shown, setShown] = useState(false);
  useEffect(() => {
    setShown(false);
    if (!allowed) return undefined;
    let live = true;
    api.get("/training-programs", requestConfig)
      .then(({ data }) => { if (live) setShown(Array.isArray(data?.items)); })
      .catch(() => { if (live) setShown(false); });
    return () => { live = false; };
  }, [allowed, requestConfig]);
  if (!shown) return null;
  return (
    <div className="flex justify-end">
      <Link to="/training/programs" className="btn-secondary" data-testid="training-programs-link">Programs</Link>
    </div>
  );
}
