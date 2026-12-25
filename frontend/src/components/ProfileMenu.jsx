import React, { useEffect, useId, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Building2, ChevronDown, ChevronUp, CreditCard, LayoutDashboard, LifeBuoy, LogOut, Settings, UserCircle2 } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { resolveDashboardPath } from "../lib/roleLanding";
import { activateBarnContext, eligibleBarnContexts } from "./BarnSwitcher";
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem,
  DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubTrigger,
  DropdownMenuSubContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuPortal,
} from "./ui/dropdown-menu";

const roleLabel = (role) => String(role || "Member").replace(/_/g, " ");
const itemClass = "min-h-11 px-3 rounded-lg cursor-pointer focus:bg-equine-soft focus:text-equine-navy";

const NARROW_MENU_QUERY = "(max-width: 1023px)";
const useInlineContextChoices = () => {
  const [narrow, setNarrow] = useState(() => window.matchMedia?.(NARROW_MENU_QUERY).matches ?? false);
  useEffect(() => {
    const media = window.matchMedia?.(NARROW_MENU_QUERY);
    if (!media) return undefined;
    const update = () => setNarrow(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  return narrow;
};

// QR-001: the same menu is available from the desktop sidebar and mobile header.
export default function ProfileMenu({ compact = false, onNavigate }) {
  const { user, logout, refreshMe } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [contextsOpen, setContextsOpen] = useState(false);
  const inlineContexts = useInlineContextChoices();
  const contextsId = useId();
  if (!user) return null;

  const barns = eligibleBarnContexts(user);
  const current = barns.find((barn) => barn.active) || barns.find((barn) => barn.home);
  const currentName = current?.name || user.barn_name || (user.workspace === "private" ? "Personal workspace" : "Current workspace");
  const currentRole = roleLabel(current?.role || user.role);
  const destinations = [
    ["Home", resolveDashboardPath(user), LayoutDashboard],
    ["My Profile", "/profile", UserCircle2],
    ["Account", "/account", CreditCard],
    ["Settings", "/settings", Settings],
    ["Help & Support", "/support", LifeBuoy],
  ];

  const signOut = async (event) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    // Release the menu's modal focus before logout opens the draft-recovery dialog.
    setOpen(false);
    try {
      if (await logout() === false) return;
      onNavigate?.();
      navigate("/login", { replace: true });
    } catch {
      toast.error("Could not sign out. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const switchContext = async (barnId) => {
    if (busy || barnId === current?.barn_id) return;
    setBusy(true);
    try {
      // Refresh membership before persisting a choice; the server also checks
      // the selected context on every request after the reload.
      const refreshed = await refreshMe();
      if (!refreshed) {
        toast.error("Could not verify your workspaces. Please try again. Your current workspace has not changed.");
        return;
      }
      const target = eligibleBarnContexts(refreshed).find((barn) => barn.barn_id === barnId);
      if (!target) {
        toast.error("That workspace is no longer available. Your current workspace has not changed.");
        return;
      }
      await activateBarnContext(target.barn_id);
    } catch {
      toast.error("Could not switch workspace. Your current workspace has not changed.");
    } finally {
      setBusy(false);
    }
  };

  const contextChoices = (
    <DropdownMenuRadioGroup id={contextsId} aria-label="Available workspaces" value={current?.barn_id || ""} onValueChange={switchContext}>
      {barns.map((barn) => <DropdownMenuRadioItem key={barn.barn_id} value={barn.barn_id} disabled={busy}
        className="min-h-11 cursor-pointer focus:bg-equine-soft">
        <span className="min-w-0 break-words">{barn.name || "Workspace"}<span className="block text-sm capitalize">{roleLabel(barn.role)}{barn.barn_id === current?.barn_id ? " · Active" : ""}</span></span>
      </DropdownMenuRadioItem>)}
    </DropdownMenuRadioGroup>
  );

  return (
    <DropdownMenu open={open} onOpenChange={(nextOpen) => { setOpen(nextOpen); if (!nextOpen) setContextsOpen(false); }}>
      <DropdownMenuTrigger asChild>
        <button type="button" aria-label="Open profile menu" disabled={busy}
          data-testid={compact ? "mobile-profile-menu-trigger" : "profile-menu-trigger"}
          className={compact
            ? "flex h-11 w-11 shrink-0 items-center justify-center rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy"
            : "w-full flex items-center gap-3 px-3 py-2.5 rounded-xl bg-equine-menuPanel border border-equine-menuEdge hover:bg-equine-menuActive text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy"}>
          <span aria-hidden="true" className="w-9 h-9 shrink-0 rounded-full bg-gradient-to-br from-equine-lavender to-equine-lilac flex items-center justify-center font-display text-lg text-equine-navy">
            {user.full_name?.trim()?.[0] || <UserCircle2 className="w-5 h-5" />}
          </span>
          {!compact && <>
            <span className="flex-1 min-w-0">
              <span className="block text-sm text-equine-ink truncate">{user.full_name || "My profile"}</span>
              <span className="block text-sm text-equine-ink capitalize leading-snug break-words">{currentRole} · {currentName}</span>
            </span>
            <ChevronUp aria-hidden="true" className="h-4 w-4 shrink-0 text-equine-ink" />
          </>}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align={compact ? "end" : "start"} side={compact ? "bottom" : "top"} collisionPadding={12}
        aria-label="Profile menu" className="w-72 max-w-[calc(100vw-24px)] bg-equine-surface text-equine-navy border-equine-graphite/40 p-2 shadow-xl">
        <DropdownMenuLabel className="px-3 py-2 font-normal break-words">
          <span className="block font-semibold">{user.full_name || "My profile"}</span>
          <span className="block text-sm text-equine-inkMuted mt-1">Active context: {currentName} · <span className="capitalize">{currentRole}</span></span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {destinations.map(([label, path, Icon]) => (
          <DropdownMenuItem key={path} asChild disabled={busy} className={itemClass}>
            <Link to={path} onClick={onNavigate}><Icon aria-hidden="true" />{label}</Link>
          </DropdownMenuItem>
        ))}
        {barns.length > 1 && <>
          <DropdownMenuSeparator />
          {inlineContexts ? <>
            <DropdownMenuItem disabled={busy} className={itemClass} aria-expanded={contextsOpen} aria-controls={contextsOpen ? contextsId : undefined}
              onSelect={(event) => { event.preventDefault(); setContextsOpen((value) => !value); }}>
              <Building2 aria-hidden="true" />Switch role/facility
              <ChevronDown aria-hidden="true" className={`ml-auto ${contextsOpen ? "rotate-180" : ""}`} />
            </DropdownMenuItem>
            {contextsOpen && contextChoices}
          </> : <DropdownMenuSub>
            <DropdownMenuSubTrigger disabled={busy} className={itemClass}>
              <Building2 aria-hidden="true" />Switch role/facility
            </DropdownMenuSubTrigger>
            <DropdownMenuPortal>
            <DropdownMenuSubContent collisionPadding={12} className="w-64 max-w-[calc(100vw-24px)] max-h-[60vh] overflow-y-auto bg-equine-surface text-equine-navy p-2">
              {contextChoices}
            </DropdownMenuSubContent>
            </DropdownMenuPortal>
          </DropdownMenuSub>}
        </>}
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={busy} onSelect={signOut} className={itemClass} data-testid="logout-btn">
          <LogOut aria-hidden="true" />{busy ? "Please wait…" : "Sign out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
