import React, { useCallback, useEffect, useRef, useState } from "react";
import { BookUser } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../../lib/api";
import { Card, StatusPill } from "../../components/Primitives";
import { ProviderPlanLink } from "../../components/ProviderPlanOffer";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { APPEAL_RULES, CATEGORY_LABEL, FIELDS, LISTING_STATE, OWN_LISTING, VERSION_STATUS, labelOf, refusal, switchedOff, valueWords } from "./directoryShared";
import { AppealForm, AppealStatus, appealShape } from "./AppealParts";

// FF-27-R001, R003, R011: a provider's own directory listing. The private draft, the version waiting for review,
// the reviewer's feedback and the published version are shown apart, and a refused save never touches what is
// published (core/provider_directory.py: only a reviewer's publish changes the listing's public fields). The card
// stays away until GET /service-provider/directory/listing answers: 404 while PROVIDER_FEATURES omits `directory`.
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";
const SMALL = "text-sm text-equine-inkMuted";

const blankForm = () => Object.fromEntries(FIELDS.map((field) => [field.name, { value: "", public: field.name === "display_name" }]));
const joinList = (name, items) => items.join(name === "services" ? "\n" : ", ");
export const formFrom = (fields) => {
  const form = blankForm();
  for (const field of FIELDS) {
    const entry = fields?.[field.name];
    if (!entry || typeof entry !== "object") continue;
    const value = field.list ? (Array.isArray(entry.value) ? joinList(field.name, entry.value) : "") : (typeof entry.value === "string" ? entry.value : "");
    form[field.name] = { value, public: field.name === "display_name" || entry.public === true };
  }
  return form;
};
const splitList = (name, text) => (name === "service_area_states" ? text.split(/[\s,]+/) : text.split("\n"));
// The whole field set the server stores: every save replaces the draft, so an empty field is left out (dropped).
export const fieldsFrom = (form) => {
  const out = {};
  for (const field of FIELDS) {
    const { value, public: shown } = form[field.name];
    if (field.list) {
      const items = splitList(field.name, value).map((item) => item.trim()).filter(Boolean);
      if (items.length) out[field.name] = { value: items, public: shown };
    } else if (value.trim()) {
      out[field.name] = { value: value.trim(), public: field.name === "display_name" ? true : shown };
    }
  }
  return out;
};
const sameFields = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// The form starts from the saved draft, else from the newest version (a save makes a new draft from it).
const seedOf = (own) => {
  const versions = own?.versions || [];
  const source = versions.find((row) => row.status === "draft") || versions.find((row) => row.fields && typeof row.fields === "object");
  return formFrom(source?.fields);
};
const validShape = (data) => Boolean(data) && typeof data === "object" && Array.isArray(data.versions)
  && (data.listing === null || (typeof data.listing === "object" && !Array.isArray(data.listing)));

const STATE_WORDS = {
  unlisted: "Not shown in search. It is shown once a platform reviewer publishes a version you send.",
  listed: "Shown in search to signed-in EquineSync users, with only the fields you marked public in the published version.",
  withdrawn: "Withdrawn, so it is not shown in search. Send a version for review to opt in again; it is shown again once a reviewer publishes it.",
  restricted: "A platform reviewer restricted this listing, so it is not shown in search. A reviewer can't publish a new version while the restriction is in force.",
};
// Sending a version opts in again (core/provider_directory.py submit clears `withdrawn`), but the state stays
// "withdrawn", out of search, until a reviewer publishes a version.
const stateWords = (listing, waiting, stateLabel) => {
  if (listing.state === "withdrawn" && !listing.withdrawn) {
    return waiting
      ? "Withdrawn, so it is not shown in search. You opted in again by sending a version for review: it is shown again once a reviewer publishes it."
      : "Withdrawn, so it is not shown in search. You opted in again by sending a version for review; it is shown again once a reviewer publishes a version you send.";
  }
  return STATE_WORDS[listing.state] || `This listing is ${stateLabel.toLowerCase()}.`;
};
// A published listing is never "unlisted" (core lift() and publish), so that state takes the general line.
const PUBLISHED_HIDDEN = {
  withdrawn: "Not shown in search now: the listing is withdrawn.",
  restricted: "Not shown in search while the listing is restricted.",
};

