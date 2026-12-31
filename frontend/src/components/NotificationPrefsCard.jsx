import React from "react";
import { activeBarn } from "../lib/api";
import useNotificationSettings from "../hooks/useNotificationSettings";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import { Card } from "./Primitives";
import { AlertTriangle, Bell, Mail, Inbox, Sunrise } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";

const EVENT_TYPES = [
  { key: "task.completed", label: "Completed" },
  { key: "task.skipped",   label: "Skipped / Refused" },
  { key: "task.voided",    label: "Reverted" },
];

// #1700 8033271430: incidents below Urgent follow this switch, stored as inbox_rules["incident.reported"]. Read as the
// server reads it (notifications._rule_matches with "incident" as the category; #2302 8128561285): no rule saved is
// on; a saved rule is on for a string holding "*" or "incident", a list holding either, or an object with either as a
// key; anything else, an empty list included, is off. This card itself saves only ["*"] or [].
const INCIDENTS = "incident.reported";
const INCIDENTS_LABEL = "Other Incidents on My Horses";
const incidentsOn = (rules) => {
  if (!rules || !Object.prototype.hasOwnProperty.call(rules, INCIDENTS)) return true;
  const rule = rules[INCIDENTS];
  if (typeof rule === "string" || Array.isArray(rule)) return rule.includes("*") || rule.includes("incident");
  const has = (c) => Object.prototype.hasOwnProperty.call(rule, c);
  if (rule && typeof rule === "object") return has("*") || has("incident");
  return false;
};

const SWITCH_ROW = ["bg-equine-soft/70 border border-equine-hairline rounded-xl px-4 py-3.5 mb-6",
  "flex items-start justify-between gap-3 flex-wrap"].join(" ");

const CATEGORIES = [
  "medication", "farrier", "vet", "rehab", "feed", "turnout_out", "turnout_in", "stall_clean", "custom",
];

const Toggle = ({ checked, onChange, testid, label }) => (
  <button
    data-testid={testid}
    aria-label={label}
    onClick={() => onChange(!checked)}
    type="button"
    aria-pressed={checked}
    className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
      checked ? "bg-equine-chosen" : "bg-equine-graphite/40"
    }`}
  >
    <span
      className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow-sm transition-transform ${
        checked ? "translate-x-5" : "translate-x-1"
      }`}
    />
  </button>
);

