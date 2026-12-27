/**
 * FreePeriodsTab — an administrator's free periods on the billing page: a comped plan with an end.
 *
 * Slice 1's routes (backend/routes/admin_billing_actions.py, described on EquineSync/EquineSync-V5#1981): the list, one
 * free period's record and history, and three writes (give one, move its end, end it now). Slice 2's two: set up an
 * account with a free period, which mails it a link to set its password, and send that link again while its holder
 * has still to set one (the record's set_up_link_pending) and the free period is in force.
 *   - The reads are the billing readers' (canSeeAdminSection("billing")). The writes are a super admin's, with step-up.
 *     The reads carry no flag saying who may write, so the write controls are drawn for a super admin only, and the
 *     server's refusal is still shown in its own words.
 *   - Every route is switched (FINANCE_FEATURES=free_period). Switched off, each answers 404, and the tab says so.
 *   - The writes take no idempotency key: a request sent again is matched by what it says (the same plan, end and
 *     workspace; the same end; an end already made), and answers "nothing changed". So a write whose answer was lost is
 *     sent again exactly as it was, and its fields cannot change until an answer settles it or the admin discards it. A
 *     refusal of the request sent again says nothing about the first one, which may still have been written. A set-up
 *     sent again is refused if the first made the account (its address is taken); a link sent again is a new link.
 *   - Ends are instants. They are typed and shown in UTC, as the routes take them.
 */
import React, { useEffect, useRef, useState } from "react";
import { api, parseDate } from "../../lib/api";
import { adminErrorText, adminReadError } from "../../lib/adminErrorText";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import { useAuth } from "../../context/AuthContext";
import { hasPlatformRole } from "../../lib/permissions";
import AdminTableScroll from "./AdminTableScroll";
import AdminRowOpen from "./AdminRowOpen";
import useAdminPanelFocus, { focusIsNowhere } from "./useAdminPanelFocus";

const LIST = "/admin/billing/free-periods";
const PAGE = 50;
// The plans a free period may be given for (backend/core/free_periods.py, PLANS): a barn plan, or a trainer plan.
const BARN_PLANS = ["starter_barn", "advanced_barn", "elite_barn"];
const TRAINER_PLANS = ["trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"];
const STATES = [["", "Any state"], ["in_force", "In force"], ["ended", "Ended"]];
const STEPS = {
  "free_period.grant": "Given",
  "free_period.extend": "End moved later",
  "free_period.shorten": "End moved sooner",
  "free_period.reopen": "Reopened",
  "free_period.end": "Ended",
  "comp.end": "Ended through the comp route",
  "free_period.set_up": "Set up with a free period",
  "free_period.set_up_link": "Set-up link sent again",
};
// An account set up with a free period (POST /admin/billing/free-periods/set-up): a facility on a barn plan, or a
// trainer on a trainer plan.
const KINDS = [["facility", "A facility", BARN_PLANS], ["trainer", "A trainer", TRAINER_PLANS]];
const ADDRESS = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const MOVED = { extend: "The end moved later, to", shorten: "The end moved sooner, to", reopen: "Reopened: it now ends" };

const planLabel = (code) => (code || "").split("_").filter(Boolean)
  .map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join(" ");
const utc = (iso) => {
  if (!iso) return "—";
  const at = parseDate(iso);
  if (Number.isNaN(at.getTime())) return String(iso);
  return `${at.toLocaleString("en-US", { timeZone: "UTC", dateStyle: "medium", timeStyle: "short" })} UTC`;
};
// The field gives a date and a time with no zone, to the minute (step 60, though a browser may still give seconds).
// Its label says UTC, and the route takes an instant with a zone.
const MINUTE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
const instant = (local) => `${local.slice(0, 16)}:00Z`;
const endProblem = (local, missing) => (!local ? missing : MINUTE.test(local) ? null : "Type the end as a date and a time.");
const holderOf = (period) => period.barn_id || period.owner_user_id || period.id;
const ended = (period) => period.status !== "active";
const said = (period) => (ended(period)
  ? `Ended by ${period.comp_ended_by || "an administrator"} on ${utc(period.canceled_at)}`
  : period.state === "in_force" ? `In force until ${utc(period.ends_at)}` : `Past its end, ${utc(period.ends_at)}`);
// The server's state is in_force or ended; an active one whose end has passed is ended there, and can still be
// reopened or ended, so it is labelled apart.
const stateLabel = (period) => (ended(period) ? "Ended" : period.state === "in_force" ? "In force" : "Past its end");

