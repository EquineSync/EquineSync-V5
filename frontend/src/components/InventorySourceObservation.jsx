import React from "react";
import { inventoryObservation } from "../lib/aiInventoryReview";

export default function InventorySourceObservation({ sourceType, candidate, testId }) {
  const observation = inventoryObservation(sourceType, candidate);
  return observation ? <div className="mb-3 text-sm text-equine-inkMuted" data-testid={testId}>
    <p>{observation.quantity}</p>
    <p>{observation.location}</p>
    {observation.reference ? <p>{observation.reference}</p> : null}
    {observation.notes.map((note, index) => <p key={index}>{note}</p>)}
    {observation.category ? <p>{observation.category}</p> : null}
    <p>Enter a current quantity only after verifying it. Leave it blank when unknown.</p>
  </div> : null;
}
