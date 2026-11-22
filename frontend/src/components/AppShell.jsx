import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import Sidebar from "./Sidebar";
import ProfileMenu from "./ProfileMenu";
import { AlertTriangle, Loader2, Menu, Search, X } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import NotificationsBell from "./NotificationsBell";
import { activeBarn, api, sessionIdentity, subscribeAuthorityChanges, tokens } from "../lib/api";
import { getRoleNavigation } from "../lib/roleNavigation";
import { isNativeShell } from "../lib/nativeShell";
import { attachEdgeSwipe } from "../lib/edgeSwipe";
import LoginRedirect from "./LoginRedirect";
import ConnectionBanner from "./ConnectionBanner";
import RiderBirthdatePrompt from "./RiderBirthdatePrompt";
import MissingAgesPrompt from "./MissingAgesPrompt";
import { Sheet, SheetClose, SheetContent, SheetTitle, SheetTrigger } from "./ui/sheet";

const MIN_SEARCH_LENGTH = 2;
const MAX_ENTITY_RESULTS = 6;
const DESKTOP_NAVIGATION_QUERY = "(min-width: 1024px)";

const normalize = (value) => String(value || "").toLowerCase();

// Observation carries no permission or credential values. Re-read the public
// authority contract; token presence matters even when clear leaves its version unchanged.
const searchAuthoritySnapshot = () => {
  try {
    const identity = sessionIdentity.get();
    return JSON.stringify([
      identity?.userId || null, identity?.barnId || null,
      activeBarn.get() || identity?.barnId || null,
      sessionIdentity.version(), sessionIdentity.credentialsCurrent(), Boolean(tokens.getAccess()),
    ]);
  } catch {
    return null;
  }
};

// FF-01-R004: results name the context they come from: the barn the person is working in.
const activeContextName = (user) => {
  try {
    const barns = Array.isArray(user?.barns) ? user.barns : [];
    const chosen = activeBarn.get();
    const current = barns.find((barn) => barn?.barn_id && barn.barn_id === chosen)
      || barns.find((barn) => barn?.active) || barns.find((barn) => barn?.home);
    return current?.name || user?.barn_name || null;
  } catch {
    return null;
  }
};

const recordMatches = (record, fields, query) =>
  fields.some((field) => normalize(record[field]).includes(query));

const searchSources = [
  {
    key: "horses",
    label: "Horse",
    endpoint: "/horses",
    fields: ["name", "barn_name", "breed", "discipline", "stall"],
    title: (h) => h.name || "Unnamed horse",
    subtitle: (h) => [h.breed, h.discipline, h.stall].filter(Boolean).join(" · ") || "Horse record",
    to: (h) => `/horses/${h.id}`,
  },
  {
    key: "owners",
    label: "Owner",
    endpoint: "/owners",
    fields: ["full_name", "email", "phone"],
    title: (o) => o.full_name || o.email || "Owner",
    subtitle: (o) => [o.email, o.phone].filter(Boolean).join(" · ") || "Owner record",
    to: () => "/owners",
  },
  {
    key: "riders",
    label: "Rider",
    endpoint: "/riders",
    fields: ["full_name", "skill_level", "goals", "emergency_contact"],
    title: (r) => r.full_name || "Rider",
    subtitle: (r) => [r.skill_level, r.goals].filter(Boolean).join(" · ") || "Rider record",
    to: () => "/riders",
  },
];