// What an answer that is not a 200 means for a write matched by its content. A request lib/api stopped before sending
// (notSent) wrote nothing, and says why.
function outcomeOf(error) {
  if (error?.notSent) return "not_sent";
  if (privilegedSessionCode(error) === "step_up_required") return "step_up";
  const status = error?.response?.status;
  return !status || status >= 500 ? "unknown" : "refused";
}

// One write's form: its fields, its review, and what was said about its last answer. What it keeps is the page's
// (AdminBilling), so an answer that comes after the tab or the record was left is still shown when they are opened
// again, and a request whose answer was lost keeps its body. Once a request may have been written, it stays so until an
// answer settles it: a refusal of it sent again, or a step-up, says nothing about the first.
function formWrite(key, entry, onWrite, onChanged) {
  const kept = entry || {};
  const set = (patch) => onWrite(key, patch);
  const send = async (url, body, words) => {
    if (kept.busy) return;
    const before = Boolean(kept.unknown);
    const still = before ? ` ${words.still}` : "";
    set({ busy: true, body, notice: null });
    try {
      const r = await api.post(url, body);
      onWrite(key, { busy: false, unknown: false, reviewing: false, body: null, fields: {}, notice: words.done(r.data) });
      onChanged();
    } catch (error) {
      const outcome = outcomeOf(error);
      if (outcome === "not_sent") {
        set(before ? { busy: false, notice: `${error.message}${still}` }
          : { busy: false, reviewing: false, body: null, notice: error.message });
      } else if (outcome === "step_up") {
        set({ busy: false, notice: `Enter your authenticator code in the box that opened, then press Send Again.${before ? still : " Nothing was sent yet."}` });
      } else if (outcome === "unknown") {
        set({ busy: false, unknown: true, notice: words.lost });
        onChanged();
      } else {
        const refused = adminErrorText(error, words.refused);
        set(before ? { busy: false, notice: `${refused}${still}` } : { busy: false, reviewing: false, body: null, notice: refused });
        onChanged();
      }
    }
  };
  const discard = (words) => set({ unknown: false, reviewing: false, body: null, notice: words.discarded });
  return { kept, set, send, discard, locked: Boolean(kept.busy || kept.unknown), fields: kept.fields || {} };
}

function Notice({ text }) {
  return <div className="mt-2 text-[14px] text-equinesync-graphite/85" role="status">{text || ""}</div>;
}
function Problem({ text }) {
  return text ? <div className="mt-2 text-[14px] font-medium text-equinesync-graphite" role="alert">{text}</div> : null;
}
const input = "w-full border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[14px] disabled:opacity-60";
const button = "px-3 py-1 rounded-md border border-equinesync-graphite/30 text-[14px] disabled:opacity-50";
const label = "block text-[14px] text-equinesync-graphite/75 mb-1";
const reasonProblem = (reason) => {
  const length = (reason || "").trim().length;
  return length < 10 || length > 500 ? "The reason needs 10 to 500 characters." : null;
};

// The buttons under a write: Review, then Send (or Send Again, once an answer was lost or step-up was asked), and
// Discard for a request whose answer was lost. Change goes back to the fields; Review drops a request kept from before
// (each form's review sets body: null), so what is sent is what was reviewed. A press swaps its button for the next one, so focus that went with it
// is put on the first of the new ones.
function Actions({ write, review, sendLabel, onSend, words }) {
  const { kept, locked } = write;
  const box = useRef(null);
  const was = useRef(null);
  useEffect(() => {
    const now = `${Boolean(kept.reviewing)}|${Boolean(kept.busy)}|${Boolean(kept.unknown)}`;
    if (was.current !== null && was.current !== now && focusIsNowhere()) {
      box.current?.querySelector("button:not([disabled])")?.focus({ preventScroll: true });
    }
    was.current = now;
  });
  const again = kept.unknown || (kept.body && kept.notice && !kept.busy);
  return (
    <div className="flex gap-2" ref={box}>
      {!kept.reviewing ? <button type="button" className={button} onClick={review}>Review</button> : (
        <>
          <button type="button" className={button} disabled={kept.busy} onClick={onSend}>
            {kept.busy ? "Sending…" : again ? "Send Again" : sendLabel}
          </button>
          {!locked && <button type="button" className={button} onClick={() => write.set({ reviewing: false, notice: null })}>Change</button>}
          {kept.unknown && !kept.busy && <button type="button" className={button} onClick={() => write.discard(words)}>Discard</button>}
        </>
      )}
    </div>
  );
}

