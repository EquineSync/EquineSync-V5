import React, { useId, useState } from "react";
import { Link } from "react-router-dom";
import { contextualAssistant } from "../lib/assistantAvailability";

// Opening a disclosure changes local presentation only: no request, recovery
// writer, model call, or new record query is attached to this action.
export default function ContextualAssistantAvailability({ lane, user, horseId }) {
  const entry = contextualAssistant({ lane, user, horseId });
  if (!entry) return null;
  const context = JSON.stringify([lane, user.id, user.barn_id, user.primary_barn_id, user.role, user.platform_role, horseId]);
  return <AvailabilityDisclosure key={context} entry={entry} />;
}

function AvailabilityDisclosure({ entry }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <section className="my-4 rounded-lg border border-current/15 p-4 text-sm" aria-label={`${entry.name} availability`}>
      <button type="button" className="min-h-11 underline underline-offset-4" aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
        {entry.name} assistant availability
      </button>
      {open && (
        <div id={id} className="mt-2 space-y-2">
          <p><strong>Unavailable</strong></p>
          <p>{entry.explanation}</p>
          <Link className="inline-flex min-h-11 items-center underline underline-offset-4" to={entry.manualPath}>{entry.manualLabel}</Link>
        </div>
      )}
    </section>
  );
}
