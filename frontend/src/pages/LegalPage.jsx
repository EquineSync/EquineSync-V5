import React from "react";
import { Link } from "react-router-dom";
import { Logo } from "../components/Logo";
import { LEGAL_DOCS, LEGAL_REVIEW_STATUS } from "../lib/legalVersions";

// Public Terms of Service and Privacy Policy pages, the only copies: the
// web serves these routes at www.equine-sync.com/terms and /privacy, the
// store listings link to /privacy, and the sign-up consent checkboxes link
// here. The version shown on each page is the version the backend records
// against the account at sign-up (core/signup_requirements.py). The privacy
// text is structured to answer the Apple App Privacy label and Google Play
// Data safety questions and keeps the SMS opt-in language carriers require.
// The text is a draft pending legal review and says so until the founder
// records legal approval.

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
    "You can cancel an EquineSync subscription at any time. Cancelling stops it renewing: your plan keeps working until the end of the period already paid for, and the time left in that period is not refunded. Deleting your account cancels a card plan at once, and the time left is not refunded either. A subscription bought through the App Store or Google Play is cancelled in that store, under its rules.",
    "Other refunds, voids, and credits follow the policy shown on the invoice or plan and are recorded in an audit trail.",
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
  ["8. SMS terms (EquineSync Urgent Alerts)", [
    "Program name: EquineSync Urgent Alerts. Where SMS is enabled, you may opt in to receive urgent account, barn operations, scheduling, and safety-related SMS or MMS messages from EquineSync. Message frequency varies, with up to 4 messages per month during the pilot unless urgent operational activity requires otherwise. Message and data rates may apply.",
    "Reply HELP for help. Reply STOP to cancel. Consent to receive SMS messages is not required to purchase or use EquineSync. Wireless carriers are not liable for delayed or undelivered messages.",
  ]],
  ["9. Changes to these terms", [
    "When these terms change, the version stamp on this page changes and existing accounts are asked to accept the new version at their next sign-in. Sign-up consent records the version accepted.",
  ]],
];