function GrantForm({ entry, onWrite, onChanged }) {
  const write = formWrite("grant", entry, onWrite, onChanged);
  const { fields, locked, kept } = write;
  const plan = fields.plan || BARN_PLANS[0];
  const trainer = TRAINER_PLANS.includes(plan);
  const to = trainer ? "user" : fields.to || "barn";
  const field = (name) => (event) => write.set({ fields: { ...fields, [name]: event.target.value }, problem: null });
  const target = (fields.target || "").trim();

  const review = () => {
    const problem = !target ? `Enter the ${to === "barn" ? "barn" : "user"} id.`
      : endProblem(fields.ends, "Choose when it ends.") || reasonProblem(fields.reason);
    write.set(problem ? { problem } : { problem: null, reviewing: true, notice: null, body: null });
  };
  const body = kept.body || {
    plan_tier_code: plan, [to === "barn" ? "barn_id" : "user_id"]: target,
    ends_at: fields.ends ? instant(fields.ends) : "", reason: (fields.reason || "").trim(),
  };
  const words = {
    done: (data) => (data.noop ? "Nothing changed: this free period was already given."
      : `Given: ${planLabel(data.free_period?.plan_tier_code)} for ${body.user_id ? `user ${data.free_period?.owner_user_id || body.user_id}`
        : `barn ${data.free_period?.barn_id || body.barn_id}`}, ending ${utc(data.free_period?.ends_at)}.`),
    lost: "The answer was lost, so it may or may not have been given. Press Send Again: it sends the same request, and if it was given nothing changes.",
    still: "The request before may still have been given: check the list below.",
    discarded: "Not sent again. It may have been given: check the list below before giving it again.",
    refused: "The free period was not given.",
  };

  return (
    <form className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4" data-testid="admin-billing-free-periods-grant"
          onSubmit={(event) => event.preventDefault()}>
      <div className="text-[14px] text-equinesync-graphite mb-1">Give a Free Period</div>
      <div className="text-[14px] text-equinesync-graphite/70 mb-3">
        A barn plan or a trainer plan, free until the end you choose. The reason is kept in the billing log.
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label className={label} htmlFor="free-period-plan">Plan</label>
          <select id="free-period-plan" className={input} value={plan} disabled={locked || kept.reviewing} onChange={field("plan")}>
            {[...BARN_PLANS, ...TRAINER_PLANS].map((code) => <option key={code} value={code}>{planLabel(code)}</option>)}
          </select>
        </div>
        <fieldset disabled={locked || kept.reviewing}>
          <legend className={label}>Give it to</legend>
          {!trainer && (
            <label className="block text-[14px] text-equinesync-graphite/85">
              <input type="radio" name="free-period-to" value="barn" checked={to === "barn"} onChange={field("to")} className="mr-2" />
              A barn (its id)
            </label>
          )}
          <label className="block text-[14px] text-equinesync-graphite/85">
            <input type="radio" name="free-period-to" value="user" checked={to === "user"} onChange={field("to")} className="mr-2" />
            {trainer ? "A trainer (their user id)" : "A barn owner with no barn yet (their user id)"}
          </label>
        </fieldset>
        <div>
          <label className={label} htmlFor="free-period-target">{to === "barn" ? "Barn id" : "User id"}</label>
          <input id="free-period-target" className={input} value={fields.target || ""} maxLength={120}
                 disabled={locked || kept.reviewing} onChange={field("target")} />
        </div>
        <div>
          <label className={label} htmlFor="free-period-ends">Ends (UTC)</label>
          <input id="free-period-ends" type="datetime-local" step={60} className={input} value={fields.ends || ""}
                 disabled={locked || kept.reviewing} onChange={field("ends")} />
        </div>
        <div className="sm:col-span-2">
          <label className={label} htmlFor="free-period-reason">Reason</label>
          <input id="free-period-reason" className={input} value={fields.reason || ""} maxLength={500}
                 disabled={locked || kept.reviewing} onChange={field("reason")} />
        </div>
      </div>
      {kept.reviewing && (
        <div className="mt-3 text-[14px] text-equinesync-graphite/85">
          {planLabel(body.plan_tier_code)} for {body.user_id ? `user ${body.user_id}` : `barn ${body.barn_id}`}, ending {utc(body.ends_at)}.
        </div>
      )}
      <div className="mt-3"><Actions write={write} review={review} sendLabel="Send" words={words} onSend={() => write.send(LIST, body, words)} /></div>
      <Problem text={kept.problem} />
      <Notice text={kept.notice} />
    </form>
  );
}

