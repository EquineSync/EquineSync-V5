import React from "react";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Check, X, UtensilsCrossed, Clock, CheckCircle2 } from "lucide-react";
import { fmtTime } from "../lib/api";
import { useEngineTasksToday, horseLabel, bucketByTimeOfDay } from "../lib/engineTasks";
import FeedTaskInstructions from "../components/FeedTaskInstructions";
import useFeedInstructionReview from "../hooks/useFeedInstructionReview";
import HeldInstructionsCheck from "../components/HeldInstructionsCheck";
import { InstructionReviewNotices } from "../components/InstructionReviewNotice";

const FeedRow = ({ task, horses, onComplete, onSkip, syncState, reviews }) => {
  const done = task.status === "completed" || task.status === "skipped";
  const feedReview = useFeedInstructionReview(task);

  return (
    <div data-testid={`feed-row-${task.id}`} className="py-3 hairline">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Clock className="w-3.5 h-3.5 text-equine-inkMuted flex-shrink-0" />
        <div className="font-mono text-sm text-equine-inkMuted w-20 flex-shrink-0">
          {fmtTime(task.scheduled_at)}
        </div>
        <div className="flex-1 min-w-[7rem]">
          <div className="text-[15px] text-equine-ink break-words">{horseLabel(task, horses)}</div>
          <div className="text-sm text-equine-inkMuted break-words">
            {task.title}
          </div>
        </div>
        {syncState && (
          <span className={`w-1.5 h-1.5 rounded-full ${
            syncState === "failed" ? "bg-equine-clay" : "bg-equine-inkMuted animate-pulse"
          }`} />
        )}
        {done ? (
          <span className={`ml-auto inline-flex items-center gap-1.5 flex-shrink-0 text-sm ${task.status === "skipped" ? "text-equine-inkMuted" : "text-equine-ink"}`}>
            {task.status === "skipped" ? <X aria-hidden="true" className="w-5 h-5" /> : <CheckCircle2 aria-hidden="true" className="w-5 h-5" />}
            <span>{task.status === "skipped" ? "Not completed" : "Recorded complete"}</span>
          </span>
        ) : (
          <div className="ml-auto flex items-center gap-1.5 flex-shrink-0">
            <button
              onClick={() => onSkip(task, { reason: "Skipped from Feed Room" })}
              data-testid={`feed-skip-${task.id}`}
              className="hidden sm:inline-flex items-center justify-center w-8 h-8 rounded-lg text-equine-clay hover:bg-equine-clay/10 transition-colors"
              aria-label="Skip"
            >
              ×
            </button>
            <button
              data-testid={`feed-complete-${task.id}`}
              disabled={!feedReview.ready}
              onClick={() => { if(feedReview.capture()())onComplete(task); }}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-equine-action text-equine-onAction text-sm hover:bg-equine-actionHover active:scale-95 transition-all"
            >
              <Check className="w-3.5 h-3.5" strokeWidth={2.5} /> Mark
            </button>
          </div>
        )}
      </div>
      {!done && <div className="ml-[94px]"><InstructionReviewNotices task={task} horses={horses} reviews={reviews} /></div>}
      <FeedTaskInstructions task={task} horses={horses} onReviewChange={feedReview.update}/>
    </div>
  );
};

export default function Feed() {
  const { tasks, horses, loading, complete, skip, syncStateForTask, instructionReviews, instructionReviewCheck } =
    useEngineTasksToday(["feed"], { barnToday: true });
  const buckets = bucketByTimeOfDay(tasks);
  // Returned status is a record, not proof of the amount fed or a full outcome.
  const recordedComplete = tasks.filter((t) => t.status === "completed").length;
  const notCompleted = tasks.filter((t) => t.status === "skipped").length;

  const groups = [
    { key: "morning", label: "Morning", items: buckets.morning },
    { key: "midday", label: "Midday", items: buckets.midday },
    { key: "evening", label: "Evening", items: buckets.evening },
  ];

  return (
    <div data-testid="feed-page" className="pb-20 lg:pb-8">
      <PageHeader
        eyebrow="Feed Room"
        title="Today's Feeding"
        subtitle="Every meal flows through the unified care engine. Tap to sign off — completions sync to each horse's timeline."
        action={
          <StatusPill tone={recordedComplete === tasks.length && tasks.length ? "success" : "info"}>
            {recordedComplete} recorded complete · {notCompleted} not completed · {tasks.length} {tasks.length === 1 ? "task" : "tasks"}
          </StatusPill>
        }
      />
      <HeldInstructionsCheck reviews={instructionReviewCheck} />

      {loading && tasks.length === 0 ? (
        <div className="py-16 text-center text-equine-inkMuted text-sm">Loading today's rations…</div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          {groups.map((g) => (
            <Card key={g.key} data-testid={`feed-group-${g.key}`}>
              <div className="flex items-center justify-between mb-4">
                <h2 className="font-display text-2xl capitalize text-equine-ink">{g.label}</h2>
                <UtensilsCrossed strokeWidth={1.4} className="w-5 h-5 text-equine-lilac" />
              </div>
              {g.items.length === 0 ? (
                <div className="text-sm text-equine-inkMuted italic py-3">No meals scheduled.</div>
              ) : (
                g.items.map((t) => (
                  <FeedRow
                    key={t.id}
                    task={t}
                    horses={horses}
                    onComplete={complete}
                    onSkip={skip}
                    syncState={syncStateForTask(t.id)}
                    reviews={instructionReviews}
                  />
                ))
              )}
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
