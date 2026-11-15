import React from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { REVIEWS_HOME } from "../lib/instructionReviews";

// FF-08-R005: a horse on this task has changed instructions the worker has not reviewed. An urgent change holds
// "done" on its tasks until they do (C65; the server decides); a routine one is only flagged. Shared by Today's task
// card and the engine task pages (Feed, Turnout, Medications, Rehab).
export function InstructionReviewNotice({ horseId, review, label }) {
  const routed = useInRouterContext();
  const text = review.urgent
    ? `Urgent: instructions changed${label}. Review before marking done`
    : `Instructions changed${label}. Review version ${review.version}`;
  const props = { className: `min-h-[44px] inline-flex items-center text-[12.5px] underline mr-3 ${review.urgent ? "text-equine-clay" : ""}`,
                  "data-testid": `task-instruction-review-${horseId}` };
  return routed ? <Link to={REVIEWS_HOME} {...props}>{text}</Link> : <a href={REVIEWS_HOME} {...props}>{text}</a>;
}

// One notice per reviewed horse on the task (at most three), each named when the task covers several horses. A task
// a merge moved off a profile (design B: its id is in that profile's taskIds) gets that profile's notice, always named,
// since the task now shows another horse.
export function InstructionReviewNotices({ task, horses = {}, reviews }) {
  const own = (task?.linked_horse_ids || []).filter((id) => reviews?.[id]);
  const from = task?.id ? Object.keys(reviews || {}).filter((id) => !own.includes(id) && reviews[id]?.taskIds?.includes(task.id)) : [];
  const ids = [...from, ...own].slice(0, 3);
  if (!ids.length) return null;
  const many = (task.linked_horse_ids || []).length > 1;
  const name = (id) => horses[id]?.name || reviews[id].horseName || "this horse";
  return ids.map((id) => (
    <InstructionReviewNotice key={`review-${id}`} horseId={id} review={reviews[id]}
                             label={from.includes(id) || many ? ` for ${name(id)}` : ""} />
  ));
}