function SetUpForm({ entry, onWrite, onChanged }) {
  const write = formWrite("set-up", entry, onWrite, onChanged);
  const { fields, locked, kept } = write;
  const kind = fields.kind === "trainer" ? "trainer" : "facility";
  const plans = KINDS.find(([value]) => value === kind)[2];
  const plan = plans.includes(fields.plan) ? fields.plan : plans[0];
  const field = (name) => (event) => write.set({ fields: { ...fields, [name]: event.target.value }, problem: null });
  const name = (fields.name || "").trim();
  const email = (fields.email || "").trim();

  const review = () => {
    const problem = !name ? "Enter the account's name."
      : !ADDRESS.test(email) ? "Enter the account's email address."
        : endProblem(fields.ends, "Choose when it ends.") || reasonProblem(fields.reason);
    write.set(problem ? { problem } : { problem: null, reviewing: true, notice: null, body: null });
  };
  const body = kept.body || {
    full_name: name, email, kind, plan_tier_code: plan,
    ends_at: fields.ends ? instant(fields.ends) : "", reason: (fields.reason || "").trim(),
  };
  const words = {
    done: (data) => `Set up: ${data.account?.email || body.email}, on ${planLabel(data.free_period?.plan_tier_code)} until ${utc(data.free_period?.ends_at)}. ${
      data.account?.link_sent === false ? "The link to set a password was not sent: open its record and use Resend Set-Up Link."
        : "A link to set a password was sent."}`,
    lost: "The answer was lost, so it may or may not have been set up. Press Send Again: if it was set up, the server says the address already has an account.",
    still: "The request before may still have set it up: check the list below.",
    discarded: "Not sent again. It may have been set up: check the list below before setting it up again.",
    refused: "The account was not set up.",
  };

  return (
    <form className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4" data-testid="admin-billing-free-periods-set-up"
          onSubmit={(event) => event.preventDefault()}>
      <div className="text-[14px] text-equinesync-graphite mb-1">Set Up Account</div>
      <div className="text-[14px] text-equinesync-graphite/70 mb-3">
        A new account for a facility or a trainer, free until the end you choose. A link to set its password goes to the
        address. The reason is kept in the billing log.
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label className={label} htmlFor="free-period-set-up-name">Name</label>
          <input id="free-period-set-up-name" className={input} value={fields.name || ""} maxLength={120}
                 disabled={locked || kept.reviewing} onChange={field("name")} />
        </div>
        <div>
          <label className={label} htmlFor="free-period-set-up-email">Email</label>
          <input id="free-period-set-up-email" type="email" className={input} value={fields.email || ""} maxLength={254}
                 disabled={locked || kept.reviewing} onChange={field("email")} />
        </div>
        <fieldset disabled={locked || kept.reviewing}>
          <legend className={label}>Set it up for</legend>
          {KINDS.map(([value, text]) => (
            <label key={value} className="block text-[14px] text-equinesync-graphite/85">
              <input type="radio" name="free-period-set-up-kind" value={value} checked={kind === value}
                     onChange={field("kind")} className="mr-2" />
              {text}
            </label>
          ))}
        </fieldset>
        <div>
          <label className={label} htmlFor="free-period-set-up-plan">Plan</label>
          <select id="free-period-set-up-plan" className={input} value={plan} disabled={locked || kept.reviewing} onChange={field("plan")}>
            {plans.map((code) => <option key={code} value={code}>{planLabel(code)}</option>)}
          </select>
        </div>
        <div>
          <label className={label} htmlFor="free-period-set-up-ends">Ends (UTC)</label>
          <input id="free-period-set-up-ends" type="datetime-local" step={60} className={input} value={fields.ends || ""}
                 disabled={locked || kept.reviewing} onChange={field("ends")} />
        </div>
        <div>
          <label className={label} htmlFor="free-period-set-up-reason">Reason</label>
          <input id="free-period-set-up-reason" className={input} value={fields.reason || ""} maxLength={500}
                 disabled={locked || kept.reviewing} onChange={field("reason")} />
        </div>
      </div>
      {kept.reviewing && (
        <div className="mt-3 text-[14px] text-equinesync-graphite/85">
          {planLabel(body.plan_tier_code)} for {body.email}, {body.kind === "trainer" ? "a trainer" : "a facility"}, ending {utc(body.ends_at)}.
        </div>
      )}
      <div className="mt-3">
        <Actions write={write} review={review} sendLabel="Set Up Account" words={words}
                 onSend={() => write.send(`${LIST}/set-up`, body, words)} />
      </div>
      <Problem text={kept.problem} />
      <Notice text={kept.notice} />
    </form>
  );
}

