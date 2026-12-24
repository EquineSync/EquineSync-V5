import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { activeBarn, api, fmtDate } from "../../lib/api";
import { Card, PageHeader, StatusPill } from "../../components/Primitives";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { APPEALS_OF, APPEAL_RULES, CATEGORIES, CATEGORY_LABEL, FIELDS, MY_REVIEWS, REVIEW_STATUS, SEARCH, identityKey, labelOf, monthWords, refusal, sharedWords, switchedOff, valueWords } from "./directoryShared";
import { AppealForm, AppealStatus, appealShape } from "./AppealParts";

// FF-27-R004, R005: search the provider directory, read a listing's published reviews and leave one. GET
// /directory/providers answers 404 while PROVIDER_FEATURES omits `directory`, so the page shows nothing until it
// answers; the review parts show only where GET /directory/reviews/mine answers (it also needs `directory_reviews`).
// The server's one ordering is the display name; nothing here ranks, rates, boosts or places anyone. Who may review is
// the server's to decide when a review is sent (core/provider_directory.py review_basis), so its words show here.
const PAGE_SIZE = 50;
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";
const SMALL = "text-sm text-equine-inkMuted";
// core/provider_directory.py ORDERING["explanation"], shown if an answer ever comes without it.
const ORDERING_WORDS = "Every listing that matches the filters is shown in the same alphabetical order of its display name. Nothing is boosted, and there is no paid placement.";
const NO_FILTERS = { category: "", state: "" };
const EMPTY_REVIEW = { rating: "", text: "" };
const SHOWN = FIELDS.filter((field) => field.name !== "display_name");
const REVIEW_RULES = "You can review a provider once they've completed a visit with one of your horses, or once you've paid one of their invoices. Your review is held until a platform admin publishes it. Once published it shows your rating, your words and the month you wrote it, never your name or your horse. You leave one review of each provider.";
// A published review as core published_reviews() returns it: a whole rating, words or none, and a month. Anything else
// is left out rather than shown half.
const publishedShape = (row) => row && typeof row === "object" && Number.isInteger(row.rating) && row.rating >= 1 && row.rating <= 5
  && (row.text == null || typeof row.text === "string") && (row.month == null || typeof row.month === "string");

// A person, barn or role change remounts the page, so it reads afresh (useOperationalContext seals it otherwise).
export default function ProviderDirectory() {
  const { user } = useAuth() || {};
  return <DirectorySearch key={identityKey(user, activeBarn?.get?.())} />;
}

function Website({ value }) {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value)) return sharedWords(value);
  return <a href={value} target="_blank" rel="noopener noreferrer" className="underline break-all">{value}</a>;
}