export default function NotificationPrefsCard() { const {user}=useAuth();return <NotificationPrefsWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id])}/>; }
function NotificationPrefsWorkspace() {
  const { user } = useAuth();
  const isOwner = user?.role === "horse_owner";
  const showsDigest = isOwner || !isMinorAccount(user);   // an adult who owns a horse gets it whatever their role
  const minorOwner = isOwner && isMinorAccount(user);     // a pause covers this account, not what a guardian receives
  const {form:prefs,setForm:setPrefs,loaded,loadError,editor}=useNotificationSettings({adapter:"notification_preferences",url:"/notifications/preferences",label:"Notification preferences",defaults:{inbox_enabled:true,email_enabled:true,push_enabled:false,digest_enabled:true,inbox_rules:{},email_rules:{}}});
  const saving=editor.busy;
  if(!loaded)return <Card className="mt-6"><p>{loadError||"Loading notification preferences…"}</p></Card>;

  const togglesFor = (channel) => {
    const rules = (channel === "inbox" ? prefs.inbox_rules : prefs.email_rules) || {};
    const get = (et, cat) => {
      const cats = rules[et];
      if (!cats) return false;
      if (cats === "*" || (Array.isArray(cats) && cats.includes("*"))) return true;
      return Array.isArray(cats) ? cats.includes(cat) : false;
    };
    const set = (et, cat, on) => {
      const next = { ...rules };
      const cur = next[et];
      let arr = cur === "*" || (Array.isArray(cur) && cur.includes("*")) ? [...CATEGORIES] : Array.isArray(cur) ? [...cur] : [];
      if (on && !arr.includes(cat)) arr.push(cat);
      if (!on) arr = arr.filter((c) => c !== cat);
      next[et] = arr;
      setPrefs((p) => ({
        ...p,
        [channel === "inbox" ? "inbox_rules" : "email_rules"]: next,
      }));
    };
    return { get, set };
  };

  const setIncidents = (on) => setPrefs((p) => ({
    ...p, inbox_rules: { ...(p.inbox_rules || {}), [INCIDENTS]: on ? ["*"] : [] },
  }));
  const save=async()=>{if(await editor.execute("save",prefs))toast.success("Preferences saved");};

  const inboxT = togglesFor("inbox");
  const emailT = togglesFor("email");

  return (
    <Card className="mt-6" data-testid="notification-prefs-card">
      <div className="flex items-center gap-3 mb-1">
        <Bell strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
        <h3 className="font-display text-2xl text-equine-ink">Notification preferences</h3>
      </div>
      <p className="text-sm text-equine-inkMuted mb-5 max-w-2xl">
        Choose how the barn reaches you. Inbox lives in your bell · email arrives in your inbox. Additional delivery channels appear here after they are configured.
      </p>

      <OperationalRecoveryStatus editor={editor}/>{(loadError||editor.sourceError)&&<p role="alert">{loadError||editor.sourceError}</p>}<fieldset disabled={editor.disabled}><div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
        <div className="flex items-center justify-between bg-equine-soft rounded-xl px-4 py-3">
          <div className="flex items-center gap-2">
            <Inbox className="w-3.5 h-3.5 text-equine-navy" />
            <span className="text-sm text-equine-ink">In-app inbox</span>
          </div>
          <Toggle
            testid="toggle-inbox-enabled"
            checked={!!prefs.inbox_enabled}
            onChange={(v) => setPrefs((p) => ({ ...p, inbox_enabled: v }))}
          />
        </div>
        <div className="flex items-center justify-between bg-equine-soft rounded-xl px-4 py-3">
          <div className="flex items-center gap-2">
            <Mail className="w-3.5 h-3.5 text-equine-navy" />
            <span className="text-sm text-equine-ink">Email</span>
          </div>
          <Toggle
            testid="toggle-email-enabled"
            checked={!!prefs.email_enabled}
            onChange={(v) => setPrefs((p) => ({ ...p, email_enabled: v }))}
          />
        </div>
      </div>

      <div className={SWITCH_ROW}>
        <div className="flex items-start gap-2 min-w-[220px] flex-1">
          <AlertTriangle className="w-3.5 h-3.5 text-equine-navy mt-0.5" />
          <div>
            <div className="text-sm text-equine-ink">{INCIDENTS_LABEL}</div>
            <div className="text-sm text-equine-inkMuted max-w-md">
              Urgent and emergency incidents are sent whatever this setting says.
            </div>
          </div>
        </div>
        <Toggle
          testid="toggle-incident-reported"
          label={INCIDENTS_LABEL}
          checked={incidentsOn(prefs.inbox_rules)}
          onChange={setIncidents}
        />
      </div>

      {showsDigest && (
        <div className="bg-equine-soft/70 border border-equine-hairline rounded-xl px-4 py-3.5 mb-6 flex items-start justify-between gap-3 flex-wrap">
          <div className="flex items-start gap-2 min-w-[220px] flex-1">
            <Sunrise className="w-3.5 h-3.5 text-equine-navy mt-0.5" />
            <div>
              <div className="text-sm text-equine-ink">Morning digest</div>
              <div className="text-sm text-equine-inkMuted max-w-md">
                {minorOwner ? "The morning digest and Sunday recap about your horse. A pause covers this account only. It doesn't change what a guardian receives."
                  : `${isOwner ? "One calm email each morning summarising your horse's care, and a Sunday recap. Pause both anytime."
                    : "If you own a horse, or are guardian to a child who does, you may get a morning email and a Sunday recap. Pause both anytime."} If you're a child's guardian, a pause can also hold their copy when no other guardian is getting one.`}
              </div>
            </div>
          </div>
          <Toggle
            testid="toggle-digest-enabled"
            checked={prefs.digest_enabled !== false}
            onChange={(v) => setPrefs((p) => ({ ...p, digest_enabled: v }))}
          />
        </div>
      )}

      <div className="overflow-x-auto scrollbar-luxe">
        <table className="w-full text-sm min-w-[640px]">
          <thead>
            <tr className="text-left text-equine-inkMuted">
              <th className="py-2 pr-4 font-medium uppercase tracking-[0.06em] text-sm">Event × category</th>
              {CATEGORIES.map((c) => (
                <th key={c} className="py-2 px-1 font-medium uppercase tracking-[0.06em] text-sm text-center">
                  {c.replace(/_/g, " ")}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {EVENT_TYPES.map((et) => (
              <tr key={et.key} className="border-t border-equine-hairline">
                <td className="py-3 pr-4 text-equine-ink align-top">
                  <div>{et.label}</div>
                  <div className="mt-1 flex items-center gap-3 text-sm uppercase tracking-[0.06em] text-equine-inkMuted">
                    <span className="inline-flex items-center gap-1">
                      <Inbox className="w-3 h-3 text-equine-inkMuted" /> Inbox
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <Mail className="w-3 h-3 text-equine-inkMuted" /> Email
                    </span>
                  </div>
                </td>
                {CATEGORIES.map((cat) => (
                  <td key={cat} className="py-3 px-1 text-center align-top">
                    <div className="inline-flex items-center justify-center gap-2">
                      <label className="inline-flex items-center justify-center" title="In-app inbox">
                        <span className="sr-only">{`${et.label} ${cat.replace(/_/g, " ")} inbox`}</span>
                        <input
                          type="checkbox"
                          data-testid={`pref-inbox-${et.key}-${cat}`}
                          checked={inboxT.get(et.key, cat)}
                          onChange={(e) => inboxT.set(et.key, cat, e.target.checked)}
                        />
                      </label>
                      <label className="inline-flex items-center justify-center" title="Email">
                        <span className="sr-only">{`${et.label} ${cat.replace(/_/g, " ")} email`}</span>
                        <input
                          type="checkbox"
                          data-testid={`pref-email-${et.key}-${cat}`}
                          checked={emailT.get(et.key, cat)}
                          onChange={(e) => emailT.set(et.key, cat, e.target.checked)}
                        />
                      </label>
                    </div>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="mt-5 flex justify-end">
        <button
          data-testid="save-notification-prefs"
          onClick={save}
          disabled={editor.disabled}
          className="btn-primary"
        >
          {saving ? "Saving…" : "Save preferences"}
        </button>
      </div>
    </fieldset></Card>
  );
}
