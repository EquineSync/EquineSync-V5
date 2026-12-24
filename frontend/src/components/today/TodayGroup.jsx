import React, { useState } from "react";
import { ChevronDown, ChevronUp, CheckSquare, Square } from "lucide-react";
import { StatusPill } from "../Primitives";
import { GROUP_META } from "../../lib/todayMeta";
import TaskCard from "./TaskCard";
import ReassignTask from "./ReassignTask";

/**
 * TodayGroup — one urgency-ordered band of tasks. Collapses by default
 * for non-urgent groups (later_today, completed_today, informational).
 *
 * Bulk mode: a tiny "Select all" chip appears in the header. Tap once to
 * select every visible task in this group; tap again to clear them.
 * Shaves 6–8 taps off a typical turnout round (OPERATIONAL_SIMULATION §3.1).
 *
 * FF-21-R003: `reassign` (Today's useReassignForms, passed only to barn leads and only while the server says the move
 * is governed) puts a Reassign control under each task card, outside the card's swipe area. Not in bulk mode; the
 * forms themselves live in Today, so hiding a card here loses nothing.
 *
 * FF-01-R003: `timezone` and `localDate` come from Today's own read, so each card tells its time on the barn's clock,
 * and a task from an earlier barn day names its date.
 */
const TodayGroup = ({
  groupKey, items, horses, onComplete, onSkip,
  onSelectToggle, selectedSet, bulkMode, syncStateForTask, bulkChoices = {}, onBulkChoice, onCorrected,
  onSelectGroup, onFeedReviewChange, instructionReviews, reassign = null, timezone, localDate,
}) => {
  const meta = GROUP_META[groupKey];
  const [open, setOpen] = useState(!meta.collapsed);
  if (!items.length && !meta.always) return null;

  const allSelected = bulkMode
    && items.length > 0
    && items.every((t) => selectedSet.has(t.id));

  return (
    <section className="mb-7" data-testid={`group-${groupKey}`}>
      <div className="flex items-center gap-3 mb-3">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex items-center gap-2.5 group"
        >
          <StatusPill tone={meta.tone} dot>{meta.label}</StatusPill>
          <span className="text-sm text-equine-inkMuted">{items.length}{groupKey === "completed_today" ? " records" : ""}</span>
        </button>

        {bulkMode && items.length > 0 && (
          <button
            type="button"
            data-testid={`group-${groupKey}-select-all`}
            onClick={() => onSelectGroup?.(groupKey, items, !allSelected)}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-sm uppercase tracking-[0.06em] transition-colors tap-44 ${
              allSelected
                ? "bg-equine-lavender text-equine-navy border-equine-lilac"
                : "bg-equine-card text-equine-inkMuted border-equine-hairline hover:border-equine-graphite"
            }`}
          >
            {allSelected
              ? <CheckSquare className="w-3 h-3" />
              : <Square className="w-3 h-3" />}
            {allSelected ? "All selected" : "Select all"}
          </button>
        )}

        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex-1 h-px bg-equine-hairline hover:bg-equine-graphite/60 transition-colors"
          aria-label={open ? "Collapse group" : "Expand group"}
        />
        {meta.collapsed && (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="text-equine-inkMuted tap-44 p-1"
            aria-label={open ? "Collapse group" : "Expand group"}
          >
            {open ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
          </button>
        )}
      </div>
      {open && (
        items.length === 0 ? (
          <div className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/35 px-4 py-3 text-sm text-equine-inkMuted">
            No tasks in this group right now.
          </div>
        ) : (
          <div className="space-y-2.5">
            {items.map((t) => (
              <React.Fragment key={t.id}>
                <TaskCard
                  task={t}
                  horses={horses}
                  onComplete={onComplete}
                  onSkip={onSkip}
                  onSelectToggle={onSelectToggle}
                  selected={selectedSet.has(t.id)}
                  bulkMode={bulkMode}
                  bulkChoice={bulkChoices[t.id]}
                  onBulkChoice={onBulkChoice}
                  onCorrected={onCorrected}
                  syncStateForTask={syncStateForTask}
                  onFeedReviewChange={onFeedReviewChange}
                  instructionReviews={instructionReviews}
                  timezone={timezone}
                  localDate={localDate}
                />
                {reassign && !bulkMode && <ReassignTask task={t} reassign={reassign} />}
              </React.Fragment>
            ))}
          </div>
        )
      )}
    </section>
  );
};

export default TodayGroup;