function SetUpLinkForm({ period, entry, onWrite, onChanged }) {
  const write = formWrite(`${period.id}|set-up-link`, entry, onWrite, onChanged);
  const { kept } = write;
  const review = () => write.set({ problem: null, reviewing: true, notice: null, body: null });
  const body = kept.body || {};
  const words = {
    done: (data) => (data.account?.link_sent === false ? "The link was not sent: the mail service did not take it. The link sent before still works. Try again later."
      : `A new link to set a password was sent to ${data.account?.email}.`),
    lost: "The answer was lost, so a link may or may not have been sent. Press Send Again: it sends a new link, and any sent before stops working.",
    still: "The request before may still have sent a link.",
    discarded: "Not sent again. A link may have been sent.",
    refused: "The link was not sent.",
  };
  return (
    <form className="mt-4 border-t border-equinesync-graphite/10 pt-3" data-testid="admin-billing-free-periods-set-up-link"
          onSubmit={(event) => event.preventDefault()}>
      <div className="text-[14px] text-equinesync-graphite mb-2">Resend Set-Up Link</div>
      <div className="text-[14px] text-equinesync-graphite/70">This account was set up here and has not set a password yet.</div>
      {kept.reviewing && (
        <div className="mt-3 text-[14px] text-equinesync-graphite/85">
          A new link to set a password goes to the account's address. The one sent before stops working.
        </div>
      )}
      <div className="mt-3">
        <Actions write={write} review={review} sendLabel="Resend Set-Up Link" words={words}
                 onSend={() => write.send(`${LIST}/${encodeURIComponent(period.id)}/set-up-link`, body, words)} />
      </div>
      <Notice text={kept.notice} />
    </form>
  );
}

function EndDateForm({ period, entry, onWrite, onChanged }) {
  const write = formWrite(`${period.id}|end-date`, entry, onWrite, onChanged);
  const { fields, locked, kept } = write;
  const field = (name) => (event) => write.set({ fields: { ...fields, [name]: event.target.value }, problem: null });
  const review = () => {
    const problem = endProblem(fields.ends, "Choose the new end.") || reasonProblem(fields.reason);
    write.set(problem ? { problem } : { problem: null, reviewing: true, notice: null, body: null });
  };
  const body = kept.body || { ends_at: fields.ends ? instant(fields.ends) : "", reason: (fields.reason || "").trim() };
  const words = {
    done: (data) => (data.noop ? `Nothing changed: it already ends ${utc(data.free_period?.ends_at)}.`
      : `${MOVED[data.change] || "The end moved, to"} ${utc(data.free_period?.ends_at)}.`),
    lost: "The answer was lost, so the end may or may not have moved. Press Send Again: it sends the same request, and if it moved nothing changes.",
    still: "The request before may still have moved the end: check the record.",
    discarded: "Not sent again. The end may have moved: check the record before moving it again.",
    refused: "The end was not moved.",
  };
  return (
    <form className="mt-4 border-t border-equinesync-graphite/10 pt-3" data-testid="admin-billing-free-periods-end-date"
          onSubmit={(event) => event.preventDefault()}>
      <div className="text-[14px] text-equinesync-graphite mb-2">Move Its End</div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label className={label} htmlFor={`free-period-new-end-${period.id}`}>New end (UTC)</label>
          <input id={`free-period-new-end-${period.id}`} type="datetime-local" step={60} className={input} value={fields.ends || ""}
                 disabled={locked || kept.reviewing} onChange={field("ends")} />
        </div>
        <div>
          <label className={label} htmlFor={`free-period-move-reason-${period.id}`}>Reason</label>
          <input id={`free-period-move-reason-${period.id}`} className={input} value={fields.reason || ""} maxLength={500}
                 disabled={locked || kept.reviewing} onChange={field("reason")} />
        </div>
      </div>
      {kept.reviewing && (
        <div className="mt-3 text-[14px] text-equinesync-graphite/85">
          {period.state === "in_force" ? `From ${utc(period.ends_at)} to ${utc(body.ends_at)}.`
            : `It reopens: its end, ${utc(period.ends_at)}, has passed. The new end is ${utc(body.ends_at)}.`}
        </div>
      )}
      <div className="mt-3">
        <Actions write={write} review={review} sendLabel="Send" words={words}
                 onSend={() => write.send(`${LIST}/${encodeURIComponent(period.id)}/end-date`, body, words)} />
      </div>
      <Problem text={kept.problem} />
      <Notice text={kept.notice} />
    </form>
  );
}

