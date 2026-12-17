// #1597: the emergency veterinary care clause a barn or a trainer fills in and its clients approve
// (backend/core/emergency_care_clause.py, routes/emergency_care_clause.py; behind CARE_EMERGENCY_CLAUSE_ENABLED).
import { api } from "./api";

export const CLAUSE_PAGE = "/emergency-care-clause";

// The yes/no blanks, each naming the paragraph it changes. Nothing is chosen for a barn or trainer until they choose.
export const CLAUSE_CHOICES = [
  { key: "alternate_contact", label: "Name the owner's alternate contact", where: "paragraphs 2 and 3" },
  { key: "exclude_listed_providers", label: "Never call a vet the owner has listed as excluded", where: "paragraph 3" },
  { key: "include_euthanasia", label: "Include the humane-euthanasia paragraph", where: "paragraph 4" },
  { key: "gross_negligence_exception", label: "Except gross negligence and willful misconduct from your protection", where: "paragraph 7" },
  { key: "default_after_sale", label: "Use your default limit after a sale, until the new owner records instructions", where: "paragraph 8" },
  { key: "printed_copy", label: "A printed copy of the instructions counts if EquineSync is unavailable", where: "paragraph 9" },
];
export const APPROVER_CHOICES = [
  { key: "owner", label: "Barn owner" }, { key: "manager", label: "Barn manager" }, { key: "trainers", label: "Trainers" },
];

export const emptyForm = () => ({
  default_approval_limit: "", default_approvers: [], reimbursement_days: "",
  ...Object.fromEntries(CLAUSE_CHOICES.map((c) => [c.key, null])),
});

export const formFrom = (blanks) => (blanks ? {
  ...emptyForm(), ...blanks,
  default_approval_limit: String(blanks.default_approval_limit ?? ""),
  reimbursement_days: String(blanks.reimbursement_days ?? ""),
  default_approvers: Array.isArray(blanks.default_approvers) ? blanks.default_approvers : [],
} : emptyForm());

const amountOf = (text) => (/^\d+(\.\d{1,2})?$/.test(String(text).trim()) ? Number(text) : null);
const daysOf = (text) => (/^\d+$/.test(String(text).trim()) ? Number(text) : null);

// The blanks as the server takes them, or null while any is missing or not a valid answer.
export const blanksFrom = (form, party) => {
  const amount = amountOf(form.default_approval_limit);
  const days = daysOf(form.reimbursement_days);
  if (!amount || amount <= 0 || !days || days < 1 || days > 365) return null;
  if (CLAUSE_CHOICES.some((c) => typeof form[c.key] !== "boolean")) return null;
  const out = { default_approval_limit: amount, reimbursement_days: days,
    ...Object.fromEntries(CLAUSE_CHOICES.map((c) => [c.key, form[c.key]])) };
  if (party === "barn") {
    if (!form.default_approvers.length) return null;
    out.default_approvers = APPROVER_CHOICES.map((c) => c.key).filter((k) => form.default_approvers.includes(k));
  } else {
    out.default_approvers = ["trainer"];        // a trainer's version names the trainer, as the server stores it
  }
  return out;
};

export const sameBlanks = (a, b) => JSON.stringify(a || null) === JSON.stringify(b || null);

const detail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return typeof d === "string" ? d : d?.message || fallback;
};
export const refusalOf = detail;

// Each call starts inside a promise, so a caller's .catch also sees a call that throws before it answers.
const call = (send) => Promise.resolve().then(send).then((r) => r?.data);
export const readMine = () => call(() => api.get(`${CLAUSE_PAGE}/mine`));
export const previewClause = (blanks) => call(() => api.post(`${CLAUSE_PAGE}/preview`, blanks));
export const saveClause = (blanks) => call(() => api.post(CLAUSE_PAGE, blanks));
export const readToApprove = () => call(() => api.get(`${CLAUSE_PAGE}/to-approve`)).then((data) => data?.to_approve);
export const approveClause = (version) => call(() => api.post(`${CLAUSE_PAGE}/${version.id}/approve`,
  { sha256: version.sha256, agreed: true })).then((data) => data?.to_approve);

// Switched off (404) or not someone who fills one in or approves one (403): nothing to show.
export const notHere = (err) => [403, 404].includes(err?.response?.status);
export const clauseChanged = (err) => err?.response?.data?.detail?.code === "clause_changed";
