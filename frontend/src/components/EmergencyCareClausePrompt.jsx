// #1597: on a barn's dashboard (its owner or manager) and a trainer's, a prompt to fill in the emergency veterinary care
// clause their clients approve, or, once filled in, which version clients are approving. Renders nothing when switched
// off, for anyone else, and while the read hasn't answered or failed: it is a prompt, not a record.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Stethoscope } from "lucide-react";
import { Card } from "./Primitives";
import { CLAUSE_PAGE, readMine } from "../lib/emergencyCareClause";

export default function EmergencyCareClausePrompt({ className = "" }) {
  const [mine, setMine] = useState(null);
  useEffect(() => {
    let live = true;
    readMine().then((data) => { if (live) setMine(data); }).catch(() => { if (live) setMine(null); });
    return () => { live = false; };
  }, []);
  if (!mine || !["barn", "trainer"].includes(mine.party)) return null;
  const current = mine.current;
  const approved = Array.isArray(mine.approvals) ? mine.approvals.length : 0;
  return (
    <Card className={className} data-testid="emergency-care-clause-prompt">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><Stethoscope className="w-3.5 h-3.5" /> Emergency care clause</div>
      {current ? (
        <p className="text-[15px] text-equine-ivory" data-testid="emergency-care-clause-prompt-current">
          Version {current.version} is with your clients to approve. {approved === 0 ? "No client has approved it yet."
            : `${approved} ${approved === 1 ? "client has" : "clients have"} approved it.`}
        </p>
      ) : (
        <p className="text-[15px] text-equine-ivory" data-testid="emergency-care-clause-prompt-blank">
          Fill in the blanks in the emergency veterinary care clause, so your clients can approve what you may do for their
          horses in an emergency when they can't be reached.
        </p>
      )}
      <Link to={CLAUSE_PAGE} className="btn-secondary text-sm !py-2 !px-3 mt-3 inline-block" data-testid="emergency-care-clause-prompt-open">
        {current ? "Review or change it" : "Fill it in"}
      </Link>
    </Card>
  );
}