function EndForm({ period, entry, onWrite, onChanged }) {
  const write = formWrite(`${period.id}|end`, entry, onWrite, onChanged);
  const { fields, locked, kept } = write;
  const review = () => {
    const problem = reasonProblem(fields.reason);
    write.set(problem ? { problem } : { problem: null, reviewing: true, notice: null, body: null });
  };
  const body = kept.body || { reason: (fields.reason || "").trim() };
  const words = {
    done: (data) => (data.noop ? "Nothing changed: it had already ended."
      : "Ended now. If it was still the workspace's plan, the workspace is on the free plan."),
    lost: "The answer was lost, so it may or may not have ended. Press Send Again: it sends the same request, and if it ended nothing changes.",
    still: "The request before may still have ended it: check the record.",
    discarded: "Not sent again. It may have ended: check the record.",
    refused: "The free period was not ended.",
  };
  return (
    <form className="mt-4 border-t border-equinesync-graphite/10 pt-3" data-testid="admin-billing-free-periods-end"
          onSubmit={(event) => event.preventDefault()}>
      <div className="text-[14px] text-equinesync-graphite mb-2">End It Now</div>
      <label className={label} htmlFor={`free-period-end-reason-${period.id}`}>Reason</label>
      <input id={`free-period-end-reason-${period.id}`} className={input} value={fields.reason || ""} maxLength={500}
             disabled={locked || kept.reviewing}
             onChange={(event) => write.set({ fields: { ...fields, reason: event.target.value }, problem: null })} />
      {kept.reviewing && (
        <div className="mt-3 text-[14px] text-equinesync-graphite/85">
          {period.state === "in_force" ? `It ends now, not at ${utc(period.ends_at)}.`
            : `Its end, ${utc(period.ends_at)}, has already passed. This records it as ended now.`}
        </div>
      )}
      <div className="mt-3">
        <Actions write={write} review={review} sendLabel="End It Now" words={words}
                 onSend={() => write.send(`${LIST}/${encodeURIComponent(period.id)}/end`, body, words)} />
      </div>
      <Problem text={kept.problem} />
      <Notice text={kept.notice} />
    </form>
  );
}

