import React, { useState } from "react";
import CitedSummary from "./CitedSummary";

// FF-38-R011, Trainer T1 (AI_FEATURES=assistant_lesson_prep): an optional,
// private prep note for one lesson. Shown only where the server offers it
// (Lessons.jsx asks once per page); a minor rider's name never reaches the AI.
export default function LessonPrep({ lessonId }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="basis-full" data-testid={`lesson-prep-${lessonId}`}>
      <button type="button" className="text-[12px] text-equine-deepIce underline underline-offset-2" onClick={() => setOpen((now) => !now)}
        aria-expanded={open} data-testid={`lesson-prep-toggle-${lessonId}`}>
        {open ? "Hide AI prep note" : "AI prep note (optional)"}
      </button>
      {open && (
        <div className="mt-2">
          <CitedSummary kind="lesson-prep" subject={lessonId} prepareLabel="Prepare note"
            describe={(ctx) => `Private, from this lesson's records${ctx.scope?.horse ? ` and ${ctx.scope.horse}'s recent work` : ""}. Nothing is changed or sent.`} />
        </div>
      )}
    </div>
  );
}
