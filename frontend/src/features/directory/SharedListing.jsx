import React, { useEffect } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { CATEGORY_LABEL } from "./directoryShared";
import { DASHBOARD_PATHS, SERVICE_PROVIDER_ROLES } from "../../lib/roleLanding";

// FF-27 D5: a directory listing shared in a message (core/directory_shares.py, PROVIDER_FEATURES=directory_shares).
// The message stores the listing's id only. Each reader gets it looked up again: `shown` is what the directory shows
// now (the id, the category and the provider's public fields), `hidden` is one sentence once it has left the directory.
// An older server sends neither, and the message reads as before. Nothing here is a code, a credit or a referral.
export const LISTING_ID = /^pls_[a-f0-9]{24}$/;   // core: f"pls_{uuid4().hex[:24]}"
export const SHARE_PARAM = "share";
export const HIDDEN_WORDS = "This listing is no longer in the directory.";
// Where Share opens the writer's own message box: Messages, or a provider's dashboard, where their box is.
export const shareHref = (id, role) => `${SERVICE_PROVIDER_ROLES.includes(role) ? DASHBOARD_PATHS.serviceProvider : "/messaging"}?${
  new URLSearchParams({ [SHARE_PARAM]: id }).toString()}`;
// The public fields a card shows, in the directory's order; one the provider didn't make public is left out.
const DETAILS = [["services", "Services"], ["service_area_states", "Service area (states)"], ["phone", "Phone"],
  ["email", "Email"], ["website", "Website"]];

// The listing a Share link carried (?share=<id>). Followed in this tab, the router state also holds what the
// directory showed when Share was chosen, so the composer can name it; after a reload the id is all there is.
export function sharedFromLink(search, state) {
  const values = new URLSearchParams(search).getAll(SHARE_PARAM);
  if (values.length !== 1 || !LISTING_ID.test(values[0])) return null;
  const seen = state?.sharedListing;
  const named = seen && seen.listing_id === values[0] && typeof seen.display_name === "string" && seen.display_name.trim();
  return { listing_id: values[0], listing: named ? seen : null };
}

// In a router only: hands the composer the listing a Share link carried, and takes ?share= off the address once the
// composer is done with it (`clear` changes: it was sent or removed), so a reload doesn't attach it again.
export function ShareFromLink({ onShare, clear = 0 }) {
  const { search, state } = useLocation();
  const [, setParams] = useSearchParams();
  useEffect(() => {
    const found = sharedFromLink(search, state);
    if (found) onShare(found);
  }, [search, state, onShare]);
  useEffect(() => {
    if (!clear) return;
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.delete(SHARE_PARAM);
      return next;
    }, { replace: true });
  }, [clear, setParams]);
  return null;
}

function Website({ value }) {
  if (!/^https?:\/\//i.test(value)) return value;
  return <a href={value} target="_blank" rel="noopener noreferrer" className="underline break-all">{value}</a>;
}

function words(value) {
  if (Array.isArray(value)) return value.filter((item) => typeof item === "string" && item.trim()).join(", ");
  return typeof value === "string" ? value.trim() : "";
}

function Listing({ listing, testid, children }) {
  return (
    <div className="mt-2 rounded-lg border border-equine-graphite/40 p-3 text-sm break-words" data-testid={testid}>
      <p className="text-equine-inkMuted">Shared Listing</p>
      <p className="text-equine-ink font-medium">{listing.display_name}</p>
      {CATEGORY_LABEL[listing.category] && <p className="text-equine-inkMuted">{CATEGORY_LABEL[listing.category]}</p>}
      {children}
    </div>
  );
}

// A message's card, as its reader is shown it now.
export default function SharedListingCard({ value, testid }) {
  if (value?.state === "hidden") {
    return <p className="mt-2 text-sm text-equine-inkMuted" data-testid={testid}>
      {typeof value.message === "string" && value.message.trim() ? value.message : HIDDEN_WORDS}</p>;
  }
  if (value?.state !== "shown" || typeof value.display_name !== "string" || !value.display_name.trim()) return null;
  const shown = DETAILS.filter(([name]) => words(value[name]));
  return (
    <Listing listing={value} testid={testid}>
      {shown.length > 0 && <dl className="grid gap-1 mt-2">
        {shown.map(([name, label]) => <div key={name}>
          <dt className="inline text-equine-inkMuted">{label}: </dt>
          <dd className="inline text-equine-ink">{name === "website" ? <Website value={words(value.website)} /> : words(value[name])}</dd>
        </div>)}
      </dl>}
    </Listing>
  );
}

// A composer's listing before it is sent, with Remove. Whether the directory still shows it is checked as it sends.
export function SharedListingDraft({ shared, onRemove, disabled, testid }) {
  const listing = shared.listing || { display_name: "A directory listing" };   // followed from a reload: the id only
  return (
    <Listing listing={listing} testid={testid}>
      <p className="text-equine-inkMuted mt-1">Only the listing is shared. It's checked against the directory when you send.</p>
      <button type="button" className="underline min-h-11" disabled={disabled} onClick={onRemove}>Remove</button>
    </Listing>
  );
}
