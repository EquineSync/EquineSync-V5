// #1597: the emergency veterinary care clause a barn or a trainer fills in and its clients approve
// (backend/core/emergency_care_clause.py, routes/emergency_care_clause.py; behind CARE_EMERGENCY_CLAUSE_ENABLED).
import { api } from "./api";

export const CLAUSE_PAGE = "/emergency-care-clause";

// The yes/no blanks, each naming the paragraph it changes. Nothing is chosen for a barn or trainer until they choose.
// "Not listed as excluded" (paragraph 3) is offered only while owners can list approved and excluded vets (#1588, the
// read says exclude_choice_offered); otherwise it is sent as left out, and the server refuses it.
export const CLAUSE_CHOICES = [
  { key: "alternate_contact", label: "Name the owner's alternate contact", where: "paragraphs 2 and 3" },
  { key: "include_euthanasia", label: "Include the humane-euthanasia paragraph", where: "paragraph 4" },
  { key: "gross_negligence_exception", label: "Except gross negligence and willful misconduct from your protection", where: "paragraph 7" },
  { key: "default_after_sale", label: "Use your default limit after a sale, until the new owner records instructions", where: "paragraph 8" },
  { key: "printed_copy", label: "A printed copy of the instructions counts if EquineSync is unavailable", where: "paragraph 9" },
];
export const EXCLUDE_CHOICE = {
  key: "exclude_listed_providers", label: "Another vet may be called only if the owner hasn't listed them as excluded", where: "paragraph 3",
};
// The choices in the clause's order: paragraph 3's sits after the alternate contact's (paragraphs 2 and 3).
export const choicesFor = (offered) => (offered ? [CLAUSE_CHOICES[0], EXCLUDE_CHOICE, ...CLAUSE_CHOICES.slice(1)] : CLAUSE_CHOICES);
export const APPROVER_CHOICES = [
  { key: "owner", label: "Barn owner" }, { key: "manager", label: "Barn manager" }, { key: "trainers", label: "Trainers" },
];

export const emptyForm = () => ({
  default_approval_limit: "", default_approvers: [], reimbursement_days: "",
  ...Object.fromEntries(choicesFor(true).map((c) => [c.key, null])),
});

export const formFrom = (blanks) => (blanks ? {
  ...emptyForm(), ...blanks,
  default_approval_limit: String(blanks.default_approval_limit ?? ""),
  reimbursement_days: String(blanks.reimbursement_days ?? ""),
  default_approvers: Array.isArray(blanks.default_approvers) ? blanks.default_approvers : [],
} : emptyForm());

const amountOf = (text) => (/^\d+(\.\d{1,2})?$/.test(String(text).trim()) ? Number(text) : null);
const daysOf = (text) => (/^\d+$/.test(String(text).trim()) ? Number(text) : null);

// The blanks as the server takes them, or null while any is missing or not a valid answer. Paragraph 3's choice is
// one of them only while it is offered.
export const blanksFrom = (form, party, excludeOffered = false) => {
  const amount = amountOf(form.default_approval_limit);
  const days = daysOf(form.reimbursement_days);
  if (!amount || amount <= 0 || !days || days < 1 || days > 365) return null;
  const choices = choicesFor(excludeOffered);
  if (choices.some((c) => typeof form[c.key] !== "boolean")) return null;
  const out = { default_approval_limit: amount, reimbursement_days: days, exclude_listed_providers: false,
    ...Object.fromEntries(choices.map((c) => [c.key, form[c.key]])) };
  if (party === "barn") {
    if (!form.default_approvers.length) return null;
    out.default_approvers = APPROVER_CHOICES.map((c) => c.key).filter((k) => form.default_approvers.includes(k));
  } else {
    out.default_approvers = ["trainer"];        // a trainer's version names the trainer, as the server stores it
  }
  return out;
};

// The same answers, whatever order their names come in (the server's and the form's differ).
const canonical = (o) => (o && typeof o === "object" && !Array.isArray(o)
  ? JSON.stringify(Object.keys(o).sort().map((k) => [k, o[k]])) : JSON.stringify(o ?? null));
export const sameBlanks = (a, b) => canonical(a) === canonical(b);

const detail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return typeof d === "string" ? d : d?.message || fallback;
};
export const refusalOf = detail;

// No answer of ours: none came at all, or a server error (5xx) with no words of ours (an unhandled error, or the proxy
// in front). Either may follow a write that stood: a save reads the clause back after storing it, and an approval reads
// what still waits. Neither is ever recorded twice, and a save made from an older version is refused, so trying again
// is safe. An error in our own words keeps them:
// audit_unavailable (503) says nothing was stored.
const inOurWords = (err) => {
  const d = err?.response?.data?.detail;
  return typeof d === "string" ? d.trim() !== "" : Boolean(d?.message);
};
export const noAnswer = (err) => !err?.response || (err.response.status >= 500 && !inOurWords(err));
export const SAVE_UNCONFIRMED = "Your clause couldn't be confirmed as saved. Trying again is safe: the same answers are never saved twice.";
export const APPROVAL_UNCONFIRMED = "Your approval couldn't be confirmed. Trying again is safe: it is never recorded twice.";

// Each call starts inside a promise, so a caller's .catch also sees a call that throws before it answers.
const call = (send) => Promise.resolve().then(send).then((r) => r?.data);
export const readMine = () => call(() => api.get(`${CLAUSE_PAGE}/mine`));
export const previewClause = (blanks) => call(() => api.post(`${CLAUSE_PAGE}/preview`, blanks));
// A save names the barn or trainer and the version its page was opened on. The server refuses it, storing nothing, if
// the person now works in another barn or another version is current (savedElsewhere).
export const basedOnOf = (mine) => ({ party: mine?.party, party_id: mine?.party_id, version: mine?.current?.version || 0 });
export const saveClause = (blanks, basedOn) => call(() => api.post(CLAUSE_PAGE, { ...blanks, based_on: basedOn }));
export const readToApprove = () => call(() => api.get(`${CLAUSE_PAGE}/to-approve`)).then((data) => data?.to_approve);
// One entry for each owner a person is asked for: themselves, or each child they answer for as a guardian (for_user_id).
export const approveClause = (version) => call(() => api.post(`${CLAUSE_PAGE}/${version.id}/approve`,
  { sha256: version.sha256, agreed: true, ...(version.for_user_id ? { for_user_id: version.for_user_id } : {}) }))
  .then((data) => data?.to_approve);
export const forChild = (v) => v?.for_self === false;
export const waitingKey = (v) => (forChild(v) ? `${v.id}-for-${v.for_user_id}` : v.id);
export const childName = (v) => v?.for_name || "your child";

// Switched off (404) or not someone who fills one in or approves one (403): nothing to show.
export const notHere = (err) => [403, 404].includes(err?.response?.status);
export const clauseChanged = (err) => err?.response?.data?.detail?.code === "clause_changed";
// Saved by someone else since the page was opened, or the person now works in another barn: reload before saving.
export const savedElsewhere = (err) => ["clause_saved_since", "clause_party_changed"].includes(err?.response?.data?.detail?.code);
