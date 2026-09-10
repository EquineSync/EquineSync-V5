import React from "react";
import { Link } from "react-router-dom";
import { Logo } from "../components/Logo";
import { LEGAL_DOCS, LEGAL_REVIEW_STATUS } from "../lib/legalVersions";

// Public Terms of Service and Privacy Policy pages. The sign-up consent
// checkboxes link here, and the version shown on each page is the version
// the backend records against the account at sign-up
// (core/signup_requirements.py). The text is a draft pending legal review
// and says so until the founder records legal approval.

const DRAFT_NOTICE = "Draft pending legal review. This text describes how EquineSync is built to operate today; it becomes the binding version once legal review is recorded and the version below changes.";

const TERMS_SECTIONS = [
  ["1. Who we are and what this covers", [
    "EquineSync is a barn, horse, and care operations platform. These terms cover the web app, the mobile shell, and the API when you use them with an EquineSync account.",
    "By creating an account you agree to these terms and to the Privacy Policy. If you create an account for a barn, practice, or business, you confirm you are authorized to bind it.",
  ]],
  ["2. Accounts and roles", [
    "Each account belongs to one person. Roles (owner, barn owner or manager, staff, trainer, service provider, rider, guardian) decide what an account can see and do; access to a horse's records is granted explicitly by the facility, the owner, or a trainer and can be revoked.",
    "Accounts for people under 18 are created and controlled by a parent or guardian, and communication to a minor follows the guardian rules the platform enforces.",
    "You are responsible for keeping your password private and for activity under your account. Tell us promptly if you believe your account has been used without permission.",
  ]],
  ["3. Your content and records", [
    "Records you enter (horses, care, tasks, documents, messages, invoices) stay yours or your facility's. You give EquineSync the permission needed to store, display, and process them to run the service for you and the people you have granted access to.",
    "You must have the right to upload what you upload, including documents about horses and people, and you must not upload content that is unlawful or that you are not permitted to share.",
  ]],
  ["4. Payments", [
    "Subscriptions, provider invoices, and barn invoices are processed by Stripe. Payouts to service providers, trainers, and barns go to their own Stripe Connected Accounts; EquineSync collects the platform fee shown at the time of the charge and does not hold your funds.",
    "Refunds, voids, and credits follow the policy shown on the invoice or plan and are recorded in an audit trail.",
  ]],
  ["5. Acceptable use", [
    "Do not use EquineSync to harm others, to access records you have not been granted, to send unsolicited messages, or to interfere with the service. We may suspend an account that does.",
  ]],
  ["6. Service changes, suspension, and termination", [
    "We may change features, and we will tell you before removing something you rely on. You may close your account at any time; deletion follows the retention windows in the Privacy Policy. We may suspend or end an account for breach of these terms.",
  ]],
  ["7. Disclaimers and liability", [
    "EquineSync helps you organise care; it does not give veterinary, legal, or financial advice, and decisions about an animal's care remain with its owner and their professionals. The service is provided as is, and to the extent the law allows, EquineSync's liability is limited to the fees you paid in the twelve months before the claim.",
  ]],
  ["8. Changes to these terms", [
    "When these terms change, the version stamp on this page changes and existing accounts are asked to accept the new version at their next sign-in. Sign-up consent records the version accepted.",
  ]],
];