// FF-27-R001 (the founder, 24 Dec 2026): a listing is for providers on the Provider plan, the trial included. The server
// says so in `on_provider_plan` and words it in `plan_words`; an answer without them (an older server) reads as on it.
const PLAN_FALLBACK = "A directory listing is for providers on the Provider plan, the trial included.";
const offPlanOf = (own) => own?.on_provider_plan === false;
const planWordsOf = (own) => (typeof own?.plan_words === "string" && own.plan_words.trim() ? own.plan_words : PLAN_FALLBACK);

// After a 409 the listing is read again, and that read's own answer decides which of these follows the server's words.
const READ_AGAIN = "Your listing was read again; this is where it stands now.";
const NOT_READ_AGAIN = "Your listing could not be read again, so what is shown may be out of date.";

function FieldValues({ values, testid }) {
  const shown = FIELDS.filter((field) => values && values[field.name] !== undefined);
  if (!shown.length) return null;
  return (
    <dl className="grid gap-1 mt-2" data-testid={testid}>
      {shown.map((field) => (
        <div key={field.name} className="text-sm break-words">
          <dt className="inline text-equine-inkMuted">{field.label}: </dt>
          <dd className="inline text-equine-ink">{valueWords(values[field.name])}</dd>
        </div>
      ))}
    </dl>
  );
}

// A version's fields with whether each is shown in search, in words.
function VersionFields({ fields, testid }) {
  const shown = FIELDS.filter((field) => fields && fields[field.name] && typeof fields[field.name] === "object");
  if (!shown.length) return null;
  return (
    <dl className="grid gap-1 mt-2" data-testid={testid}>
      {shown.map((field) => (
        <div key={field.name} className="text-sm break-words">
          <dt className="inline text-equine-inkMuted">{field.label}: </dt>
          <dd className="inline text-equine-ink">{valueWords(fields[field.name].value)}</dd>
          <span className="text-equine-inkMuted"> ({fields[field.name].public ? "public" : "private"})</span>
        </div>
      ))}
    </dl>
  );
}

