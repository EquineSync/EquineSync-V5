import React from "react";
import AssignedToYouCard from "./AssignedToYouCard";

// FF-01-R003 (R003-3): "Show Today first: action-needed work, schedule, assigned tasks and scoped communication, each
// with actual domain due state." The viewer's own day on the operating center. Each card reads its own source, with its
// own loading, failed and as-of states, so one failing read never blanks the others.
export default function TodayForYou() {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-12" data-testid="today-for-you">
      <AssignedToYouCard />
    </div>
  );
}