// A listing's published reviews, read only when asked: a page holds up to 50 listings.
function PublishedReviews({ state, onRead, id }) {
  if (!state || state.state === "failed") {
    return (
      <div className="mt-3" data-testid={`directory-published-${id}`}>
        {state?.state === "failed" && <p className="text-sm text-equine-clay" role="status">The reviews could not be loaded.</p>}
        <button type="button" className="text-sm underline text-equine-inkMuted" onClick={onRead} data-testid={`directory-published-read-${id}`}>
          {state?.state === "failed" ? "Try Again" : "Read Reviews"}
        </button>
      </div>
    );
  }
  if (state.state === "loading") return <p className={`${SMALL} mt-3`} data-testid={`directory-published-${id}`}>Loading reviews...</p>;
  if (state.state === "gone") {
    return <p className={`${SMALL} mt-3`} data-testid={`directory-published-${id}`}>This listing isn't shown in search now, so its reviews aren't either.</p>;
  }
  return (
    <div className="mt-3" data-testid={`directory-published-${id}`}>
      <h3 className="text-sm text-equine-ink font-medium">Published Reviews</h3>
      {state.items.length === 0 && <p className={SMALL}>No published reviews yet.</p>}
      <ul className="space-y-2 mt-1">
        {state.items.map((row, index) => (
          // A published review carries no id: nothing on it says who wrote it.
          <li key={index} className="text-sm" data-testid={`directory-published-${id}-${index}`}>
            <span className="text-equine-inkMuted">Rated {row.rating} out of 5{monthWords(row.month) ? ` · ${monthWords(row.month)}` : ""}</span>
            <p className="text-equine-ink break-words whitespace-pre-wrap">{typeof row.text === "string" && row.text.trim() ? row.text : "No written comment."}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

function DirectorySearch() {
  const [answer, setAnswer] = useState(null);
  const [available, setAvailable] = useState(false);
  const [failed, setFailed] = useState(false);
  const [notice, setNotice] = useState(null);
  const [filters, setFilters] = useState(NO_FILTERS);       // what the form shows
  const [applied, setApplied] = useState(NO_FILTERS);       // what the shown results answer
  const [more, setMore] = useState(false);
  const [names, setNames] = useState({});
  const [reviewsOn, setReviewsOn] = useState(false);
  const [mine, setMine] = useState(null);
  const [mineFailed, setMineFailed] = useState(false);
  const [reviewing, setReviewing] = useState(null);
  const [review, setReview] = useState(EMPTY_REVIEW);
  const [reviewWorking, setReviewWorking] = useState(false);
  const [reviewNotice, setReviewNotice] = useState(null);
  const [shown, setShown] = useState({});   // each listing's published reviews, read when asked: loading | ok | failed | gone
  const [appealing, setAppealing] = useState(null);   // FF-27-R011: the review whose appeal form is open
  const [appealText, setAppealText] = useState("");
  const [appealWorking, setAppealWorking] = useState(false);
  const [appealNotice, setAppealNotice] = useState(null);
  const loaded = useRef(false);          // the page shows only after the search has answered once
  const reviewsLoaded = useRef(false);   // the review parts show only after the author's list has answered once
  const latest = useRef(0);              // only the newest search may fill the list
  const tried = useRef({ wanted: NO_FILTERS, after: null });   // what "Try again" asks for: the search that failed
  const reviewBusy = useRef(false);
  const appealBusy = useRef(false);
  const { capture, requestConfig } = useOperationalContext(() => {
    setAnswer(null); setAvailable(false); loaded.current = false; reviewsLoaded.current = false; setReviewsOn(false);
    setMine(null); reviewBusy.current = false; setReviewWorking(false); setShown({});
    appealBusy.current = false; setAppealWorking(false); setAppealing(null);
  });

  const search = useCallback(async (wanted, after = null) => {
    const ticket = latest.current + 1;
    latest.current = ticket;
    tried.current = { wanted, after };
    const current = capture();
    const params = { limit: PAGE_SIZE };
    if (wanted.category) params.category = wanted.category;
    if (wanted.state.trim()) params.state = wanted.state.trim();
    if (after) params.after = after;
    setMore(Boolean(after));
    try {
      const { data } = await api.get(SEARCH, { ...requestConfig, params });
      if (!current() || ticket !== latest.current) return;
      if (!Array.isArray(data?.items)) { if (loaded.current) setFailed(true); return; }   // not this route's answer
      loaded.current = true;
      setAvailable(true); setFailed(false); setNotice(null); setApplied(wanted);
      setAnswer((before) => ({
        items: after && before ? [...before.items, ...data.items] : data.items,
        ordering: data.ordering,
        next: typeof data.next === "string" && data.next ? data.next : null,
      }));
      setNames((before) => ({ ...before, ...Object.fromEntries(data.items.map((item) => [item.listing_id, item.display_name])) }));
    } catch (error) {
      if (!current() || ticket !== latest.current) return;
      if (!loaded.current) return;   // a failed first search says nothing about the switch
      if (switchedOff(error)) { loaded.current = false; setAvailable(false); return; }
      // A refusal of these filters: "Try again" would only repeat them, so it goes, and the server's words show.
      if (error?.response?.status === 422) { setFailed(false); setNotice(refusal(error, "Check the filters and search again.")); return; }
      setNotice(null);   // an earlier refusal's words do not belong beside a search that failed
      setFailed(true);
    } finally {
      if (current() && ticket === latest.current) setMore(false);
    }
  }, [capture, requestConfig]);
  useEffect(() => { search(NO_FILTERS); }, [search]);

  // Answers true when the writer's list was read and false when it wasn't (nothing once the page has gone).
  const loadMine = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(MY_REVIEWS, requestConfig);
      if (!current()) return undefined;
      if (!Array.isArray(data?.items)) { if (reviewsLoaded.current) setMineFailed(true); return false; }
      reviewsLoaded.current = true;
      setReviewsOn(true); setMine(data.items); setMineFailed(false);
      return true;
    } catch (error) {
      if (!current()) return undefined;
      if (!reviewsLoaded.current) return false;   // reviews switched off, or no answer: no review part
      if (switchedOff(error)) { reviewsLoaded.current = false; setReviewsOn(false); setReviewing(null); return false; }
      setMineFailed(true);
      return false;
    }
  }, [capture, requestConfig]);
  useEffect(() => { if (available) loadMine(); }, [available, loadMine]);

  const apply = (event) => {
    event.preventDefault();
    search(filters);
  };

  const readShown = async (id) => {
    if (shown[id]?.state === "loading") return;
    const current = capture();
    setShown((before) => ({ ...before, [id]: { state: "loading" } }));
    try {
      const { data } = await api.get(`${SEARCH}/${encodeURIComponent(id)}/reviews`, requestConfig);
      if (!current()) return;
      const next = Array.isArray(data?.items) ? { state: "ok", items: data.items.filter(publishedShape) } : { state: "failed" };
      setShown((before) => ({ ...before, [id]: next }));
    } catch (error) {
      if (!current()) return;
      if (switchedOff(error)) { reviewsLoaded.current = false; setReviewsOn(false); setReviewing(null); return; }
      // "Listing not found": search no longer shows it (withdrawn, restricted or off the plan since this page read).
      const gone = error?.response?.status === 404;
      setShown((before) => ({ ...before, [id]: { state: gone ? "gone" : "failed" } }));
    }
  };

  const openReview = (id) => { if (reviewBusy.current) return; setReviewing(id); setReview(EMPTY_REVIEW); setReviewNotice(null); };
  const sendReview = async (event, id) => {
    event.preventDefault();
    if (reviewBusy.current || !review.rating) return;
    const current = capture();
    reviewBusy.current = true; setReviewWorking(true); setReviewNotice(null);
    try {
      await api.post(`${SEARCH}/${encodeURIComponent(id)}/reviews`, { rating: Number(review.rating), text: review.text.trim() || null }, requestConfig);
      if (!current()) return;
      setReviewing(null); setReview(EMPTY_REVIEW);
      toast.success("Review sent. It shows on the listing once a platform admin publishes it.");
      await loadMine();
    } catch (error) {
      if (!current()) return;
      if (switchedOff(error)) { reviewsLoaded.current = false; setReviewsOn(false); setReviewing(null); return; }
      setReviewNotice(refusal(error, "The review could not be saved. Try again."));
    } finally {
      if (current()) { reviewBusy.current = false; setReviewWorking(false); }
    }
  };

  // FF-27-R011: the writer's one written appeal of a review that wasn't published. A 409 or 404 (appealed already, or
  // the review changed) reads the writer's list again, which shows where it stands.
  const openAppeal = (id) => { if (appealBusy.current) return; setAppealing(id); setAppealText(""); setAppealNotice(null); };
  const sendAppeal = async (event, id) => {
    event.preventDefault();
    if (appealBusy.current || !appealText.trim()) return;
    const current = capture();
    appealBusy.current = true; setAppealWorking(true); setAppealNotice(null);
    try {
      await api.post(APPEALS_OF(id), { text: appealText.trim() }, requestConfig);
      if (!current()) return;
      setAppealing(null); setAppealText("");
      toast.success("Appeal sent. A platform admin who didn't make the first decision decides it.");
      await loadMine();
    } catch (error) {
      if (!current()) return;
      if (switchedOff(error)) { reviewsLoaded.current = false; setReviewsOn(false); setAppealing(null); return; }
      const status = error?.response?.status;
      const words = refusal(error, "The appeal could not be sent. Try again.");
      if (status === 409 || status === 404) {
        setAppealing(null);
        const read = await loadMine();
        if (read === undefined) return;
        setAppealNotice({ id, words: `${words} ${read ? "Your reviews were read again." : "Your reviews could not be read again, so what is shown may be out of date."}` });
        return;
      }
      setAppealNotice({ id, words });
    } finally {
      if (current()) { appealBusy.current = false; setAppealWorking(false); }
    }
  };

  if (!available || !answer) return null;
  const items = answer.items || [];
  const reviewed = new Set((mine || []).map((row) => row?.listing_id).filter(Boolean));
  const ordering = typeof answer.ordering?.explanation === "string" && answer.ordering.explanation.trim() ? answer.ordering.explanation : ORDERING_WORDS;
  const filtered = Boolean(applied.category || applied.state.trim());

  return (
    <div data-testid="provider-directory-page">
      <PageHeader
        eyebrow="Provider directory"
        title="Find a provider"
        subtitle="Vets, farriers and other providers who chose to list themselves. Each listing shows only what the provider made public, after a platform reviewer published it."
      />

      <Card hover={false} className="mb-6">
        <form onSubmit={apply} className="grid gap-3 sm:grid-cols-3 items-end" data-testid="directory-filters">
          <label className={SMALL}>Kind of provider
            <select className={FIELD} value={filters.category} onChange={(event) => setFilters((before) => ({ ...before, category: event.target.value }))}>
              <option value="">Any</option>
              {CATEGORIES.map((value) => <option key={value} value={value}>{CATEGORY_LABEL[value]}</option>)}
            </select>
          </label>
          <label className={SMALL}>State (two-letter code)
            <input className={FIELD} maxLength={2} value={filters.state} onChange={(event) => setFilters((before) => ({ ...before, state: event.target.value }))} />
          </label>
          <div>
            <button type="submit" className="btn-primary" data-testid="directory-search">Search</button>
          </div>
        </form>
        <p className={`${SMALL} mt-3`}>
          The state filter matches providers who list that state in a public service area. A provider who keeps their service
          area private does not appear when you filter by state.
        </p>
        {notice && <p className="text-sm text-equine-clay mt-3" role="status" data-testid="directory-notice">{notice}</p>}
      </Card>

      <p className={`${SMALL} mb-4`} data-testid="directory-ordering">{ordering}</p>
      {failed && (
        <p className="text-sm text-equine-clay mb-4" data-testid="directory-failed">
          The directory could not be searched. <button type="button" className="underline" onClick={() => search(tried.current.wanted, tried.current.after)}>Try again</button>
        </p>
      )}

      {/* The server cuts a page before it drops listings whose account is no longer current, so a page can be
          empty while more remain (core/provider_directory.py search()). */}
      {items.length === 0 ? (
        <Card hover={false} className="mb-6" data-testid="directory-empty">
          <p className={SMALL}>
            {answer.next ? "No listing on this page can be shown. Show more to keep looking."
              : filtered ? "No listings match these filters." : "No providers are listed yet."}
          </p>
        </Card>
      ) : (
        <ul className="space-y-4 mb-6" data-testid="directory-results">
          {items.map((item) => (
            <li key={item.listing_id} data-testid={`directory-result-${item.listing_id}`}>
              <Card hover={false}>
                <div className="flex items-center justify-between gap-3 flex-wrap">
                  <h2 className="font-display text-2xl text-equine-ink break-words">{valueWords(item.display_name)}</h2>
                  <span className={SMALL}>{CATEGORY_LABEL[item.category] || "Unknown"}</span>
                </div>
                <dl className="grid gap-1 mt-3">
                  {SHOWN.map((field) => (
                    <div key={field.name} className="text-sm break-words">
                      <dt className="inline text-equine-inkMuted">{field.label}: </dt>
                      <dd className="inline text-equine-ink" data-testid={`directory-result-${item.listing_id}-${field.name}`}>
                        {field.name === "website" ? <Website value={item.website} /> : sharedWords(item[field.name])}
                      </dd>
                    </div>
                  ))}
                  {/* FF-27-R004: availability is labelled unknown. The directory keeps no availability for any listing
                      (core/provider_directory.py public_view), so every result says so rather than leaving it out. */}
                  <div className="text-sm break-words">
                    <dt className="inline text-equine-inkMuted">Availability: </dt>
                    <dd className="inline text-equine-ink" data-testid={`directory-result-${item.listing_id}-availability`}>
                      Unknown. The directory does not record when a provider is available.
                    </dd>
                  </div>
                </dl>
                {reviewsOn && (
                  <PublishedReviews state={shown[item.listing_id]} onRead={() => readShown(item.listing_id)} id={item.listing_id} />
                )}
                {reviewsOn && reviewed.has(item.listing_id) && (
                  <p className={`${SMALL} mt-3`} data-testid={`directory-reviewed-${item.listing_id}`}>You've reviewed this provider.</p>
                )}
                {reviewsOn && !reviewed.has(item.listing_id) && reviewing !== item.listing_id && (
                  <button type="button" className="text-sm underline text-equine-inkMuted mt-3" disabled={reviewWorking}
                    onClick={() => openReview(item.listing_id)} data-testid={`directory-review-open-${item.listing_id}`}>
                    Leave a Review
                  </button>
                )}
                {reviewsOn && reviewing === item.listing_id && (
                  <form onSubmit={(event) => sendReview(event, item.listing_id)} className="grid gap-2 mt-3" data-testid={`directory-review-form-${item.listing_id}`}>
                    <p className={SMALL}>{REVIEW_RULES}</p>
                    <label className={SMALL}>Rating, 1 to 5
                      <select className={FIELD} value={review.rating} disabled={reviewWorking}
                        onChange={(event) => setReview((before) => ({ ...before, rating: event.target.value }))}>
                        <option value="">Choose</option>
                        {[1, 2, 3, 4, 5].map((value) => <option key={value} value={value}>{value}{value === 1 ? " (lowest)" : value === 5 ? " (highest)" : ""}</option>)}
                      </select>
                    </label>
                    <label className={SMALL}>What you want to say (optional)
                      <textarea className={FIELD} rows={3} maxLength={2000} disabled={reviewWorking} value={review.text}
                        onChange={(event) => setReview((before) => ({ ...before, text: event.target.value }))} />
                    </label>
                    {reviewNotice && <p className="text-sm text-equine-clay" role="status" data-testid="directory-review-notice">{reviewNotice}</p>}
                    <div className="flex gap-3 items-center">
                      <button type="submit" className="btn-primary" disabled={!review.rating || reviewWorking} data-testid={`directory-review-send-${item.listing_id}`}>
                        {reviewWorking ? "Sending..." : "Send Review"}
                      </button>
                      <button type="button" className="text-sm underline text-equine-inkMuted" disabled={reviewWorking} onClick={() => setReviewing(null)}>Cancel</button>
                    </div>
                  </form>
                )}
              </Card>
            </li>
          ))}
        </ul>
      )}
      {answer.next && (
        <button type="button" className="btn-secondary mb-8" disabled={more} onClick={() => search(applied, answer.next)} data-testid="directory-more">
          {more ? "Loading..." : "Show more"}
        </button>
      )}
      {!answer.next && items.length > 0 && <p className={`${SMALL} mb-8`} data-testid="directory-end">That is every listing that matches.</p>}

      {reviewsOn && (
        <Card hover={false} className="mb-10" data-testid="directory-my-reviews">
          <h2 className="font-display text-2xl text-equine-ink">Your Reviews</h2>
          <p className={`${SMALL} mt-1 mb-4`}>
            No ratings or averages are shown in search. Each review is held until a platform admin publishes it. If one
            isn't published, the reason shows here, and you can appeal that decision once.
          </p>
          {mineFailed && (
            <p className="text-sm text-equine-clay mb-3" data-testid="directory-my-reviews-failed">
              Your reviews could not be loaded. <button type="button" className="underline" onClick={loadMine}>Try again</button>
            </p>
          )}
          {mine && mine.length === 0 && <p className={SMALL} data-testid="directory-my-reviews-empty">You have not left a review.</p>}
          <ul className="space-y-3">
            {(mine || []).map((row) => {
              const [tone, words] = labelOf(REVIEW_STATUS, row.status);
              return (
                <li key={row.id} className="border border-equine-graphite/30 rounded-lg p-3" data-testid={`directory-my-review-${row.id}`}>
                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="text-sm text-equine-ink break-words">{names[row.listing_id] || "A provider listing"}</div>
                    <StatusPill tone={tone}>{words}</StatusPill>
                  </div>
                  <p className={`${SMALL} mt-1`}>Your rating: {row.rating} out of 5{row.created_at ? ` · ${fmtDate(row.created_at)}` : ""}</p>
                  <p className="text-sm text-equine-ink mt-1 break-words whitespace-pre-wrap">{row.text || "No written comment."}</p>
                  {row.status === "rejected" && typeof row.decision?.reason === "string" && row.decision.reason.trim() && (
                    <p className={`${SMALL} mt-1 break-words`} data-testid={`directory-my-review-reason-${row.id}`}>Why it wasn't published: {row.decision.reason}</p>
                  )}
                  {row.superseded_by && <p className={`${SMALL} mt-1`}>Superseded by your later review of this listing.</p>}
                  {appealShape(row.appeal) && <AppealStatus appeal={row.appeal} kind="review" testid={`directory-my-review-appeal-${row.id}`} />}
                  {row.appealable === true && appealing !== row.id && (
                    <button type="button" className="text-sm underline text-equine-inkMuted mt-2" disabled={appealWorking}
                      onClick={() => openAppeal(row.id)} data-testid={`directory-my-review-appeal-open-${row.id}`}>
                      Appeal Decision
                    </button>
                  )}
                  {row.appealable === true && appealing === row.id && (
                    <AppealForm rules={APPEAL_RULES.review} text={appealText} onText={setAppealText}
                      onSend={(event) => sendAppeal(event, row.id)} onCancel={() => { setAppealing(null); setAppealNotice(null); }}
                      working={appealWorking} sending={appealWorking}
                      notice={appealNotice?.id === row.id ? appealNotice.words : null} testid={`directory-my-review-appeal-form-${row.id}`} />
                  )}
                  {appealNotice?.id === row.id && appealing !== row.id && (
                    <p className="text-sm text-equine-clay mt-2" role="status" data-testid={`directory-my-review-appeal-notice-${row.id}`}>{appealNotice.words}</p>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      )}
    </div>
  );
}
