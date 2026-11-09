import React, { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, LifeBuoy, Send, Sparkles } from "lucide-react";
import { toast } from "sonner";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { activeBarn, api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";

const CATEGORIES = [
  ["bug", "Bug or broken flow"],
  ["access", "Access or role issue"],
  ["billing", "Billing or membership"],
  ["data", "Data looks wrong"],
  ["workflow", "Workflow question"],
  ["feedback", "Product feedback"],
  ["other", "Other"],
];

const SEVERITIES = [
  ["low", "Low"],
  ["medium", "Medium"],
  ["high", "High"],
  ["urgent", "Urgent"],
];

const INITIAL_FORM = {
  category: "bug",
  severity: "medium",
  subject: "",
  message: "",
  preferred_contact: "app",
};

const fieldClass =
  "mt-2 w-full rounded-xl border border-equine-hairline bg-white px-3 py-3 text-equine-ink placeholder:text-equine-inkMuted outline-none focus:border-equine-lilac focus:ring-2 focus:ring-equine-lavender/35";

const severityCopy = {
  low: "Cosmetic, confusing, or nice-to-have.",
  medium: "Blocks a small task but has a workaround.",
  high: "Blocks normal use for a pilot role.",
  urgent: "Safety, privacy, payment, or access boundary concern.",
};

export default function Support() {
  const { user } = useAuth();
  const identity = JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id, user?.role]);
  // Context changes remount the editor so previous input cannot become the
  // baseline of a new author's private journal, even for a single render.
  return <SupportForm key={identity} user={user} />;
}