const PRIVACY_SECTIONS = [
  ["1. Who we are and what this policy covers", [
    "EquineSync is a barn, horse, and care operations platform for horse owners, trainers, barn teams, service providers, riders, and guardians. This policy covers the EquineSync web app at www.equine-sync.com, the EquineSync apps for iOS and Android, and the EquineSync API, together \"the service\".",
    "EquineSync is the data controller for the personal data described here. Contact: support@equine-sync.com. The legal entity name and mailing address are recorded when legal review of this policy is completed.",
    "This policy is written to answer the questions the Apple App Store privacy labels and the Google Play Data safety form ask: what we collect, why, whether it is linked to you, whether it is shared, whether it is used to track you, how it is protected, how long it is kept, and how you delete it.",
  ]],
  ["2. Information we collect", [
    "Contact and account details you give us: name, email address, phone number, country and state, your role, and the profile fields your sign-up path asks for (for example the services a facility offers or the disciplines a trainer teaches). Linked to your account.",
    "Identifiers: your EquineSync account id; the push notification token your device issues when you allow notifications in the app; the app user id the store-billing layer uses for in-app subscriptions, which is your account id; and the IP address and browser or device type from which you connect. Linked to your account.",
    "Content you and your facility create: horses and their care, health, training, and feeding records; tasks and schedules; messages; documents, photos, and other files you choose to upload from your device; invoices, quotes, and expense records; forms and signatures; support requests. Linked to your account and to the facility or horse the record belongs to. Health records on EquineSync are about horses; we do not ask for or collect human health data.",
    "Financial information: payment card details are collected and stored by Stripe, not by EquineSync; we keep the payment status, the last four digits, and the card brand Stripe returns. For in-app subscriptions, Apple or Google collect payment and give us the product, the subscription state, and a hashed transaction reference through RevenueCat, never the card. Identity details for payouts are collected by Stripe for the Connected Account holder.",
    "Questions to the in-app AI assistant, where it is turned on: what you type in its chat, sent to its AI provider with the earlier messages in the open chat, your barn's date and time zone, and the records it reads for the answer. A lesson can name its trainer and an adult rider. The conversation is not kept unless you use \"Report This Answer\" (see section 9). We keep a daily count of the questions each person and each barn ask, with what they cost and the kind of refusal when one is declined, and no text. We keep a record of your latest answer to the permission it asks for: which notice you allowed, when, and when you withdrew it; our audit log records each time you allow or withdraw it. Linked to your account.",
    "Usage and diagnostics: sign-in events and security-relevant actions in an audit trail; crash reports and performance data from Sentry that include the device model, operating system, app version, and the steps that led to an error, but not the content of your records; and the notification preferences you set.",
    "Information about minors: a parent or guardian creates the account of a rider under 18 and provides the rider's name, date of birth or age band, emergency contact, and any medical note the guardian chooses to record for the barn. See section 8.",
    "SMS consent: where SMS is enabled and you opt in, your phone number and a record of your consent, the date, and the source of the opt-in.",
    "Demo requests: if you ask for a demo on our website, your name, email address, and role, and your phone number, barn or business, number of horses, and message if you give them. You do not need an account.",
    "What we do not collect: your device's location (we store only the addresses you type for barns and facilities), your contacts list, your calendar, your photo library (only the files you pick to upload), your browsing history, or any advertising identifier. EquineSync uses no advertising or cross-site tracking cookies. Your browser or the app keeps a few things on your device: the session token that keeps you signed in, your preferences, and identifiers for that device used for notifications, sign-in and saved drafts. It also keeps records waiting for a connection, and drafts and files you attached, which can stay on your device after they reach us. If sign-up has to reload, it keeps what you typed, but never your password, in that tab.",
  ]],
  ["3. Why we use it", [
    "To run the service you asked for: creating your account, showing the right records to the right roles, keeping the horse ledger, running schedules and tasks, delivering the notifications you and your facility configure (in-app, email, push, and SMS where enabled), processing payments, subscriptions, invoices, and payouts, and providing support.",
    "To manage our relationship with barns that use or are considering EquineSync: answering demo requests and keeping a customer record for each barn.",
    "To keep the service secure and reliable: authenticating sign-ins, rate-limiting abuse, keeping an audit trail of security-relevant actions, diagnosing crashes, and preventing fraud.",
    "To meet legal obligations: tax reporting for payouts, responding to lawful requests, and keeping the legal records listed in section 9.",
    "To improve the service using aggregate, de-identified usage measures. Our AI drafting features produce drafts only from sources you stage for that purpose; a person reviews every draft before it becomes a record, and your records are not used to train AI models.",
    "Where it is turned on, the in-app AI assistant answers your questions from records your account can already open, read with the same access checks as the app's own screens: today, a horse's feed plan with the barn's meals, and lessons, up to 50 at a time (for barn staff, those on a given day; for a horse owner, those of the riders they may act for). It cannot change or delete your records, or send messages for you; all it keeps is the record of your permission, the daily count of questions and what you choose to report (section 9). Before your first question the chat names its AI provider, Anthropic, and asks for your permission, once for your account and again if its notice changes; no question is sent until you allow it. You can take it back in the chat with \"Withdraw Permission\": after that, none of your questions go to the provider until you allow it again. It is offered to barn owners, managers, facility admins, trainers and service providers, and to horse owners whose recorded date of birth shows they are adults. It is not offered to riders, working students, grooms, parent or guardian accounts, or any account the platform records as under 18. An adult whose account has one of the roles it is offered to can use it even if they are also a child's guardian. Lessons with a young rider are left out, and names we recognize as a young rider's are replaced, before anything reaches the AI provider, and your records are not used to train AI models.",
    "We do not use your data for advertising, we do not build advertising profiles, and we do not track you across other companies' apps or websites. Under Apple's definition, EquineSync does not \"track\" and does not ask for App Tracking Transparency permission.",
  ]],
  ["4. Who we share it with", [
    "People you or your facility have granted access to, by role and by explicit grant. A facility sees the horses in its care; an owner sees their horses; a trainer or service provider sees what the owner or facility has granted; a guardian sees their rider. Access can be revoked by the person who granted it.",
    "Service providers who process data for us, each under a contract that limits them to running EquineSync and forbids using your data for their own purposes: MongoDB Atlas (database hosting), Cloudflare R2 (file and media storage), Stripe (payments, subscriptions, payouts, and the tax filings they require), Resend (transactional email), Twilio (SMS, where enabled), DocuSign (legal signatures, where enabled), OpenAI (draft-only extraction from sources you stage; no training on your data), Anthropic (the in-app AI assistant's answers, where it is turned on; under zero data retention it does not keep what we send, unless the law requires it or to stop misuse, and no training on your data), Render (API hosting), Vercel (web hosting), Sentry (crash and error monitoring), Google Firebase Cloud Messaging (push delivery to iOS and Android), Attio (our customer records: demo requests, and for each customer barn its name, plan, price, billing status and dates, counts of horses and people, and contact email), and RevenueCat with Apple and Google (in-app subscriptions). Their names and roles are also listed in our service provider register.",
    "Authorities and others when the law requires it, to enforce our terms, to protect the safety of a person or an animal, or as part of a merger, acquisition, or sale of assets, in which case this policy continues to apply to your data.",
    "We do not sell personal data, and we do not share it with third parties for their marketing or for cross-context behavioural advertising. EquineSync does not sell, rent, or share mobile opt-in information, phone numbers, or SMS consent data with third parties or affiliates for marketing or promotional purposes.",
  ]],
  ["5. In-app subscriptions and payments", [
    "On the web, subscriptions and invoices are processed by Stripe. In the iOS and Android apps, subscriptions are bought through the App Store or Google Play at the same price, managed through the store that sold them, and recorded on EquineSync through RevenueCat as the product, the subscription state, and a hashed transaction reference. We never see or store your card, and the store's own privacy policy governs what it collects at checkout.",
    "Payouts to service providers, trainers, and barns go to their own Stripe Connected Accounts; EquineSync collects the platform fee shown at the time of the charge and does not hold your funds.",
  ]],
  ["6. SMS and mobile information", [
    "Where SMS is enabled, EquineSync SMS messages are used for urgent account, barn operations, scheduling, and safety-related notices after you opt in. Message frequency varies. Message and data rates may apply. Reply HELP for help. Reply STOP to opt out. Consent to receive SMS messages is not required to purchase or use EquineSync.",
    "Text messaging originator opt-in data and consent will not be shared with third parties. Your phone number and consent record are used only to deliver the messages you opted into and to honour your opt-out.",
  ]],
  ["7. Push notifications and device permissions", [
    "If you allow notifications in the app, your device issues a push token that we store with your account and use through Firebase Cloud Messaging to deliver the notifications you configure. You can turn notifications off in your device settings or in EquineSync; the token is deleted when you sign out or delete your account.",
    "The apps ask for no other device permission. Uploading a document or photo uses the system file picker, so only the file you choose reaches EquineSync.",
  ]],
  ["8. Children and minors", [
    "Accounts for people under 18 are created and controlled by a parent or guardian, who provides the information in section 2 and can review, correct, or delete it at any time. EquineSync does not knowingly create an account for a child under 13 without a parent or guardian, and does not knowingly collect personal data directly from a child under 13.",
    "Messages to a minor are routed to the guardian, or copied to the guardian, according to the age rules the platform enforces: guardian-only messaging under 13, guardian copy from 13 to 17. Forms that need a signature are signed by the guardian, and guardian consent is recorded for the workflows that need it.",
    "The in-app AI assistant is not offered to any account the platform records as under 18 or to parent or guardian accounts, and lessons with a young rider are left out, and names we recognize as a young rider's are replaced, before anything reaches its AI provider (section 3).",
    "If you believe a child's data was collected without a guardian's involvement, contact support@equine-sync.com and we will delete it.",
  ]],
  ["9. How long we keep it", [
    "While your account is active, its records stay. You can download your records from Settings, Your Data. Download them before you delete your account; afterwards, email support@equine-sync.com. When you ask to delete your account, unless a legal hold covers it, your name, email address, phone number and password, and the photo on your account, are removed from it at once and you can no longer sign in (the photo's stored image file is not yet deleted). Your account record keeps your date of birth, location and sign-up answers; removing them 90 days after deletion is being built and is not yet switched on. Soft-deleted records can be restored by an admin for 30 days. A legal hold stops an account being deleted, and stops the later clean-up of the records it covers, until it is lifted. Backups of our database are kept for up to a year: daily copies for 7 days, weekly copies for 4 weeks, monthly copies for 12 months and one yearly copy.",
    "If you are a barn's contact and delete your account, we also remove your email address from that barn's record in Attio soon afterwards. Demo requests stay in Attio until we no longer need them or you ask us to delete them at support@equine-sync.com.",
    "The in-app AI assistant keeps no conversation: a conversation exists only in the open app, and is gone when you close the chat, close or reload the app, or sign out. If you use \"Report This Answer\", we keep that answer, the question it answers, up to ten messages before it and any note you add, so we can check the answer; only EquineSync platform staff can read them, and each reading is recorded. Your own daily counts of questions (numbers, cost and the kind of any refusal, no text) are kept to apply usage limits and to track what the assistant costs; a barn's counts stay with the barn. Your reports and your own counts are in your data export and are deleted when you delete your account. Deleting a report 30 days after it is sent, and a daily count 90 days after its day, is built into our scheduled clean-up, which is not yet switched on.",
    "Audit and billing records (the audit log, billing ledgers, consent and attestation records, your permission for the in-app AI assistant among them, signed forms) are kept for seven years as legal records, as are the tax records payouts require. Crash reports in Sentry are kept for 90 days.",
    "Records about a horse that belong to a facility or to another owner are not deleted when your account is; they stay with the facility or owner who holds them. A facility's own records, such as its client and rider records, shifts, tasks, time clock entries, training plans, signed forms and its change log, stay with the facility too. What these records say about you, such as your name and contact details, stays on them, except for what is listed as removed in Settings, Your Data, Delete Account.",
  ]],
  ["10. Deleting your account", [
    "You can delete your account yourself, in the app and on the web, from Settings, Your Data, Delete Account. Deletion is also available by emailing support@equine-sync.com from the address on the account; we acknowledge deletion requests within 5 business days. In-app subscriptions bought through the App Store or Google Play must be cancelled in that store as well, because the store manages them.",
    "Deleting your account removes your name, email address, phone number, password and photo from your account at once and ends your sign-in. If a legal hold covers your account, it can't be deleted until the hold is lifted; ask again once it is lifted, or contact support@equine-sync.com with questions. Section 9 says what stays, for how long, and what a legal hold does. Download your records before you delete; afterwards, email support@equine-sync.com. Legal and audit records are kept as described above.",
  ]],
  ["11. Your choices and rights", [
    "From your account you can export your data, correct your profile, control notification channels, opt out of SMS by replying STOP, turn push notifications off, and delete your account.",
    "Where the law gives you additional rights, you can exercise them by contacting support@equine-sync.com: the right to know what personal data we hold about you and to receive a copy, to correct it, to delete it, to restrict or object to certain processing, and to data portability. We do not sell or share personal data for cross-context behavioural advertising, so there is nothing to opt out of on that point, and we will not treat you differently for exercising a right. If you are in the European Economic Area or the United Kingdom, our legal bases are the contract with you, our legitimate interests in running and securing the service, your consent where we ask for it, and our legal obligations, and you may also complain to your data protection authority.",
  ]],
  ["12. Security", [
    "Access is role-scoped and grant-scoped, passwords are hashed, sign-in is rate-limited, sensitive actions are audited, data is encrypted in transit, and documents are read through short-lived signed links rather than public URLs. Our hosting providers encrypt data at rest. No system is perfectly secure; if we learn of a breach affecting your data we will tell you and the authorities as the law requires.",
  ]],
  ["13. Where data is processed", [
    "EquineSync is operated from the United States and its service providers store and process data there. If you use EquineSync from elsewhere, your data is transferred to and processed in the United States under this policy.",
  ]],
  ["14. Changes to this policy", [
    "When this policy changes, the version stamp on this page changes and you are asked to accept the new version at your next sign-in. Sign-up consent records the version accepted. The current version is always at www.equine-sync.com/privacy.",
  ]],
  ["15. Contact", [
    "Privacy questions and requests: support@equine-sync.com. Website: www.equine-sync.com. The legal entity name and mailing address are added here when legal review is recorded.",
  ]],
];