export default function AppShell() {
  const [open, setOpen] = useState(false);
  const [desktop, setDesktop] = useState(() => window.matchMedia?.(DESKTOP_NAVIGATION_QUERY).matches ?? true);
  const location = useLocation();
  useEffect(() => {
    const media = window.matchMedia?.(DESKTOP_NAVIGATION_QUERY);
    if (!media) return undefined;
    const update = () => {
      setDesktop(media.matches);
      if (media.matches) setOpen(false);
    };
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  useEffect(() => setOpen(false), [location.key]);
  const openRef = useRef(false);
  openRef.current = open && !desktop;
  // G4 (13 Oct 2026): swipe in from the left edge opens the drawer on a phone,
  // swipe left closes it. Touch events only, so the desktop is unaffected.
  useEffect(() => {
    if (desktop) return undefined;
    return attachEdgeSwipe(document, {
      isOpen: () => openRef.current,
      onOpen: () => setOpen(true),
      onClose: () => setOpen(false),
    });
  }, [desktop]);
  const [searchValue, setSearchValue] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchState, setSearchState] = useState({ query: "", generation: 0, loading: false, error: false, failedAll: false, records: [] });
  const searchGeneration = useRef(0);
  const { user, loading } = useAuth();
  const navigate = useNavigate();
  const searchBoxRef = useRef(null);
  const searchInputRef = useRef(null);
  // FF-01-R004: the query kept while a result is open, for the return to the page it was opened from.
  // It belongs to the person, barn and session it was typed under; any change to those drops it (A2).
  const searchReturn = useRef(null);
  const [authorityRevision, setAuthorityRevision] = useState(0);
  const authority = searchAuthoritySnapshot();
  const observedAuthority = useRef(authority);
  const observeAuthority = useRef(() => {});
  const homeBarn = user?.barn_id || user?.primary_barn_id || null;
  const authorizationKey = JSON.stringify([user?.id, homeBarn, user?.role, user?.platform_role, user?.role_status, loading]);
  const contextKey = JSON.stringify([authorizationKey, authority]);
  const currentContext = useRef(contextKey);
  currentContext.current = contextKey;
  const confirmed = authority ? JSON.parse(authority) : [];
  const canSearchEntities = Boolean(user?.id) && loading === false
    && confirmed[0] === user.id && confirmed[1] === homeBarn
    && Number.isInteger(confirmed[3]) && confirmed[4] === true && confirmed[5] === true;

  useLayoutEffect(() => {
    const observe = (next = searchAuthoritySnapshot(), synchronous = true) => {
      if (next === observedAuthority.current) return;
      observedAuthority.current = next;
      // Fence even A -> B -> A inside one event, before React schedules a render.
      searchGeneration.current += 1;
      searchReturn.current = null;
      const update = () => setAuthorityRevision(value => value + 1);
      if (synchronous && searchBoxRef.current?.querySelector("#global-search-results")) flushSync(update);
      else update();
    };
    observeAuthority.current = observe;
    const unsubscribe = subscribeAuthorityChanges(() => observe());
    // Registration does not deliver a snapshot; close the render/subscription race.
    observe(undefined, false);
    return () => { observeAuthority.current = () => {}; unsubscribe(); };
  }, []);

  // Recompute on every render so same-object authorization changes are visible.
  const navQuery = normalize(searchValue.trim());
  const navResults = navQuery.length < MIN_SEARCH_LENGTH ? [] : getRoleNavigation(user)
    .flatMap((section) => section.items || [])
    .filter((item) => normalize(item.label).includes(navQuery))
    .slice(0, 4)
    .map((item) => ({
      key: `nav-${item.to}-${item.label}`,
      label: "Page",
      title: item.label,
      subtitle: "Open workspace page",
      to: item.to,
    }));

  useEffect(() => {
    const query = normalize(searchValue.trim());
    const generation = ++searchGeneration.current;
    if (query.length < MIN_SEARCH_LENGTH || !canSearchEntities) {
      const refused = query.length >= MIN_SEARCH_LENGTH;
      setSearchState({ query, generation, contextKey, loading: false, error: refused, failedAll: refused, records: [] });
      return undefined;
    }

    let alive = true;
    const current = () => {
      if (!alive || generation !== searchGeneration.current || contextKey !== currentContext.current) return false;
      const next = searchAuthoritySnapshot();
      if (authority === next) return true;
      // A storage/read failure may be discovered without an observer signal.
      observeAuthority.current(next);
      return false;
    };
    setSearchState({ query, generation, contextKey, loading: true, error: false, failedAll: false, records: [] });

    const timer = window.setTimeout(async () => {
      if (!current()) return;
      const settled = await Promise.allSettled(
        searchSources.map(async (source) => {
          const response = await api.get(source.endpoint);
          // A malformed collection cannot establish that there are no matches.
          if (!Array.isArray(response.data)) throw new Error("Search collection unavailable");
          return response.data
            .filter((record) => recordMatches(record, source.fields, query))
            .slice(0, MAX_ENTITY_RESULTS)
            .map((record) => ({
              key: `${source.key}-${record.id || source.title(record)}`,
              label: source.label,
              title: source.title(record),
              subtitle: source.subtitle(record),
              to: source.to(record),
              generation,
              contextKey,
              authority,
            }));
        }),
      );

      if (!current()) return;

      const availableRecords = settled
        .filter((result) => result.status === "fulfilled")
        .flatMap((result) => result.value);
      const hasFailure = settled.some((result) => result.status === "rejected");
      setSearchState({
        query,
        generation,
        contextKey,
        loading: false,
        error: hasFailure,
        // AC004: with no record source answering, the search failed; it never reads as "no matches".
        failedAll: settled.every((result) => result.status === "rejected"),
        records: availableRecords.slice(0, MAX_ENTITY_RESULTS),
      });
    }, 180);

    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [searchValue, contextKey, authority, authorityRevision, canSearchEntities]);

  const searchQuery = searchValue.trim();
  const showSearchPanel = searchOpen && searchQuery.length >= MIN_SEARCH_LENGTH;
  const currentSearchState = searchState.query === normalize(searchQuery)
    && searchState.generation === searchGeneration.current && searchState.contextKey === contextKey
    ? searchState : { loading: canSearchEntities, error: !canSearchEntities, failedAll: !canSearchEntities, records: [] };
  const combinedResults = [...navResults, ...currentSearchState.records];
  const contextName = activeContextName(user);

  const changeSearch = (value) => {
    // Invalidate before effects run, including A -> B -> A and same-query reopen.
    const generation = ++searchGeneration.current;
    const query = normalize(value.trim());
    const refused = query.length >= MIN_SEARCH_LENGTH && !canSearchEntities;
    setSearchState({ query, generation, contextKey, loading: query.length >= MIN_SEARCH_LENGTH && canSearchEntities,
      error: refused, failedAll: refused, records: [] });
    setSearchValue(value);
  };

  const closeSearch = () => {
    setSearchOpen(false);
    changeSearch("");
  };

  const goTo = (result) => {
    if (result.generation !== undefined) {
      if (result.generation !== searchGeneration.current || result.contextKey !== currentContext.current) return;
      const next = searchAuthoritySnapshot();
      if (result.authority !== next) { observeAuthority.current(next); return; }
    }
    // Keep the query for the return to this exact history entry, under this person, barn and session only.
    searchReturn.current = { key: location.key, query: searchValue, contextKey: currentContext.current, authority: searchAuthoritySnapshot() };
    navigate(result.to);
    closeSearch();
  };

  // FF-01-R004 (AC004): back on the page a result was opened from, the query and its results return.
  // A different person, barn or session in between finds the search empty (A2).
  useEffect(() => {
    const kept = searchReturn.current;
    if (!kept || kept.key !== location.key) return;
    searchReturn.current = null;
    if (kept.contextKey !== currentContext.current || kept.authority !== searchAuthoritySnapshot()) return;
    changeSearch(kept.query);
    setSearchOpen(true);
    searchInputRef.current?.focus();
    // Runs only when the history entry changes; the kept record carries everything else it compares.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.key]);

  const handleSearchKeyDown = (event) => {
    if (event.key === "Escape") {
      closeSearch();
      return;
    }
    if (event.key === "Enter" && combinedResults[0]?.to) {
      event.preventDefault();
      goTo(combinedResults[0]);
    }
  };

  if (!user) return <LoginRedirect />;

  return (
    <Sheet open={open && !desktop} onOpenChange={setOpen}>
    <div className="flex h-screen bg-equine-black text-equine-ivory">
      {desktop ? <Sidebar /> : (
        <SheetContent side="left" showCloseButton={false} aria-describedby={undefined}
          className="flex flex-col gap-0 w-[290px] max-w-[calc(100vw-1rem)] p-0 bg-equine-navy text-equine-lavender">
          <div className="flex shrink-0 items-center justify-between gap-2 px-3 pt-2">
            <SheetTitle className="text-equine-lavender">Navigation</SheetTitle>
            <SheetClose asChild>
              <button type="button" aria-label="Close menu"
                className="size-11 shrink-0 flex items-center justify-center rounded-lg hover:bg-white/[0.04] focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-lavender">
                <X aria-hidden="true" />
              </button>
            </SheetClose>
          </div>
          <div className="flex-1 min-h-0"><Sidebar onNavigate={() => setOpen(false)} /></div>
        </SheetContent>
      )}

      <div className="flex-1 flex flex-col min-w-0">
        <header className="glass sticky top-0 z-20 px-5 lg:px-10 py-4 flex items-center gap-2 sm:gap-4" style={{ paddingTop: "max(1rem, env(safe-area-inset-top))" }}>
          {!desktop && <SheetTrigger asChild><button
            type="button"
            className="size-11 shrink-0 flex items-center justify-center -ml-2 rounded-lg hover:bg-equine-soft"
            data-testid="mobile-menu-btn"
            aria-label="Open menu"
          >
            <Menu strokeWidth={1.5} />
          </button></SheetTrigger>}
          <div className="relative flex items-center gap-3 flex-1 min-w-0 max-w-xl" ref={searchBoxRef}>
            <Search strokeWidth={1.5} className="w-4 h-4 text-equine-inkMuted" />
            <input
              ref={searchInputRef}
              value={searchValue}
              onChange={(event) => {
                changeSearch(event.target.value);
                setSearchOpen(true);
              }}
              onFocus={() => setSearchOpen(true)}
              onKeyDown={handleSearchKeyDown}
              placeholder="Search pages, horses, owners, riders…"
              data-testid="global-search"
              role="combobox"
              aria-expanded={showSearchPanel}
              aria-controls="global-search-results"
              className="bg-transparent border-none outline-none text-[14px] text-equine-ivory placeholder:text-equine-inkMuted flex-1 min-w-0 px-0 py-1"
            />
            {showSearchPanel && (
              <div
                id="global-search-results"
                data-testid="global-search-results"
                className="absolute left-0 right-0 top-full mt-3 rounded-lg border border-equine-graphite/70 bg-equine-black/95 shadow-2xl overflow-hidden z-50"
              >
                {contextName && (
                  <div data-testid="global-search-context" className="px-4 pt-3 text-[12px] text-equine-inkMuted">
                    Searching in {contextName}
                  </div>
                )}
                {currentSearchState.error && (
                  <div data-testid="global-search-unavailable" role="status" className="flex items-start gap-2 px-4 py-3 text-[13px] text-equine-clay">
                    <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
                    <span>{currentSearchState.failedAll
                      ? "Could not search horses, owners or riders. Try again."
                      : "Some records could not be searched. Try again for missing records."}</span>
                  </div>
                )}
                {currentSearchState.loading && combinedResults.length === 0 ? (
                  <div data-testid="global-search-loading" className="flex items-center gap-2 px-4 py-3 text-[13px] text-equine-inkMuted">
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    Searching…
                  </div>
                ) : combinedResults.length === 0 ? (!currentSearchState.error && (
                  <div data-testid="global-search-empty" className="px-4 py-3 text-[13px] text-equine-inkMuted">
                    No matches for “{searchQuery}”.
                  </div>
                )) : (
                  <div role="listbox" className="py-1">
                    {combinedResults.map((result) => (
                      <button
                        key={result.key}
                        type="button"
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => goTo(result)}
                        data-testid={`global-search-result-${result.label.toLowerCase()}`}
                        className="w-full text-left px-4 py-3 hover:bg-equine-soft/70 focus:bg-equine-soft/70 focus:outline-none"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0">
                            <div className="text-[14px] text-equine-ivory truncate">{result.title}</div>
                            <div className="text-[12px] text-equine-inkMuted truncate">{result.subtitle}</div>
                          </div>
                          <span className="pill bg-equine-soft text-equine-inkMuted border-equine-graphite/50 shrink-0">
                            {result.label}
                          </span>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
          {/* An owner who must pay first (PaymentGate) has no product reads: no bell, no ages prompt. */}
          {!user?.payment_required && <NotificationsBell />}
          {!desktop && <ProfileMenu compact />}
        </header>

        <MembershipBanners user={user} />
        {!user?.birthdate_required && <RiderBirthdatePrompt />}
        {!user?.payment_required && <MissingAgesPrompt />}
        <ConnectionBanner />

        <main className="flex-1 overflow-y-auto scrollbar-luxe px-5 lg:px-10 py-8 animate-fade-in">
          <Outlet />
        </main>
      </div>
    </div>
    </Sheet>
  );
}

function MembershipBanners({ user }) {
  const banners = [];
  if (user?.role_status === "pending_review") {
    const isTrainer = user?.role === "trainer";
    banners.push({
      key: "pending",
      testId: "pending-review-banner",
      title: "Your account is awaiting verification.",
      body: isTrainer
        ? "Complete your trainer intake while EquineSync reviews your profile. Approved assigned-work context unlocks after review and workspace connection."
        : "This account is waiting for review before it can use the workspace. You can finish setting it up in the meantime.",
    });
  } else if (user?.role_status === "rejected") {
    banners.push({
      key: "rejected",
      testId: "rejected-banner",
      title: "Application not approved.",
      body: user?.review_rejection_reason
        ? `Reason from our team: "${user.review_rejection_reason}". Please contact support if you'd like to discuss.`
        : "We weren't able to approve your professional account this time. Please contact support if you'd like to discuss.",
    });
  }

  // Trial countdown — only on trialing status (paid tier signup, no card yet).
  if (user?.subscription_status === "trialing" && user?.trial_expires_at) {
    const ms = new Date(user.trial_expires_at).getTime() - Date.now();
    const daysLeft = Math.max(0, Math.ceil(ms / (1000 * 60 * 60 * 24)));
    banners.push({
      key: "trial",
      testId: "trial-banner",
      title:
        daysLeft > 1
          ? `${daysLeft} days left on your free trial.`
          : daysLeft === 1
          ? "1 day left on your free trial."
          : "Your free trial has ended.",
      body: (
        <>
          {daysLeft > 0
            ? "Enjoying EquineSync? Add a payment method anytime to keep your access."
            : "Activate your membership to keep your tools and connections."}{" "}
          {/* FD-2026-09-11-03: inside the native shell the membership page sells
              through store billing, so the banner leads there. */}
          <a href={isNativeShell() ? "/billing/subscription" : "/dashboard?upgrade=1"} className="underline text-white" data-testid="trial-banner-upgrade">
            Activate membership
          </a>
        </>
      ),
    });
  }

  if (user?.subscription_status === "cancelled") {
    banners.push({
      key: "cancelled",
      testId: "cancelled-banner",
      title: "Your membership is cancelled.",
      body: (
        <>
          You&apos;re back on the Free tier. You can resume your paid plan anytime.{" "}
          <a href={isNativeShell() ? "/billing/subscription" : "/dashboard?upgrade=1"} className="underline text-white" data-testid="cancelled-banner-resume">Resume membership</a>
        </>
      ),
    });
  }

  // G1 (second slice) — the dunning-engine banner. `dunning_status` comes
  // from /auth/me (core/dunning.py's dunning_status_for), same additive
  // pattern as facility_status above. Resolving nonpayment is a barn
  // owner/manager/staff concern, not a horse owner's, and a horse_owner's
  // own access is never actually restricted at any stage (the founder's
  // continuity carve-out enforced server-side in core/dunning.py) — so
  // this banner is skipped entirely for that role rather than shown with
  // language that wouldn't apply to them.
  const dunningStage = user?.dunning_status?.stage;
  if (dunningStage && dunningStage !== "none" && user?.role !== "horse_owner") {
    const DUNNING_COPY = {
      warning: {
        title: "Your subscription payment is past due.",
        body: "Update your payment method to avoid a $50 reinstatement fee and, eventually, restricted access.",
      },
      final_notice: {
        title: "Final notice: payment still past due.",
        body: "A $50 reinstatement fee will be assessed soon, and access will be restricted if this isn't resolved.",
      },
      suspended: {
        title: "A $50 reinstatement fee has been assessed.",
        body: "Your account will move to restricted access soon unless the balance and fee are paid.",
      },
      restricted: {
        title: "Access is currently restricted for nonpayment.",
        body: "Horse owners on this account keep full access to their own horses' records throughout. Everyone else regains full access once the balance is paid.",
      },
    };
    // FF-35-R006: `read_only` is present only while the read-only switch is on, and then a barn is
    // read-only from day 14 instead of being blocked at day 60, so the copy speaks of read-only access.
    const readOnlyMode = typeof user?.dunning_status?.read_only === "boolean";
    const feeAssessed = dunningStage === "suspended" || dunningStage === "restricted";
    const fee = feeAssessed
      ? "A $50 reinstatement fee has been assessed. "
      : "Paying before 45 days past due avoids a $50 reinstatement fee. ";
    const READ_ONLY_COPY = user?.dunning_status?.read_only
      ? {
        title: "This barn is read-only until the subscription payment is made.",
        body: `${fee}You can still view and export records; adding or changing them resumes once the balance is paid. Horse owners keep full access to their own horses' records.`,
      }
      : {
        title: "Your subscription payment is past due.",
        body: `${fee}At 14 days past due the barn becomes read-only: records can still be viewed and exported, but not added or changed.`,
      };
    const copy = readOnlyMode ? READ_ONLY_COPY : DUNNING_COPY[dunningStage];
    if (copy) {
      banners.push({
        key: "dunning",
        testId: "dunning-banner",
        title: copy.title,
        body: (
          <>
            {copy.body}{" "}
            <a href="/billing/subscription" className="underline text-white" data-testid="dunning-banner-resolve">
              Resolve billing
            </a>
          </>
        ),
      });
    }
  }

  if (!banners.length) return null;
  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2 space-y-2">
      {banners.map((b) => (
        <div
          key={b.key}
          className="bg-brand-slate border-l-4 border-brand-lilac p-4 flex items-start gap-3 text-equine-lavender text-sm tracking-wide rounded-r-md"
          data-testid={b.testId}
        >
          <span className="inline-block mt-0.5 w-2 h-2 rounded-full bg-brand-lilac" />
          <div>
            <div className="font-medium text-white mb-0.5">{b.title}</div>
            <div className="text-equine-lavender text-[13px]">{b.body}</div>
          </div>
        </div>
      ))}
    </div>
  );
}