function SupportForm({ user }) {
  const [form, setForm] = useState(INITIAL_FORM);
  const [submitting, setSubmitting] = useState(false);
  const [createdTicket, setCreatedTicket] = useState(null);
  const [pendingCreate, setPendingCreate] = useState(null);
  const [recoveryEpoch, setRecoveryEpoch] = useState(0);
  const [submissionError, setSubmissionError] = useState("");
  const busy = useRef(false);
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  const recovery = useProtectedDraft({ adapter: "support_ticket", value: { form, pendingCreate }, resetToken: recoveryEpoch,
    label: "Support request", onRestore: (saved) => { setForm({ ...INITIAL_FORM, ...saved.form }); setPendingCreate(saved.pendingCreate || null); setCreatedTicket(null); },
    onLock: () => { generation.current += 1; busy.current = false; setSubmitting(false); setForm(INITIAL_FORM); setPendingCreate(null); setCreatedTicket(null); setSubmissionError(""); },
    onSubmit: () => submit(), onDiscard: () => { setForm(INITIAL_FORM); setPendingCreate(null); setSubmissionError(""); },
  });

  const pageUrl = useMemo(() => {
    if (typeof window === "undefined") return "";
    return window.location.href;
  }, []);

  const update = (key, value) => setForm((current) => ({ ...current, [key]: value }));

  const submit = async (event) => {
    event?.preventDefault();
    if (busy.current) return false;
    if (pendingCreate) return checkRequest();
    if (!form.subject.trim() || !form.message.trim()) {
      toast.error("Add a subject and details before sending.");
      return false;
    }
    busy.current = true; setSubmitting(true); setSubmissionError("");
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    let submitted = false;
    try {
      const pending = { state: "unknown", request_id: globalThis.crypto?.randomUUID?.() || `support-${Date.now()}-${Math.random().toString(36).slice(2)}` };
      await recovery.preserve({ form, pendingCreate: pending });
      if (!current()) return false;
      setPendingCreate(pending);
      submitted = true;
      const response = await api.post("/support/tickets", {
        request_id: pending.request_id,
        ...form,
        subject: form.subject.trim(),
        message: form.message.trim(),
        page_url: pageUrl,
        device_context: typeof navigator !== "undefined" ? navigator.userAgent : "",
      });
      if (!current()) return false;
      if (!response.data?.ticket?.id) throw new Error("The request receipt was not returned. Check this request before sending again.");
      await recovery.complete();
      if (!current()) return false;
      setCreatedTicket(response.data.ticket);
      setForm(INITIAL_FORM); setPendingCreate(null); setRecoveryEpoch((n) => n + 1);
      toast.success("Support request received");
      return true;
    } catch (error) {
      if (!current()) return false;
      if (!submitted || [400, 422].includes(error?.response?.status)) setPendingCreate(null);
      const detail = error?.response?.data?.detail;
      const message = !submitted ? error?.message || "Private recovery is unavailable. Keep this page open." :
        (typeof detail === "string" ? detail : detail?.message) || "This request's outcome is unknown. Check its receipt before sending another request.";
      setSubmissionError(message);
      return false;
    } finally {
      if (current()) { setSubmitting(false); busy.current = false; }
    }
  };

  const checkRequest = async () => {
    if (busy.current || !pendingCreate?.request_id) return false;
    busy.current = true; setSubmitting(true); setSubmissionError("");
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    try {
      const { data } = await api.get(`/support/tickets/create-receipts/${encodeURIComponent(pendingCreate.request_id)}`);
      if (!current()) return false;
      if (!data?.ticket?.id) throw new Error("Receipt unavailable");
      await recovery.complete();
      if (!current()) return false;
      setCreatedTicket(data.ticket);
      setForm(INITIAL_FORM); setPendingCreate(null); setRecoveryEpoch((n) => n + 1);
      toast.success("Your existing request was received. No new request was sent.");
      return true;
    } catch {
      if (!current()) return false;
      setSubmissionError("The receipt is not available yet. The original request may still arrive; your input remains held. Check again before sending another request.");
      return false;
    } finally { if (current()) { busy.current = false; setSubmitting(false); } }
  };

  return (
    <div data-testid="support-page">
      <PageHeader
        eyebrow="Pilot Support"
        title="Support"
        subtitle="Send bugs, access issues, workflow questions, and product feedback directly to the EquineSync pilot support queue."
        action={
          <StatusPill tone={createdTicket ? "success" : "info"} dot>
            {createdTicket ? "Submitted" : "Founder triage"}
          </StatusPill>
        }
      />

      {createdTicket && (
        <Card className="mb-6 !border-equine-sage/30" data-testid="support-confirmation">
          <div className="flex items-start gap-3">
            <CheckCircle2 className="w-5 h-5 text-equine-sage mt-0.5 flex-shrink-0" />
            <div>
              <div className="label-eyebrow">Request received</div>
              <h2 className="font-display text-2xl text-equine-ink mt-1">Ticket {createdTicket.admin_ref}</h2>
              <p className="text-equine-inkMuted text-[13.5px] mt-2">
                Status is {createdTicket.status}. Rian will triage this in the platform Support dashboard.
              </p>
            </div>
          </div>
        </Card>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_320px] gap-6">
        <Card hover={false}>
          <RecoveryStatus recovery={recovery} className="mb-4" />
          {pendingCreate && <p role="status" className="mb-3 text-sm">This request needs confirmation. Checking its receipt will not send it again.</p>}
          {submissionError && <p role="alert" className="mb-3 text-sm text-equine-clay">{submissionError}</p>}
          <form onSubmit={submit} className="space-y-5" data-testid="support-form">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <label className="block">
                <span className="label-eyebrow">Category</span>
                <select
                  value={form.category}
                  disabled={submitting || Boolean(pendingCreate)}
                  onChange={(event) => update("category", event.target.value)}
                  data-testid="support-category"
                  className={fieldClass}
                >
                  {CATEGORIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="label-eyebrow">Severity</span>
                <select
                  value={form.severity}
                  disabled={submitting || Boolean(pendingCreate)}
                  onChange={(event) => update("severity", event.target.value)}
                  data-testid="support-severity"
                  className={fieldClass}
                >
                  {SEVERITIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
            </div>

            <label className="block">
              <span className="label-eyebrow">Subject</span>
              <input
                type="text"
                value={form.subject}
                disabled={submitting || Boolean(pendingCreate)}
                onChange={(event) => update("subject", event.target.value)}
                maxLength={140}
                data-testid="support-subject"
                className={fieldClass}
                placeholder="Short summary"
              />
            </label>

            <label className="block">
              <span className="label-eyebrow">Details</span>
              <textarea
                value={form.message}
                disabled={submitting || Boolean(pendingCreate)}
                onChange={(event) => update("message", event.target.value)}
                rows={8}
                maxLength={4000}
                data-testid="support-message"
                className={`${fieldClass} resize-y`}
                placeholder="What happened, what you expected, and what role or horse/facility context you were using."
              />
            </label>

            <label className="block">
              <span className="label-eyebrow">Preferred follow-up</span>
              <select
                value={form.preferred_contact}
                disabled={submitting || Boolean(pendingCreate)}
                onChange={(event) => update("preferred_contact", event.target.value)}
                data-testid="support-preferred-contact"
                className={fieldClass}
              >
                <option value="app">In-app / account email</option>
                <option value="email">Email</option>
                <option value="phone">Phone if already on file</option>
                <option value="no_preference">No preference</option>
              </select>
            </label>

            <div className="flex items-center justify-between gap-4 flex-wrap pt-1">
              <div className="text-[12px] text-equine-inkMuted">
                Signed in as {user?.email || "current user"}
              </div>
              <button
                type="submit"
                disabled={submitting}
                data-testid="support-submit"
                className="btn-primary inline-flex items-center gap-2 disabled:opacity-50"
              >
                <Send className="w-4 h-4" />
                {submitting ? "Working..." : pendingCreate ? "Check request" : "Send request"}
              </button>
            </div>
          </form>
        </Card>

        <div className="space-y-4">
          <Card hover={false} data-testid="support-severity-guide">
            <div className="flex items-center gap-2 label-eyebrow">
              <AlertTriangle className="w-3.5 h-3.5" />
              Severity guide
            </div>
            <div className="mt-4 space-y-3">
              {SEVERITIES.map(([value, label]) => (
                <div key={value} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-3">
                  <div className="text-equine-ink text-[13px] font-medium">{label}</div>
                  <div className="text-equine-inkMuted text-[12px] mt-1 leading-relaxed">{severityCopy[value]}</div>
                </div>
              ))}
            </div>
          </Card>

          <Card hover={false}>
            <div className="flex items-center gap-2 label-eyebrow">
              <LifeBuoy className="w-3.5 h-3.5" />
              Pilot owner
            </div>
            <div className="mt-3 flex items-start gap-3">
              <Sparkles className="w-4 h-4 text-equine-lilac mt-0.5 flex-shrink-0" />
              <div className="text-[13px] text-equine-inkMuted leading-relaxed">
                Founder Rian Ray owns support review and triage before outside tester launch.
              </div>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
