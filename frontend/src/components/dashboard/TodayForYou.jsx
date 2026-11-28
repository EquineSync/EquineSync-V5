import React, { useEffect } from "react";
import useBarnToday from "../../hooks/useBarnToday";
import AssignedToYouCard from "./AssignedToYouCard";
import TodaysLessonsCard from "./TodaysLessonsCard";
import MessagesForYouCard from "./MessagesForYouCard";

// FF-01-R003 (R003-3): "Show Today first: action-needed work, schedule, assigned tasks and scoped communication, each
// with actual domain due state." The viewer's own day on the operating center. The barn's day is read once
// (GET /tasks/today, which also names the barn's local date); each card then shows its own loading, failed and as-of
// states, so one failing read never blanks the others.
// FF-01-R006 (R006-1c-3): this is the page's one read of the barn's day, so the barn's zone is handed up from here
// (onTimezone) for the page's "Updated" badge, never read a second time. Without an answer, none is handed up.
export default function TodayForYou({ onTimezone }) {
  const { read, retry, user } = useBarnToday();
  const timezone = read.status === "answered" ? read.data?.timezone : undefined;
  useEffect(() => { onTimezone?.(timezone); }, [onTimezone, timezone]);
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-12" data-testid="today-for-you">
      <AssignedToYouCard today={read} userId={user?.id} onRetry={retry} />
      <TodaysLessonsCard today={read} onRetryDay={retry} />
      <MessagesForYouCard timezone={timezone} />
    </div>
  );
}