// "10. Deleting your account" -> "deleting-your-account", so the store
// listings can link straight to it (www.equine-sync.com/privacy#deleting-your-account).
export const sectionId = (heading) =>
  heading.replace(/^\d+\.\s*/, "").toLowerCase().replace(/\(.*?\)/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

export default function LegalPage({ doc }) {
  const meta = LEGAL_DOCS[doc] || LEGAL_DOCS.terms;
  const sections = doc === "privacy" ? PRIVACY_SECTIONS : TERMS_SECTIONS;
  const other = doc === "privacy" ? LEGAL_DOCS.terms : LEGAL_DOCS.privacy;
  const isDraft = LEGAL_REVIEW_STATUS !== "approved";

  return (
    <div className="min-h-screen w-full bg-equine-black text-equine-ink" data-testid={`legal-${doc}`}>
      <div className="max-w-3xl mx-auto px-6 py-12">
        <div className="flex items-center justify-between gap-4 mb-10">
          <Link to="/" aria-label="EquineSync home"><Logo /></Link>
          <div className="flex items-center gap-4 text-sm text-equine-inkMuted">
            <Link to={other.path} className="hover:text-equine-ink">{other.title}</Link>
            <Link to="/signup" className="hover:text-equine-ink">Sign up</Link>
            <Link to="/login" className="hover:text-equine-ink">Log in</Link>
          </div>
        </div>

        <div className="label-eyebrow mb-2"><span className="normal-case">EquineSync</span></div>
        <h1 className="font-display text-4xl mb-3">{meta.title}</h1>
        <div className="text-sm text-equine-inkMuted mb-8" data-testid={`legal-${doc}-version`}>
          Version {meta.version}
          {isDraft ? " · Draft pending legal review" : ""}
        </div>

        {isDraft && (
          <div className="rounded-lg border border-dashed border-equine-lilac bg-equine-soft px-5 py-4 text-sm text-equine-ink mb-10" data-testid={`legal-${doc}-draft-notice`}>
            {DRAFT_NOTICE}
          </div>
        )}

        <div className="space-y-8">
          {sections.map(([heading, paragraphs]) => (
            <section key={heading} id={sectionId(heading)}>
              <h2 className="font-display text-2xl mb-3">{heading}</h2>
              {paragraphs.map((text) => (
                <p key={text.slice(0, 40)} className="text-base leading-relaxed text-equine-ink mb-3">{text}</p>
              ))}
            </section>
          ))}
        </div>

        <div className="mt-12 pt-6 border-t border-equine-hairline text-sm text-equine-inkMuted">
          Sign-up consent records the version shown above. Questions: support through your account, or the contact on the sign-in page.
        </div>
      </div>
    </div>
  );
}