function Record({ id, writer, writes, onWrite, changes, onChanged, onClose }) {
  const [read, setRead] = useState(null);
  const [reloads, setReloads] = useState(0);
  const title = useAdminPanelFocus(id);
  useEffect(() => {
    let current = true;  // an answer about the record read before is dropped
    api.get(`${LIST}/${encodeURIComponent(id)}`)
      .then((r) => { if (current) setRead({ id, data: r.data }); })
      .catch((e) => { if (current) setRead({ id, error: adminReadError(e, "Could not load the free period.") }); });
    return () => { current = false; };
  }, [id, reloads, changes]);
  const shown = read && read.id === id ? read : null;
  const period = shown?.data?.free_period;
  const th = "text-left text-[14px] uppercase tracking-wider text-equinesync-graphite/70 font-medium px-3 py-2";
  const td = "px-3 py-2 text-[14px] text-equinesync-graphite/85 align-top";

  return (
    <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4" data-testid="admin-billing-free-periods-detail">
      <div className="flex items-center justify-between mb-2">
        <h2 ref={title} tabIndex={-1} className="text-[14px] font-medium text-equinesync-graphite outline-none">
          {period ? `${planLabel(period.plan_tier_code)} · ${holderOf(period)}` : id}
        </h2>
        <button type="button" className="text-[14px] underline" onClick={onClose}>Close</button>
      </div>
      {!shown && <div className="text-[14px] text-equinesync-graphite/70">Loading…</div>}
      {shown?.error && (
        <div>
          <Problem text={shown.error} />
          <button type="button" className={`${button} mt-2`} onClick={() => { setRead(null); setReloads((n) => n + 1); }}>Try again</button>
        </div>
      )}
      {period && (
        <>
          <div className="text-[14px] text-equinesync-graphite/85">{said(period)}</div>
          {ended(period) && period.comp_end_reason && (
            <div className="text-[14px] text-equinesync-graphite/70">Why it was ended: {period.comp_end_reason}</div>
          )}
          <div className="mt-1 text-[14px] text-equinesync-graphite/85">
            Given by {period.comped_by || "an administrator"} on {utc(period.comped_at)}
            {period.owner_user_id && period.owner_user_id !== period.barn_id ? ` · held by user ${period.owner_user_id}` : ""}
          </div>
          {period.comp_reason && <div className="text-[14px] text-equinesync-graphite/70">Why: {period.comp_reason}</div>}
          {period.payment_gate_note && (
            <div className="mt-3 rounded-lg border border-equinesync-graphite/15 bg-equinesync-frost px-3 py-2 text-[14px] text-equinesync-graphite"
                 data-testid="admin-billing-free-periods-gate-note">{period.payment_gate_note}</div>
          )}
          {period.payment_gate_covers === null && (
            <div className="mt-3 text-[14px] text-equinesync-graphite/70">Whether the payment gate covers this account could not be read.</div>
          )}
          <div className="mt-4 text-[14px] text-equinesync-graphite/70 mb-1">History</div>
          <AdminTableScroll label="Free period history">
            <table className="w-full">
              <thead><tr><th className={th}>When</th><th className={th}>What</th><th className={th}>End</th><th className={th}>By</th><th className={th}>Reason</th></tr></thead>
              <tbody>
                {(shown.data.history || []).length === 0 && <tr><td className={td} colSpan={5}>No entries.</td></tr>}
                {(shown.data.history || []).map((step) => (
                  <tr key={step.id} className="border-t border-equinesync-graphite/10">
                    <td className={td}>{utc(step.created_at)}</td>
                    <td className={td}>{STEPS[step.action] || step.action}</td>
                    <td className={td}>{step.previous_ends_at && step.previous_ends_at !== step.ends_at
                      ? `${utc(step.previous_ends_at)} → ${utc(step.ends_at)}` : utc(step.ends_at)}</td>
                    <td className={td}>{step.performed_by || ""}</td>
                    <td className={td}>{step.reason || ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </AdminTableScroll>
          {shown.data.history_complete === false && (
            <div className="mt-2 text-[14px] text-equinesync-graphite/70">Only the first 500 entries are shown.</div>
          )}
          {writer && ended(period) && writes[`${period.id}|end`]?.notice && (
            <div className="mt-3"><Notice text={writes[`${period.id}|end`].notice} /></div>
          )}
          {writer && !ended(period) && period.state === "in_force" && shown.data.set_up_link_pending === true && (
            <SetUpLinkForm key={`${period.id}|set-up-link`} period={period} entry={writes[`${period.id}|set-up-link`]}
                           onWrite={onWrite} onChanged={onChanged} />
          )}
          {writer && !ended(period) && (
            <>
              <EndDateForm key={`${period.id}|end-date`} period={period} entry={writes[`${period.id}|end-date`]}
                           onWrite={onWrite} onChanged={onChanged} />
              <EndForm key={`${period.id}|end`} period={period} entry={writes[`${period.id}|end`]}
                       onWrite={onWrite} onChanged={onChanged} />
            </>
          )}
        </>
      )}
    </div>
  );
}

export default function FreePeriodsTab({ writes, onWrite, changes, onChanged }) {
  const { user } = useAuth() || {};
  const writer = hasPlatformRole(user, "super_admin");
  const [state, setState] = useState("");
  // The cursors of the pages read so far, the first page's being none; the last is the page shown.
  const [pages, setPages] = useState([null]);
  const [list, setList] = useState(null);
  const [reloads, setReloads] = useState(0);
  const [selected, setSelected] = useState(null);
  const cursor = pages[pages.length - 1];

  useEffect(() => {
    let current = true;  // a list answer older than the latest read is dropped
    const params = new URLSearchParams({ limit: String(PAGE) });
    if (state) params.set("state", state);
    if (cursor) params.set("cursor", cursor);
    api.get(`${LIST}?${params.toString()}`)
      .then((r) => { if (current) setList({ items: r.data.items || [], next: r.data.next_cursor || null }); })
      .catch((e) => {
        if (!current) return;
        setList(e?.response?.status === 404 ? { off: true } : { error: adminReadError(e, "Could not load the free periods.") });
      });
    return () => { current = false; };
  }, [state, cursor, reloads, changes]);

  if (list?.off) {
    return (
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 text-[14px] text-equinesync-graphite/85"
           data-testid="admin-billing-free-periods-off">
        Free periods are switched off on this server (FINANCE_FEATURES=free_period). Nothing here can be read or given.
      </div>
    );
  }
  const items = list?.items || [];
  const th = "text-left text-[14px] uppercase tracking-wider text-equinesync-graphite/70 font-medium px-4 py-3";
  const td = "px-4 py-3 text-[14px] text-equinesync-graphite/85 align-top";

  return (
    <div data-testid="admin-billing-free-periods">
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[180px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1" htmlFor="free-period-state">State</label>
          <select id="free-period-state" value={state} className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
                  onChange={(event) => { setPages([null]); setState(event.target.value); }}>
            {STATES.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </div>
        <div className="text-[14px] text-equinesync-graphite/70 ml-auto max-w-md">
          Newest end first. Ends are shown in UTC.
        </div>
      </div>

      {/* Shown once the list has answered without saying the switch is off, and kept when a later read fails, so a
          write's answer or its lost-answer state is not hidden by a list read. */}
      {writer && !list?.off && (list || writes.grant?.busy || writes.grant?.unknown || writes.grant?.notice) && (
        <GrantForm entry={writes.grant} onWrite={onWrite} onChanged={onChanged} />
      )}
      {writer && !list?.off && (list || writes["set-up"]?.busy || writes["set-up"]?.unknown || writes["set-up"]?.notice) && (
        <SetUpForm entry={writes["set-up"]} onWrite={onWrite} onChanged={onChanged} />
      )}
      {!writer && (
        <div className="mb-4 text-[14px] text-equinesync-graphite/70" data-testid="admin-billing-free-periods-read-only">
          Only a super admin can give, change or end a free period, or set up an account.
        </div>
      )}

      {list?.error && (
        <div className="mb-4">
          <Problem text={list.error} />
          <button type="button" className={`${button} mt-2`} onClick={() => { setList(null); setReloads((n) => n + 1); }}>Try again</button>
        </div>
      )}
      {!list && <div className="text-[14px] text-equinesync-graphite/70 mb-4">Loading…</div>}

      {list && !list.error && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden mb-4">
          {items.length === 0 ? (
            <div className="p-10 text-center text-[14px] text-equinesync-graphite/70">No free periods match.</div>
          ) : (
            <AdminTableScroll label="Free periods table">
              <table className="w-full">
                <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
                  <tr><th className={th}>Holder</th><th className={th}>Plan</th><th className={th}>Ends</th><th className={th}>State</th><th className={th}>Given</th></tr>
                </thead>
                <tbody>
                  {items.map((period) => (
                    <tr key={period.id} className="border-b border-equinesync-graphite/5 last:border-b-0 hover:bg-equinesync-frost">
                      <td className={td}>
                        <AdminRowOpen record={period.id} onOpen={() => setSelected(period.id)}
                                      label={`${holderOf(period)}, ${planLabel(period.plan_tier_code)}, ${stateLabel(period)}`}>
                          <span className="underline">{holderOf(period)}</span>
                        </AdminRowOpen>
                        <div className="text-[14px] text-equinesync-graphite/70 font-mono">{period.id}</div>
                      </td>
                      <td className={td}>{planLabel(period.plan_tier_code)}</td>
                      <td className={`${td} whitespace-nowrap`}>{utc(period.ends_at)}</td>
                      <td className={td}>{stateLabel(period)}</td>
                      <td className={td}>{utc(period.comped_at)}<div className="text-[14px] text-equinesync-graphite/70">{period.comped_by || ""}</div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </AdminTableScroll>
          )}
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-end gap-2 text-[14px]">
            <button type="button" className={button} disabled={pages.length === 1}
                    onClick={() => setPages((all) => all.slice(0, -1))}>Previous</button>
            <button type="button" className={button} disabled={!list.next}
                    onClick={() => setPages((all) => [...all, list.next])}>Next</button>
          </div>
        </div>
      )}

      {selected && (
        <Record id={selected} writer={writer} writes={writes} onWrite={onWrite} changes={changes}
                onChanged={onChanged} onClose={() => setSelected(null)} />
      )}
    </div>
  );
}
