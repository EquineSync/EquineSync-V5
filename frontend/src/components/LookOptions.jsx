// The looks as one set of radio buttons: the Colors card in Settings and the choice at first sign-in draw the same ones.
import React from "react";
import { LOOKS } from "../lib/looks";

export default function LookOptions({ name, value, busy, onChoose, className = "" }) {
  return (
    <fieldset className={className}>
      <legend className="sr-only">Your colors</legend>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        {LOOKS.map((look) => (
          <label key={look.id} data-testid={`look-${look.id}`}
            className={`flex items-center gap-3 rounded-xl border-2 bg-equine-surface p-3 min-h-[44px] cursor-pointer focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-equine-navy ${look.id === value ? "border-equine-chosen" : "border-equine-hairline hover:border-equine-graphite"}`}>
            <input type="radio" name={name} value={look.id} checked={look.id === value} aria-disabled={Boolean(busy)}
              onChange={() => onChoose(look)} className="w-4 h-4 shrink-0 accent-equine-chosen" />
            <span className="min-w-0 flex-1">
              <span className="block text-[15px] font-medium text-equine-ink">{look.name}</span>
              <span className="block text-sm text-equine-inkMuted">{look.about}</span>
            </span>
            <span aria-hidden="true" className={`look-swatch ${look.swatch}`} />
          </label>
        ))}
      </div>
    </fieldset>
  );
}
