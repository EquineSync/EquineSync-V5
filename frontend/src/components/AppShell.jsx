import React, { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import Sidebar from "./Sidebar";
import { ESTIMATE_REVIEWS_ITEM, useSidebarNavigation } from "./useSidebarNavigation";
import ProfileMenu from "./ProfileMenu";
import { AlertTriangle, Loader2, Menu, Search, X } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import NotificationsBell from "./NotificationsBell";
import { activeBarn, api, sessionIdentity, subscribeAuthorityChanges, tokens } from "../lib/api";
import { getRoleNavigation } from "../lib/roleNavigation";
import { activeNavigationItem, mobileNavigationShortcuts } from "../lib/navigationItems";
import { isNativeShell } from "../lib/nativeShell";
import { applyLook, clearLook, lookFor, LookContext } from "../lib/looks";
import { attachEdgeSwipe } from "../lib/edgeSwipe";
import { keepSearchForReturn, noteSearchLocation, recheckSearchForReturn, takeSearchForReturn } from "../lib/searchReturn";
import { ROLE_GROUPS, STAFF_ROLES, canAccessRole } from "../lib/permissions";
import { barnTime } from "../lib/barnTime";
import { groupName } from "../lib/groupLessonNames";
import { OPERATIONAL_MESSAGING_ROLES, PARTICIPANT_MESSAGING_ROLES } from "../lib/participantInbox";
import LoginRedirect from "./LoginRedirect";
import ConnectionBanner from "./ConnectionBanner";
import PageBoundary from "./PageBoundary";
import RiderBirthdatePrompt from "./RiderBirthdatePrompt";
import MissingAgesPrompt from "./MissingAgesPrompt";
import GuardianTermsPrompt from "./GuardianTermsPrompt";
import GuardianJoinAsks from "./GuardianJoinAsks";
import LookFirstChoice, { holdsLookChoice } from "./LookFirstChoice";
import { Sheet, SheetClose, SheetContent, SheetTitle, SheetTrigger } from "./ui/sheet";
import { AssistantDock, AssistantProvider } from "./assistant";

const MIN_SEARCH_LENGTH = 2;
// FF-01-R004 (lead, 22 Nov 2026, RQ4): 3 per category and 8 records in all, so one category never hides the rest.
const MAX_PER_CATEGORY = 3;
const MAX_RECORD_RESULTS = 8;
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

const recordMatches = (record, source, query) =>
  source.values(record).some((value) => normalize(value).includes(query));

// A malformed answer cannot establish that there are no matches: each parser throws on the wrong shape, a list
// included whose rows are not all records.
const isRecord = (row) => Boolean(row) && typeof row === "object" && !Array.isArray(row);
const listOf = (data) => {
  if (!Array.isArray(data) || !data.every(isRecord)) throw new Error("Search collection unavailable");
  return data;
};
const listUnder = (data, key) => {
  if (!isRecord(data)) throw new Error("Search collection unavailable");
  return listOf(data[key]);
};
const joined = (...parts) => parts.filter(Boolean).join(" · ");

// FF-01-R004 (lead, 22 Nov 2026, RQ5): a role searches a source only where it can open the result's page, and only
// where the source's read serves that role. Each `roles` is the page's route permit (App.js) narrowed to the read's
// own gate, so a category that doesn't apply is absent, never "could not be searched".
const BARN_STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
const FAMILY = ["horse_owner", "parent", "rider"];
const MESSAGING_ROLES = [...OPERATIONAL_MESSAGING_ROLES, ...PARTICIPANT_MESSAGING_ROLES];
// The requirement's order, and how a failure names each category.
const CATEGORIES = [
  { key: "horses", noun: "horses" },
  { key: "people", noun: "people" },
  { key: "work", noun: "work" },
  { key: "documents", noun: "documents" },
];

const searchSources = [
  {
    key: "horses",
    category: "horses",
    label: "Horse",
    endpoint: "/horses",
    roles: BARN_STAFF,   // /horses/:id (App.js horseDirectory)
    rows: listOf,
    values: (h) => [h.name, h.barn_name, h.breed, h.discipline, h.stall],
    title: (h) => h.name || "Unnamed horse",
    subtitle: (h) => joined(h.breed, h.discipline, h.stall) || "Horse record",
    to: (h) => `/horses/${h.id}`,
  },
  {
    key: "owners",
    category: "people",
    label: "Owner",
    endpoint: "/owners",
    roles: ["admin", "barn_owner", "barn_manager"],   // /owners (App.js ownerDirectory)
    rows: listOf,
    values: (o) => [o.full_name, o.email, o.phone],
    title: (o) => o.full_name || o.email || "Owner",
    subtitle: (o) => joined(o.email, o.phone) || "Owner record",
    to: () => "/owners",
  },
  {
    key: "riders",
    category: "people",
    label: "Rider",
    endpoint: "/riders",
    roles: ["admin", "barn_owner"],   // /riders (App.js facilityDirectory)
    rows: listOf,
    values: (r) => [r.full_name, r.skill_level, r.goals, r.emergency_contact],
    title: (r) => r.full_name || "Rider",
    subtitle: (r) => joined(r.skill_level, r.goals) || "Rider record",
    to: () => "/riders",
  },
  {
    // The barn's day of work (FD-27 fenced on the server), by title.
    key: "tasks",
    category: "work",
    label: "Work",
    endpoint: "/tasks/today",
    roles: BARN_STAFF,   // /today (App.js barnOperations); the read is barn staff only
    rows: (data) => {
      if (!isRecord(data) || !isRecord(data.groups)) throw new Error("Search collection unavailable");
      return Object.values(data.groups).flatMap(listOf);
    },
    values: (t) => [t.title],
    title: (t) => t.title || "Task",
    // No time here: the page it opens shows the barn's own times, and a time from this browser's clock may be wrong.
    subtitle: (t) => t.category || "Today's work",
    to: () => "/today",
  },
  {
    // The family's own lessons, in the family projection (core/own_lessons.FAMILY_LESSON_FIELDS).
    key: "lessons",
    category: "work",
    label: "Lesson",
    endpoint: "/my-lessons",
    roles: FAMILY,   // /my-lessons; the read serves these roles only
    // The read is every lesson, oldest first: coming scheduled lessons go first, soonest first, then the rest,
    // newest first. The time is the barn's, with its zone, and the status is said, as My Lessons shows them.
    rows: (data) => {
      const lessons = listUnder(data, "lessons").map((lesson) => ({ ...lesson, barn_timezone: data.barn_timezone }));
      const today = new Date().toISOString().slice(0, 10);
      const at = (l) => Date.parse(l.start_time) || 0;
      const coming = (l) => l.status === "scheduled" && (typeof l.start_time === "string"
        && (/^\d{4}-\d{2}-\d{2}$/.test(l.start_time.trim()) ? l.start_time.trim() >= today : at(l) >= Date.now()));
      return [...lessons.filter(coming).sort((a, b) => at(a) - at(b)), ...lessons.filter((l) => !coming(l)).sort((a, b) => at(b) - at(a))];
    },
    // A group lesson names its trainer only as "First L." (lib/groupLessonNames), so only that is matched.
    values: (l) => [l.group === true ? groupName(l.trainer_name, "Trainer") : l.trainer_name, l.horse_name, l.location_name],
    title: (l) => (l.group === true ? `Group lesson with ${groupName(l.trainer_name, "Trainer")}`
      : l.trainer_name ? `Lesson with ${l.trainer_name}` : "Lesson"),
    subtitle: (l) => joined(barnTime(l.start_time, l.barn_timezone), l.status, l.horse_name),
    to: () => "/my-lessons",
  },
  {
    // An owner's coming vet, farrier and rehab visits for their own horses.
    key: "upcoming",
    category: "work",
    label: "Visit",
    endpoint: "/owner/upcoming",
    roles: ["horse_owner"],   // /owner-portal; the read is horse owners only
    rows: listOf,
    values: (v) => [v.title, v.horse_name],
    title: (v) => v.title || "Visit",
    subtitle: (v) => v.horse_name || "Upcoming visit",
    to: () => "/owner-portal",
  },
  {
    // Health documents, by type and horse (health-fenced on the server).
    key: "healthDocuments",
    category: "documents",
    label: "Document",
    endpoint: "/feature-modules/health-documents",
    roles: STAFF_ROLES,   // /documents (care roles) narrowed to the read: health:read and barn staff
    rows: (data) => listUnder(data, "records"),
    values: (d) => [d?.data?.document_type, d?.data?.horse_name],
    title: (d) => d?.data?.document_type || "Health document",
    subtitle: (d) => d?.data?.horse_name || "Health document",
    to: () => "/documents",
  },
  {
    key: "forms",
    category: "documents",
    label: "Document",
    endpoint: "/feature-modules/forms-signatures",
    roles: ROLE_GROUPS.documents,   // /forms-signatures; the read is barn staff with document_forms:read
    rows: (data) => listUnder(data, "records"),
    values: (f) => [f?.data?.form_name],
    title: (f) => f?.data?.form_name || "Form",
    subtitle: (f) => f?.data?.status || "Form",
    to: () => "/forms-signatures",
  },
  {
    key: "signatureRequests",
    category: "documents",
    label: "Document",
    endpoint: "/document-signatures/requests",
    roles: ["admin", "barn_owner", "barn_manager"],   // /forms-signatures; the read is the document managers'
    rows: (data) => listUnder(data, "requests"),
    values: (s) => [s.display_name, s.document_type],
    title: (s) => s.display_name || "Signature request",
    subtitle: (s) => joined(s.document_type, s.status) || "Signature request",
    to: () => "/forms-signatures",
  },
  {
    // RQ2: the active barn's own rows only. With barn contexts off the read is the active barn's alone; with them
    // on, rows from other barns, rows with no barn, and the withheld count are all left out.
    key: "familyDocuments",
    category: "documents",
    label: "Document",
    endpoint: "/owner-portal/documents",
    roles: FAMILY,   // /owner-documents; the read serves these roles only
    // Lead, 23:25Z: with contexts off the read is already the active barn's (document_signatures.py filters on
    // resolve_barn_id), so its rows, which carry no barn, are kept; a row naming another barn never is.
    rows: (data, { barnId }) => {
      const documents = listUnder(data, "documents");
      return data.contexts === true
        ? documents.filter((doc) => Boolean(barnId) && doc.barn_id === barnId)
        : documents.filter((doc) => !doc.barn_id || doc.barn_id === barnId);
    },
    values: (d) => [d.display_name, d.document_type],
    title: (d) => d.display_name || "Document",
    subtitle: (d) => joined(d.document_type, d.status) || "Document",
    to: () => "/owner-documents",
  },
];

// An owner who must pay first (PaymentGate) can open none of these pages, so none is searched.
const sourcesFor = (user) => (user?.payment_required ? [] : searchSources.filter((source) => source.roles.includes(user?.role)));
const canOpenMessages = (user) => !user?.payment_required && MESSAGING_ROLES.includes(user?.role);
const categoryNouns = (sources) => {
  const nouns = CATEGORIES.filter((category) => sources.some((source) => source.category === category.key)).map((c) => c.noun);
  return nouns.length > 1 ? `${nouns.slice(0, -1).join(", ")} or ${nouns[nouns.length - 1]}` : nouns[0] || "";
};

export default function AppShell() {
  const account = useAuth().user;
  const [trying, setTrying] = useState(null);   // the look picked in LookFirstChoice, until the account answers with one
  useEffect(() => setTrying(null), [account?.app_look]);
  const look = trying || lookFor(account);
  // Before paint, so a page never draws in another look first. It goes with the shell, so sign-in keeps its own colours.
  useLayoutEffect(() => { applyLook(look); return clearLook; }, [look]);
  const [open, setOpen] = useState(false);
  const [drawerFromMore, setDrawerFromMore] = useState(false);
  const moreRef = useRef(null);
  const menuId = useId();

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
      onOpen: () => {
        if (document.querySelector('[role="dialog"][data-state="open"]')) return;   // the menu would cover an open dialog
        setDrawerFromMore(false); setOpen(true);
      },
      onClose: () => setOpen(false),
    });
  }, [desktop]);
  const [searchValue, setSearchValue] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchState, setSearchState] = useState({ query: "", generation: 0, loading: false, error: false, failedAll: false, records: [] });
  const searchGeneration = useRef(0);
  // The authority the current query was typed (or restored) under: a query is kept for the return only under it.
  const queryAuthority = useRef(null);
  const { user, loading } = useAuth();
  const mobileNavigation = useSidebarNavigation(desktop ? null : user, location.pathname);
  const navigate = useNavigate();
  const searchBoxRef = useRef(null);
  const searchInputRef = useRef(null);
  const [authorityRevision, setAuthorityRevision] = useState(0);
  const authority = searchAuthoritySnapshot();
  const observedAuthority = useRef(authority);
  const observeAuthority = useRef(() => {});
  const homeBarn = user?.barn_id || user?.primary_barn_id || null;
  // payment_required too: paying (or a lapse) changes what may be searched, so it fences answers like a role change.
  const authorizationKey = JSON.stringify([user?.id, homeBarn, user?.role, user?.platform_role, user?.role_status,
    Boolean(user?.payment_required), loading]);
  const contextKey = JSON.stringify([authorizationKey, authority]);
  const currentContext = useRef(contextKey);
  currentContext.current = contextKey;
  const confirmed = authority ? JSON.parse(authority) : [];
  const canSearchEntities = Boolean(user?.id) && loading === false
    && confirmed[0] === user.id && confirmed[1] === homeBarn
    && Number.isInteger(confirmed[3]) && confirmed[4] === true && confirmed[5] === true;
  const role = user?.role;
  const paymentRequired = Boolean(user?.payment_required);
  const roleSources = sourcesFor({ role, payment_required: paymentRequired });
  const hasSources = roleSources.length > 0;

  useLayoutEffect(() => {
    const observe = (next = searchAuthoritySnapshot(), synchronous = true) => {
      if (next === observedAuthority.current) return;
      observedAuthority.current = next;
      // Fence even A -> B -> A inside one event, before React schedules a render.
      searchGeneration.current += 1;
      // A query kept for the return survives a re-confirmation of the same session, never a change of it.
      recheckSearchForReturn();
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
    const sources = sourcesFor({ role, payment_required: paymentRequired });
    // A role with no record category searches pages only: nothing to fetch, and nothing that could not be searched.
    if (query.length < MIN_SEARCH_LENGTH || !canSearchEntities || sources.length === 0) {
      const refused = query.length >= MIN_SEARCH_LENGTH && sources.length > 0;
      setSearchState({ query, generation, contextKey, loading: false, error: refused, failedAll: refused, records: [] });
      return undefined;
    }
    // The active barn the authority snapshot confirmed (searchAuthoritySnapshot's third entry).
    const barnId = (authority ? JSON.parse(authority)[2] : null) || null;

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
        sources.map(async (source) => {
          const response = await api.get(source.endpoint);
          // A malformed collection cannot establish that there are no matches: rows() throws on the wrong shape.
          return source.rows(response.data, { barnId })
            .filter((record) => record && typeof record === "object" && recordMatches(record, source, query))
            .slice(0, MAX_PER_CATEGORY)
            .map((record) => ({
              key: `${source.key}-${record.id || source.title(record)}`,
              category: source.category,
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

      const answered = settled.filter((result) => result.status === "fulfilled").flatMap((result) => result.value);
      // RQ4: 3 per category and 8 in all, taken one per category per round so no category with a match is hidden by
      // the others; then shown in the requirement's order.
      const queues = CATEGORIES.map((category) => answered.filter((record) => record.category === category.key));
      const taken = queues.map(() => 0);
      let total = 0;
      for (let round = 0; round < MAX_PER_CATEGORY && total < MAX_RECORD_RESULTS; round += 1) {
        queues.forEach((queue, index) => {
          if (total < MAX_RECORD_RESULTS && taken[index] < queue.length) { taken[index] += 1; total += 1; }
        });
      }
      const availableRecords = queues.flatMap((queue, index) => queue.slice(0, taken[index]));
      const hasFailure = settled.some((result) => result.status === "rejected");
      setSearchState({
        query,
        generation,
        contextKey,
        loading: false,
        error: hasFailure,
        // AC004: with no record source answering, the search failed; it never reads as "no matches".
        failedAll: settled.every((result) => result.status === "rejected"),
        records: availableRecords,
      });
    }, 180);

    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [searchValue, contextKey, authority, authorityRevision, canSearchEntities, role, paymentRequired]);

  const searchQuery = searchValue.trim();
  const showSearchPanel = searchOpen && searchQuery.length >= MIN_SEARCH_LENGTH;
  const currentSearchState = searchState.query === normalize(searchQuery)
    && searchState.generation === searchGeneration.current && searchState.contextKey === contextKey
    ? searchState : { loading: canSearchEntities && hasSources, error: hasSources && !canSearchEntities,
      failedAll: hasSources && !canSearchEntities, records: [] };
  const combinedResults = [...navResults, ...currentSearchState.records];
  const contextName = activeContextName(user);

  const changeSearch = (value) => {
    // Invalidate before effects run, including A -> B -> A and same-query reopen.
    const generation = ++searchGeneration.current;
    queryAuthority.current = searchAuthoritySnapshot();
    const query = normalize(value.trim());
    const refused = query.length >= MIN_SEARCH_LENGTH && hasSources && !canSearchEntities;
    setSearchState({ query, generation, contextKey, loading: query.length >= MIN_SEARCH_LENGTH && canSearchEntities && hasSources,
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
    // Keep the query for the return to this exact history entry, under this person and barn only.
    keepSearchForReturn({ entryKey: location.key, query: searchValue, user });
    navigate(result.to);
    closeSearch();
  };

  // RQ1 (lead, 22 Nov 2026): Messages stays out of this search. The link opens Messages itself, with no query (the
  // query is never put in a URL), and sits outside the results so Enter never chooses it. It reads "Open Messages"
  // because no message search exists; it becomes "Search messages" when one does.
  const openMessages = () => {
    // As opening a result: the query is kept for the return to this exact history entry (memory only, never the URL),
    // and only under the authority it was typed under (CodeRabbit on #1679: once the shell renders a new barn, its
    // render-time authority is the new one, so the query's own is compared); a change keeps nothing.
    const next = searchAuthoritySnapshot();
    if (next !== authority) observeAuthority.current(next);
    else if (next === queryAuthority.current) keepSearchForReturn({ entryKey: location.key, query: searchValue, user });
    navigate("/messaging");
    closeSearch();
  };

  // FF-01-R004 (AC004): back on the page a result was opened from, the query and its results return, once the
  // session has been confirmed again. A different person, barn or session in between finds the search empty (A2).
  useEffect(() => {
    noteSearchLocation(location.key);
    if (!canSearchEntities) return;
    const kept = takeSearchForReturn({ entryKey: location.key, user });
    if (!kept) return;
    changeSearch(kept);
    setSearchOpen(true);
    searchInputRef.current?.focus();
    // Runs when the history entry changes or the confirmed session arrives; the kept record carries the rest.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.key, canSearchEntities]);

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

  const mobileItems = mobileNavigation.shownSections.flatMap(section => section.items);
  if (mobileNavigation.estimateReviews) mobileItems.push(ESTIMATE_REVIEWS_ITEM);
  const shortcuts = mobileNavigationShortcuts(mobileItems);
  const currentItem = activeNavigationItem(mobileItems, location.pathname);
  const currentShortcut = shortcuts.find(item => item.to === currentItem?.to);
  const moreIsCurrent = Boolean(currentItem && !currentShortcut);
  const shortcutClass = "flex min-h-[44px] min-w-[44px] grow basis-auto items-center justify-center rounded-lg px-1 py-2 text-center text-sm leading-tight [overflow-wrap:anywhere] focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy";
  const currentShortcutClass = "bg-equine-soft font-semibold underline underline-offset-4";


  return (
    <LookContext.Provider value={look}>
    <AssistantProvider>
    <Sheet open={open && !desktop} onOpenChange={setOpen}>
    <div className="flex h-screen bg-equine-black text-equine-ivory">
      {desktop ? <Sidebar /> : (
        <SheetContent id={menuId} side="left" showCloseButton={false} aria-describedby={undefined}
          onCloseAutoFocus={(event) => {
            if (!drawerFromMore || !moreRef.current) return;
            event.preventDefault();
            moreRef.current.focus();
          }}
          className="flex flex-col gap-0 w-[290px] max-w-[calc(100vw-1rem)] p-0 bg-equine-menu text-equine-ink">
          <div className="flex shrink-0 items-center justify-between gap-2 px-3 pt-2">
            <SheetTitle className="text-equine-ink">{drawerFromMore ? "More" : "Navigation"}</SheetTitle>
            <SheetClose asChild>
              <button type="button" aria-label="Close menu"
                className="size-11 shrink-0 flex items-center justify-center rounded-lg hover:bg-equine-menuActive focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy">
                <X aria-hidden="true" />
              </button>
            </SheetClose>
          </div>
          <div className="flex-1 min-h-0"><Sidebar navigation={mobileNavigation} onNavigate={() => setOpen(false)} /></div>
        </SheetContent>
      )}

      <div className="flex-1 flex flex-col min-w-0">
        {/* z-40: above a page's own menus and bars (z-20, z-30) so its search and bell panels stay on top, and under a
            page's drawers (z-50 and above). */}
        <header className="glass sticky top-0 z-40 px-5 lg:px-10 py-4 flex items-center gap-2 sm:gap-4" style={{ paddingTop: "max(1rem, env(safe-area-inset-top))" }}>
          {!desktop && <SheetTrigger asChild><button
            type="button"
            className="size-11 shrink-0 flex items-center justify-center -ml-2 rounded-lg hover:bg-equine-soft"
            data-testid="mobile-menu-btn"
            aria-label="Open menu"
            aria-controls={menuId}
            onClick={() => setDrawerFromMore(false)}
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
              placeholder={hasSources ? `Search pages, ${CATEGORIES.filter((c) => roleSources.some((s) => s.category === c.key)).map((c) => c.noun).join(", ")}…` : "Search pages…"}
              data-testid="global-search"
              role="combobox"
              aria-expanded={showSearchPanel}
              aria-controls="global-search-results"
              className="bg-transparent border-none outline-none text-[15px] text-equine-ivory placeholder:text-equine-inkMuted flex-1 min-w-0 px-0 py-1"
            />
            {showSearchPanel && (
              <div
                id="global-search-results"
                data-testid="global-search-results"
                className="absolute left-0 right-0 top-full mt-3 rounded-lg border border-equine-graphite/70 bg-equine-black/95 shadow-2xl overflow-hidden z-50"
              >
                {contextName && (
                  <div data-testid="global-search-context" className="px-4 pt-3 text-sm text-equine-inkMuted">
                    Searching in {contextName}
                  </div>
                )}
                {currentSearchState.error && (
                  <div data-testid="global-search-unavailable" role="status" className="flex items-start gap-2 px-4 py-3 text-sm text-equine-clay">
                    <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
                    <span>{currentSearchState.failedAll
                      ? `Could not search ${categoryNouns(roleSources)}. Try again.`
                      : "Some records could not be searched. Try again for missing records."}</span>
                  </div>
                )}
                {currentSearchState.loading && combinedResults.length === 0 ? (
                  <div data-testid="global-search-loading" className="flex items-center gap-2 px-4 py-3 text-sm text-equine-inkMuted">
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    Searching…
                  </div>
                ) : combinedResults.length === 0 ? (!currentSearchState.error && (
                  <div data-testid="global-search-empty" className="px-4 py-3 text-sm text-equine-inkMuted">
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
                            <div className="text-[15px] text-equine-ivory truncate">{result.title}</div>
                            <div className="text-sm text-equine-inkMuted truncate">{result.subtitle}</div>
                          </div>
                          <span className="pill bg-equine-soft text-equine-inkMuted border-equine-graphite/50 shrink-0">
                            {result.label}
                          </span>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
                {canOpenMessages(user) && (
                  <div className="border-t border-equine-graphite/50 px-4 py-2 flex items-center justify-between gap-3">
                    <span className="text-sm text-equine-inkMuted">Messages are not searched here.</span>
                    <button
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={openMessages}
                      data-testid="global-search-open-messages"
                      className="text-sm text-equine-ivory underline min-h-[44px] px-2 focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy"
                    >
                      Open Messages
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
          {/* An owner who must pay first (PaymentGate) has no product reads: no bell, no ages prompt. */}
          {!user?.payment_required && <NotificationsBell />}
          {!desktop && <ProfileMenu compact />}
        </header>

        <MembershipBanners user={user} pathname={location.pathname} />
        {!user?.birthdate_required && <RiderBirthdatePrompt />}
        {!user?.payment_required && <MissingAgesPrompt />}
        {/* #1587 PR 4: a guardian agrees to the Terms for each child with a login (IDENTITY_FEATURES=guardian_terms). */}
        {!user?.payment_required && <GuardianTermsPrompt />}
        {/* Founder, 24 Dec 2026: a guardian answers a child's request to join another barn (guardian_first_joins).
            Whatever the guardian's own plan: it is about the child. */}
        <GuardianJoinAsks />
        {/* After the required steps: terms and date of birth come before the shell, payment is here. */}
        {user?.choose_look && !user.payment_required && !holdsLookChoice(location.pathname) && <LookFirstChoice key={user.id} onTry={setTrying} />}
        <ConnectionBanner />

        {/* relative: an absolutely placed element inside a page (a screen-reader label, a hidden radio) stays in this
            scrolled area; the fade leaves no transform behind to hold it (see the fade-in rules in src/index.css). */}
        <main className="relative flex-1 overflow-y-auto scrollbar-luxe px-5 lg:px-10 py-8 animate-fade-in">
          <PageBoundary><Outlet /></PageBoundary>
        </main>
        {!desktop && (
          <nav aria-label="Mobile navigation"
            className="flex shrink-0 gap-1 border-t border-equine-hairline bg-equine-elevated px-2 pt-1.5"
            style={{ paddingBottom: "max(0.375rem, env(safe-area-inset-bottom))" }}>
            {shortcuts.map(item => (
              <Link key={item.to} to={item.to}
                aria-current={currentShortcut === item ? "page" : undefined}
                className={`${shortcutClass} ${currentShortcut === item ? currentShortcutClass : ""}`}>
                {item.label}
              </Link>
            ))}
            <button ref={moreRef} type="button" aria-haspopup="dialog"
              aria-controls={menuId} aria-expanded={open && drawerFromMore}
              aria-current={moreIsCurrent ? "true" : undefined}
              onClick={() => { setDrawerFromMore(true); setOpen(true); }}
              className={`${shortcutClass} ${moreIsCurrent ? currentShortcutClass : ""}`}>
              More
            </button>
          </nav>
        )}

      </div>
      <AssistantDock desktop={desktop} />
    </div>
    </Sheet>
    </AssistantProvider>
    </LookContext.Provider>
  );
}

// #1587 PR 5a (IDENTITY_FEATURES=terms_prompt): /auth/me says where the person stands on the Terms of Service and Privacy
// Policy. No agreement on record, or one to an earlier version, gets a reminder to the page where they agree. It holds
// nobody.
export const TERMS_BANNER_NONE = "Please read and agree to our Terms of Service and Privacy Policy.";
export const TERMS_BANNER_OLDER = "We've updated our Terms of Service or Privacy Policy.";

function MembershipBanners({ user, pathname }) {
  const banners = [];
  const termsState = user?.terms_status?.state;
  if (termsState === "none" || termsState === "older") {
    banners.push({
      key: "terms",
      testId: "terms-banner",
      title: termsState === "none" ? TERMS_BANNER_NONE : TERMS_BANNER_OLDER,
      body: (
        <>
          {termsState === "older" ? "Please read and agree to the current versions. " : ""}
          <a href="/agree" className="underline" data-testid="terms-banner-agree">Read and agree</a>
        </>
      ),
    });
  }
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
          <a href={isNativeShell() ? "/billing/subscription" : "/dashboard?upgrade=1"} className="underline" data-testid="trial-banner-upgrade">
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
          <a href={isNativeShell() ? "/billing/subscription" : "/dashboard?upgrade=1"} className="underline" data-testid="cancelled-banner-resume">Resume membership</a>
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
            <a href="/billing/subscription" className="underline" data-testid="dunning-banner-resolve">
              Resolve billing
            </a>
          </>
        ),
      });
    }
  }

  // Free period slice 1b: /auth/me carries free_period_read_only only while FINANCE_FEATURES=free_period is on and the
  // workspace's free period ended unpaid. Reads still work; a save is refused until a plan is chosen. The plan page is
  // role-gated (ROLE_GROUPS.subscriptionBilling, the same check as its route), so only someone who can open it is
  // offered the link; anyone else is asked to have the account owner choose one.
  // PR F (the lead on #2136, 20 Dec 2026): the plan page says these words itself, with its own Choose a Plan button, so
  // the banner is left out there and only there; its link would point at the page already open.
  if (user?.free_period_read_only === true && pathname !== "/billing/subscription") {
    const canChoose = canAccessRole(user, ROLE_GROUPS.subscriptionBilling);
    banners.push({
      key: "free-period",
      testId: "free-period-read-only-banner",
      title: "Your free period has ended. This workspace is read-only until you choose a plan.",
      body: canChoose ? (
        <>
          You can still view and export records.{" "}
          <a href="/billing/subscription" className="underline" data-testid="free-period-choose-plan">
            Choose a plan
          </a>
        </>
      ) : "You can still view and export records. Ask the account owner to choose a plan.",
    });
  }

  if (!banners.length) return null;
  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2 space-y-2">
      {banners.map((b) => (
        <div
          key={b.key}
          className="bg-equine-menu border-l-4 border-equine-chosen p-4 flex items-start gap-3 text-equine-ink text-sm tracking-wide rounded-r-md"
          data-testid={b.testId}
        >
          <span className="inline-block mt-0.5 w-2 h-2 rounded-full bg-equine-chosen" />
          <div>
            <div className="font-medium mb-0.5">{b.title}</div>
            <div className="text-sm">{b.body}</div>
          </div>
        </div>
      ))}
    </div>
  );
}
