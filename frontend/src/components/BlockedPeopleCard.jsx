// FF-28-R008: "Blocked People" on Settings, after your quiet hours (Identity's answer on #1672, 7733470436): who may
// message you belongs beside your own messaging controls. Adults only: hidden for a minor's account or a rider with no
// age on file, as Account.jsx hides the subscription card, and the server refuses those accounts too (403). Dormant:
// it shows nothing while GET /contact-blocks answers 404 (COMMS_FEATURES without contact_blocks), as MyQuietHoursCard
// does. Any other failed read still offers the page, which says why it can't list.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { UserX } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { isMinorAccount, riderAgeUnknown } from "../lib/billingAccess";
import { Card } from "./Primitives";

export const BLOCKED_PEOPLE_PATH = "/settings/blocked-people";

// What a block does and who can always reach you, in the same words here and in a thread's Block question
// (ParticipantInbox.jsx), as the lead asked on #2071.
export const BLOCK_EXPLAINED = "Someone you block can't start a conversation or reply to you in this barn. Barn owners "
  + "and managers, and trainers who work with you or your horse, can always reach you.";

export default function BlockedPeopleCard({ className = "" }) {
  const { user } = useAuth();
  const adult = Boolean(user) && !isMinorAccount(user) && !riderAgeUnknown(user);
  const [offered, setOffered] = useState(false);
  useEffect(() => {
    if (!adult) return undefined;
    let live = true;
    api.get("/contact-blocks").then(() => { if (live) setOffered(true); })
      .catch(err => {
        const status = err?.response?.status;
        if (live) setOffered(status !== 404 && status !== 403);
      });
    return () => { live = false; };
  }, [adult]);
  if (!adult || !offered) return null;
  return (
    <Card className={`mt-6 ${className}`} data-testid="blocked-people-card">
      <div className="label-eyebrow">Your Messages</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2">
        <UserX className="w-5 h-5 text-equine-lilac" aria-hidden="true" /> Blocked People
      </h3>
      <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">{BLOCK_EXPLAINED}</p>
      <Link to={BLOCKED_PEOPLE_PATH} className="btn-secondary inline-flex mt-4">See who you've blocked</Link>
    </Card>
  );
}