const PRIVACY_SECTIONS = [
  ["1. What we collect", [
    "Account details you give us (name, email, phone, country and state, role, and the profile fields your sign-up path asks for), the records you and your facility enter, documents and media you upload, and technical data needed to run and secure the service (device, browser, IP address, sign-in events).",
    "Payment card details are collected by Stripe, not by EquineSync. Identity details for payouts are collected by Stripe for the Connected Account holder.",
  ]],
  ["2. Why we use it", [
    "To run the service you asked for: showing the right records to the right roles, sending the notifications you and your facility configure, processing payments, and keeping an audit trail of security-relevant actions.",
    "AI-assisted features produce drafts only from sources you stage for that purpose; a person reviews every draft before it becomes a record.",
  ]],
  ["3. Who sees it", [
    "People you or your facility have granted access to, by role and by explicit grant. Service providers we rely on to run EquineSync, each under contract: database hosting, object storage, payments (Stripe), transactional email, SMS when enabled, legal signatures when enabled, error monitoring, and hosting. We do not sell personal data.",
  ]],
  ["4. Minors", [
    "Accounts for people under 18 are created by a parent or guardian. Messages to a minor are routed to the guardian, or copied to the guardian, according to the age rules the platform enforces, and guardian consent is recorded for the workflows that need it.",
  ]],
  ["5. How long we keep it", [
    "While your account is active, its records stay. When you ask to delete your account, identifying details are scrubbed at once, you can export your records for 30 days, soft-deleted records can be restored by an admin for 30 days, and irreversible deletion completes within 90 days unless a legal hold applies. Audit and billing records are kept for seven years as legal records.",
  ]],
  ["6. Your choices and rights", [
    "You can export your data, correct your profile, control notification channels, and request deletion from your account settings or through support. Where the law gives you additional rights, you can exercise them by contacting us.",
  ]],
  ["7. Security", [
    "Access is role-scoped and grant-scoped, passwords are hashed, sign-in is rate-limited, sensitive actions are audited, and documents are read through short-lived signed links rather than public URLs.",
  ]],
  ["8. Changes to this policy", [
    "When this policy changes, the version stamp on this page changes and you are asked to accept the new version at your next sign-in. Sign-up consent records the version accepted.",
  ]],
];

export default function LegalPage({ doc }) {
  const meta = LEGAL_DOCS[doc] || LEGAL_DOCS.terms;
  const sections = doc === "privacy" ? PRIVACY_SECTIONS : TERMS_SECTIONS;
  const other = doc === "privacy" ? LEGAL_DOCS.terms : LEGAL_DOCS.privacy;
  const isDraft = LEGAL_REVIEW_STATUS !== "approved";

  return (
    <div className="min-h-screen w-full bg-equine-black text-white/85" data-testid={`legal-${doc}`}>
      <div className="max-w-3xl mx-auto px-6 py-12">
        <div className="flex items-center justify-between gap-4 mb-10">
          <Link to="/" aria-label="EquineSync home"><Logo /></Link>
          <div className="flex items-center gap-4 text-[13px] text-white/60">
            <Link to={other.path} className="hover:text-white">{other.title}</Link>
            <Link to="/signup" className="hover:text-white">Sign up</Link>
            <Link to="/login" className="hover:text-white">Log in</Link>
          </div>
        </div>

        <div className="label-eyebrow mb-2">EquineSync</div>
        <h1 className="font-display text-4xl mb-3">{meta.title}</h1>
        <div className="text-[13px] text-white/60 mb-8" data-testid={`legal-${doc}-version`}>
          Version {meta.version}
          {isDraft ? " · Draft pending legal review" : ""}
        </div>

        {isDraft && (
          <div className="rounded-lg border border-dashed border-white/20 bg-white/5 px-5 py-4 text-[13px] text-white/70 mb-10" data-testid={`legal-${doc}-draft-notice`}>
            {DRAFT_NOTICE}
          </div>
        )}

        <div className="space-y-8">
          {sections.map(([heading, paragraphs]) => (
            <section key={heading}>
              <h2 className="font-display text-2xl mb-3">{heading}</h2>
              {paragraphs.map((text) => (
                <p key={text.slice(0, 40)} className="text-[14.5px] leading-relaxed text-white/75 mb-3">{text}</p>
              ))}
            </section>
          ))}
        </div>

        <div className="mt-12 pt-6 border-t border-white/10 text-[12.5px] text-white/50">
          Sign-up consent records the version shown above. Questions: support through your account, or the contact on the sign-in page.
        </div>
      </div>
    </div>
  );
}