export default function ProviderDirectoryListingCard() {
  const [own, setOwn] = useState(null);
  const [available, setAvailable] = useState(false);
  const [failed, setFailed] = useState(false);
  const [form, setForm] = useState(blankForm);
  const [working, setWorking] = useState(null);
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const [notice, setNotice] = useState(null);
  const [appealing, setAppealing] = useState(false);   // FF-27-R011: the appeal form of the restriction in force
  const [appealText, setAppealText] = useState("");
  const [appealNotice, setAppealNotice] = useState(null);
  const loaded = useRef(false);   // the card shows only after the server has answered once
  // One request at a time, even between two taps in the same frame: a save, a send, a withdrawal (each with the read
  // that follows it) or Try again's read. Every read after the first is sent inside that turn, and the first is alone
  // because the card shows nothing until it answers. So no two of the listing's reads are out together, and none can
  // answer after a later one. A new caller of load() must hold the turn too.
  const busy = useRef(false);
  const { capture, requestConfig } = useOperationalContext(() => {
    setOwn(null); setAvailable(false); loaded.current = false; busy.current = false; setWorking(null);
  });

  // Answers true when the listing was read and false when the read failed. It answers nothing when no card is left
  // to say either on: the card went, or the sign-in changed meanwhile.
  const load = useCallback(async (reseed = false) => {
    const current = capture();
    try {
      const { data } = await api.get(OWN_LISTING, requestConfig);
      if (!current()) return undefined;
      if (!validShape(data)) { if (loaded.current) setFailed(true); return false; }   // not this route's answer
      const first = !loaded.current;
      loaded.current = true;
      setOwn(data); setAvailable(true); setFailed(false);
      setNotice((before) => (before?.words ? `${before.words} ${READ_AGAIN}` : before));   // a notice that waited for this
      if (first || reseed) setForm(seedOf(data));
      return true;
    } catch (error) {
      if (!current()) return undefined;
      const status = error?.response?.status;
      // Switched off, or not a provider: the card goes. A failed first load says nothing about the switch.
      if (switchedOff(error) || status === 403) { loaded.current = false; setAvailable(false); return undefined; }
      if (loaded.current) setFailed(true);
      return false;
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  // What a refusal leaves: the server's words; on a 409 the listing is read again and the form keeps what was typed.
  const refused = async (error, fallback) => {
    if (switchedOff(error)) { loaded.current = false; setAvailable(false); return; }
    const words = refusal(error, fallback);
    if (error?.response?.status === 409) {
      const read = await load(false);
      if (read === true) setNotice(`${words} ${READ_AGAIN}`);
      else if (read === false) setNotice({ words });   // waits: the next read that brings the listing says so
      return;
    }
    setNotice(words);
  };

  const run = async (kind, send, done, fallback) => {
    if (busy.current) return;
    const current = capture();
    busy.current = true; setWorking(kind); setNotice(null);
    try {
      await send();
      if (!current()) return;
      done();
      await load(true);
    } catch (error) {
      if (current()) await refused(error, fallback);
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  // Try again takes the same turn a write takes. It keeps the notice: a refusal may be waiting for this read.
  const again = async () => {
    if (busy.current) return;
    const current = capture();
    busy.current = true; setWorking("read");
    try {
      await load(false);
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  // FF-27-R011: the one written appeal of the restriction in force. It takes the same turn a write takes, and the read
  // after it keeps the draft form as typed. A 409 (appealed already, or lifted meanwhile) reads the listing again.
  const sendAppeal = async (event) => {
    event.preventDefault();
    if (busy.current || !appealText.trim()) return;
    const current = capture();
    busy.current = true; setWorking("appeal"); setAppealNotice(null);
    try {
      await api.post(`${OWN_LISTING}/appeal`, { text: appealText.trim() }, requestConfig);
      if (!current()) return;
      setAppealing(false); setAppealText("");
      toast.success("Appeal sent. A platform admin who didn't restrict your listing decides it.");
      await load(false);
    } catch (error) {
      if (!current()) return;
      if (switchedOff(error)) { loaded.current = false; setAvailable(false); return; }
      const words = refusal(error, "The appeal could not be sent. Try again.");
      if (error?.response?.status === 409) {
        const read = await load(false);
        if (read === undefined) return;
        setAppealing(false);
        setAppealNotice(`${words} ${read ? READ_AGAIN : NOT_READ_AGAIN}`);
        return;
      }
      setAppealNotice(words);
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  const fields = fieldsFrom(form);
  const save = (event) => {
    event.preventDefault();
    if (!fields.display_name) return;
    run("save", () => api.put(`${OWN_LISTING}/draft`, { fields }, requestConfig),
      () => toast.success("Draft saved. It is not sent for review until you send it."),
      "The draft could not be saved. Try again.");
  };
  const submit = () => run("submit", () => api.post(`${OWN_LISTING}/submit`, {}, requestConfig),
    () => toast.success("Sent for review. The reviewer's decision will show on this card."),
    "The draft could not be sent for review. Try again.");
  const withdraw = () => run("withdraw", () => api.post(`${OWN_LISTING}/withdraw`, {}, requestConfig),
    () => { setConfirmWithdraw(false); toast.success("Your listing is withdrawn from search."); },
    "The listing could not be withdrawn. Try again.");

  if (!available || !own) return null;
  const listing = own.listing;
  const versions = own.versions || [];
  const draft = versions.find((row) => row.status === "draft");
  const waiting = versions.find((row) => row.status === "submitted");
  const published = listing?.published_version_id ? versions.find((row) => row.id === listing.published_version_id) : null;
  const decided = versions.find((row) => row.decision && typeof row.decision === "object");
  const offPlan = offPlanOf(own);
  // Off the plan a published listing keeps its state, but search doesn't show it (core/provider_directory.py).
  const hiddenOffPlan = offPlan && listing?.state === "listed";
  const [tone, stateLabel] = hiddenOffPlan ? ["warning", LISTING_STATE.unlisted[1]]
    : listing ? labelOf(LISTING_STATE, listing.state) : ["neutral", "No listing"];
  const dirty = !draft || !sameFields(fields, fieldsFrom(formFrom(draft.fields)));
  const set = (name, key) => (event) => {
    const value = key === "public" ? event.target.checked : event.target.value;
    setForm((before) => ({ ...before, [name]: { ...before[name], [key]: value } }));
  };
  const restrictions = (listing?.restrictions || []).filter((row) => row && typeof row === "object");

  return (
    <Card hover={false} className="mb-10" data-testid="provider-directory-listing">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-2">
        <div className="flex items-center gap-2">
          <BookUser className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Directory listing</h2>
        </div>
        <StatusPill tone={tone} data-testid="provider-directory-listing-state">{stateLabel}</StatusPill>
      </div>
      <p className={`${SMALL} mb-4`}>
        Signed-in EquineSync users can search the provider directory. Only the fields you mark to show in search appear there,
        and only after a platform reviewer publishes the version you send. Your listing holds only what you write here, never
        your horses, clients or records.
      </p>
      {failed && (
        <p className="text-sm text-equine-clay mb-4" data-testid="provider-directory-listing-failed">
          Your listing could not be loaded. <button type="button" className="underline" disabled={Boolean(working)} onClick={again}>Try again</button>
        </p>
      )}

      <section className="mb-4" data-testid="provider-directory-state">
        {listing ? (
          <>
            <p className={SMALL} data-testid="provider-directory-state-words">{hiddenOffPlan ? planWordsOf(own) : stateWords(listing, waiting, stateLabel)}</p>
            {listing.withdrawn && listing.state !== "withdrawn" && (
              <p className={`${SMALL} mt-1`} data-testid="provider-directory-withdrawn-flag">This listing is withdrawn. Send a version for review to opt in again.</p>
            )}
            {CATEGORY_LABEL[listing.category] && <p className={`${SMALL} mt-1`}>Listed as: {CATEGORY_LABEL[listing.category]} (from your account's role).</p>}
          </>
        ) : (
          <p className={SMALL} data-testid="provider-directory-none">
            You have no listing. Save a draft to start one; nothing is shown in search until a platform reviewer publishes a version you send.
          </p>
        )}
        {offPlan && !hiddenOffPlan && <p className={`${SMALL} mt-1`} data-testid="provider-directory-plan">{planWordsOf(own)}</p>}
        {offPlan && <ProviderPlanLink testid="provider-directory-plan-link" />}
        {restrictions.length > 0 && (
          <ul className="space-y-2 mt-3">
            {restrictions.map((row, index) => (
              <li key={`${row.at}-${index}`} className="border border-equine-graphite/30 rounded-lg p-3" data-testid={`provider-directory-restriction-${index}`}>
                <div className="flex items-center justify-between gap-3 flex-wrap">
                  <div className="text-sm text-equine-ink">Restriction{row.at ? ` from ${fmtDate(row.at)}` : ""}</div>
                  <StatusPill tone={row.state === "active" ? "critical" : "neutral"}>{row.state === "active" ? "In force" : "Lifted"}</StatusPill>
                </div>
                {row.notice && <p className={`${SMALL} mt-1 break-words`}>Notice from the reviewer: {row.notice}</p>}
                {row.state !== "active" && row.lifted_at && <p className={`${SMALL} mt-1`}>Lifted {fmtDate(row.lifted_at)}</p>}
                {appealShape(row.appeal) && <AppealStatus appeal={row.appeal} kind="restriction" testid={`provider-directory-appeal-${index}`} />}
                {/* Only a server that sends `appeal` (null until one is sent) takes an appeal. */}
                {row.state === "active" && row.appeal === null && listing?.state === "restricted" && !appealing && (
                  <button type="button" className="text-sm underline text-equine-inkMuted mt-2" disabled={Boolean(working)}
                    onClick={() => { setAppealing(true); setAppealNotice(null); }} data-testid="provider-directory-appeal-open">
                    Appeal Restriction
                  </button>
                )}
                {row.state === "active" && row.appeal === null && appealing && (
                  <AppealForm rules={APPEAL_RULES.restriction} text={appealText} onText={setAppealText} onSend={sendAppeal}
                    onCancel={() => { setAppealing(false); setAppealNotice(null); }} working={Boolean(working)} sending={working === "appeal"}
                    notice={appealNotice} testid="provider-directory-appeal-form" />
                )}
              </li>
            ))}
          </ul>
        )}
        {appealNotice && !appealing && (
          <p className="text-sm text-equine-clay mt-2" role="status" data-testid="provider-directory-appeal-notice">{appealNotice}</p>
        )}
      </section>

      {listing?.published_version_id && (
        <section className="mb-4 border-t border-equine-graphite/30 pt-4" data-testid="provider-directory-published">
          <h3 className="text-sm text-equine-ink">Published version{published ? ` (version ${published.number})` : ""}</h3>
          <p className={`${SMALL} mt-1`}>
            {hiddenOffPlan ? "Not shown in search while you're not on the Provider plan."
              : listing.state === "listed"
              ? "What search shows: the fields you marked public, and nothing else."
              : PUBLISHED_HIDDEN[listing.state] || "Not shown in search now."}
          </p>
          <FieldValues values={listing.public_fields} testid="provider-directory-published-fields" />
        </section>
      )}

      {waiting && (
        <section className="mb-4 border-t border-equine-graphite/30 pt-4" data-testid="provider-directory-submitted">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <h3 className="text-sm text-equine-ink">Sent for review (version {waiting.number})</h3>
            <StatusPill tone="warning">{VERSION_STATUS.submitted[1]}</StatusPill>
          </div>
          {waiting.submitted_at && <p className={`${SMALL} mt-1`}>Waiting since {fmtDate(waiting.submitted_at)}. A version sent for review can't be changed.</p>}
          <VersionFields fields={waiting.fields} testid="provider-directory-submitted-fields" />
        </section>
      )}

      {decided && (
        <section className="mb-4 border-t border-equine-graphite/30 pt-4" data-testid="provider-directory-feedback">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <h3 className="text-sm text-equine-ink">Reviewer's feedback (version {decided.number})</h3>
            <StatusPill tone={decided.decision.decision === "publish" ? "success" : "critical"}>
              {decided.decision.decision === "publish" ? "Published" : "Not published"}
            </StatusPill>
          </div>
          {decided.decision.at && <p className={`${SMALL} mt-1`}>Decided {fmtDate(decided.decision.at)}</p>}
          {decided.decision.reason && <p className="text-sm text-equine-ink mt-1 break-words whitespace-pre-wrap">{decided.decision.reason}</p>}
        </section>
      )}

      <form onSubmit={save} className="border-t border-equine-graphite/30 pt-4 grid gap-3" data-testid="provider-directory-draft-form">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <h3 className="text-sm text-equine-ink">Your private draft</h3>
          {draft && <StatusPill tone="neutral">{VERSION_STATUS.draft[1]}</StatusPill>}
        </div>
        <p className={SMALL}>
          Mark each field you want shown in search; the rest stay private. Saving replaces the whole draft, and a field left
          empty is dropped from it.{draft?.updated_at ? ` Last saved ${fmtDate(draft.updated_at)}.` : ""}
        </p>
        {FIELDS.map((field) => (
          <div key={field.name} className="grid gap-1">
            <label className={SMALL} htmlFor={`directory-field-${field.name}`}>
              {field.name === "services" ? "Services, one per line"
                : field.name === "service_area_states" ? "Service area: two-letter state codes, separated by commas"
                : field.label}
            </label>
            {field.long || field.name === "services" ? (
              <textarea id={`directory-field-${field.name}`} className={FIELD} rows={3} maxLength={field.limit}
                value={form[field.name].value} onChange={set(field.name, "value")} disabled={Boolean(working)} />
            ) : (
              <input id={`directory-field-${field.name}`} className={FIELD} maxLength={field.limit}
                value={form[field.name].value} onChange={set(field.name, "value")} disabled={Boolean(working)} />
            )}
            {field.name === "display_name" ? (
              <span className={SMALL}>Always shown in search.</span>
            ) : (
              <label className={`${SMALL} flex items-center gap-2`}>
                <input type="checkbox" checked={form[field.name].public} onChange={set(field.name, "public")} disabled={Boolean(working)}
                  aria-label={`Show ${field.label.toLowerCase()} in search`} />
                Show in search
              </label>
            )}
          </div>
        ))}
        {notice && (
          <p className="text-sm text-equine-clay" role="status" data-testid="provider-directory-notice">
            {notice.words ? `${notice.words} ${NOT_READ_AGAIN}` : notice}
          </p>
        )}
        <div className="flex gap-3 flex-wrap items-center">
          <button type="submit" className="btn-primary" disabled={!fields.display_name || Boolean(working)} data-testid="provider-directory-save">
            {working === "save" ? "Saving..." : "Save draft"}
          </button>
          <button type="button" className="btn-secondary" onClick={submit} data-testid="provider-directory-submit"
            disabled={!draft || dirty || Boolean(waiting) || offPlan || Boolean(working)}>
            {working === "submit" ? "Sending..." : "Send for review"}
          </button>
        </div>
        {draft && dirty && !waiting && <p className={SMALL} data-testid="provider-directory-unsaved">Save your changes before sending the draft for review.</p>}
        {offPlan && draft && !dirty && !waiting && (
          <p className={SMALL} data-testid="provider-directory-plan-send">You can send your draft for review once you're on the Provider plan.</p>
        )}
        {!draft && !waiting && (
          <p className={SMALL} data-testid="provider-directory-no-draft">
            {listing?.withdrawn
              ? "There is no draft to send: withdrawing marks any draft withdrawn. Save a draft, then send it for review to opt in again."
              : "There is no draft to send. Save a draft first."}
          </p>
        )}
        {waiting && <p className={SMALL} data-testid="provider-directory-one-waiting">One version is already waiting for review. You can keep working on your draft and send it once that one is decided.</p>}
      </form>

      {listing && !listing.withdrawn && (
        <div className="border-t border-equine-graphite/30 pt-4 mt-4" data-testid="provider-directory-withdraw-area">
          {!confirmWithdraw ? (
            <button type="button" className="text-sm underline text-equine-inkMuted" disabled={Boolean(working)}
              onClick={() => setConfirmWithdraw(true)} data-testid="provider-directory-withdraw">
              Withdraw from search
            </button>
          ) : (
            <div className="grid gap-2" data-testid="provider-directory-withdraw-confirm-box">
              <p className={SMALL} data-testid="provider-directory-withdraw-words">
                {listing.state === "listed"
                  ? "This takes your listing out of search now and withdraws any draft or version waiting for review (they are kept, marked withdrawn). It stays out of search until you send a version for review and a reviewer publishes it."
                  : "Your listing is not shown in search now, so nothing changes there. This withdraws any draft or version waiting for review (they are kept, marked withdrawn), and the listing is shown in search only after you send a version for review and a reviewer publishes it."}
              </p>
              <div className="flex gap-3 items-center">
                <button type="button" className="btn-secondary" disabled={Boolean(working)} onClick={withdraw} data-testid="provider-directory-withdraw-confirm">
                  {working === "withdraw" ? "Withdrawing..." : "Withdraw now"}
                </button>
                <button type="button" className="text-sm underline text-equine-inkMuted" disabled={Boolean(working)}
                  onClick={() => setConfirmWithdraw(false)}>Keep it</button>
              </div>
            </div>
          )}
        </div>
      )}

      {versions.length > 0 && (
        <details className="mt-4" data-testid="provider-directory-history">
          <summary className={`${SMALL} cursor-pointer`}>Every version ({versions.length})</summary>
          <ul className="space-y-2 mt-2">
            {versions.map((row) => {
              const [rowTone, rowLabel] = labelOf(VERSION_STATUS, row.status);
              return (
                <li key={row.id} className="border border-equine-graphite/30 rounded-lg p-3" data-testid={`provider-directory-version-${row.id}`}>
                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="text-sm text-equine-ink">Version {row.number}</div>
                    <StatusPill tone={rowTone}>{rowLabel}</StatusPill>
                  </div>
                  {row.decision?.reason && <p className={`${SMALL} mt-1 break-words`}>Reviewer's feedback: {row.decision.reason}</p>}
                  <VersionFields fields={row.fields} testid={`provider-directory-version-fields-${row.id}`} />
                </li>
              );
            })}
          </ul>
        </details>
      )}
    </Card>
  );
}
