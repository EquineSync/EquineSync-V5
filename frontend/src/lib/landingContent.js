// Copy for the public landing page. (The founder's story is held until the
// founder has drafted it; that text is on branch claude/founder-story-page.)
//
// It lives here, apart from the JSX, for two reasons. The backend copy guards
// (backend/tests/test_landing_horse_passport_copy.py) read these words as text
// and need one stable place to find them. And every line is a restatement of a
// requirement family in the build plan, noted beside it, so a claim can be
// traced back when that family changes.
//
// Founder direction, 11 Nov 2026: marketing copy is written against the build
// plan, on the assumption that everything in it is available to customers.
// Compliance claims are not features: the copy guard in
// backend/tests/test_landing_horse_passport_copy.py keeps them off these pages.

// The hero's "what's inside" row. Nouns a horse person already uses.
export const HERO_FEATURES = [
  "Daily care and feeding",
  "Medications and health records",
  "Horse ledger and passport",
  "Owner updates and requests",
  "Training and lessons",
  "Vet and farrier visits",
  "Arena and stall scheduling",
  "Billing and invoices",
  "Documents and signatures",
  "Works with no signal",
];

// The panel beside the sign-in form, and the line under it that the
// invitation page shares. The same promise as the landing hero, so a person
// who arrives at sign-in first meets the same company.
export const SIGN_IN_PANEL = {
  eyebrow: "For owners, riders, barns, trainers, vets, farriers, bodyworkers and everyone who cares for a horse",
  welcome: "However you fit into the equine world, there's a place for you on EquineSync.",
  title: ["Everyone who cares for your horse, ", "on the same page", "."],
  body: "The operating system for the life of a horse: its care, training, barn, billing and history in one place. The horse comes first, and the horse's story stays whole when it moves barns or changes hands.",
};
export const BRAND_FOOTLINE = "Built by horse owners for the people who care for horses";

// What the company stands for: the six pillars the founder approved on 20 Dec
// 2026 (docs/brand/marketing/copy/positioning-outline.md, section 4). They
// take in the four aims the founder gave on 11 Nov: the horse first, owners
// and barns reading the same record, the horse's story intact, and real barn
// life. Every line restates something built, noted beside it.
export const PILLARS = [
  {
    id: "continuity",
    name: "Continuity",
    title: "The horse's story stays intact.",
    // FF-06, FF-07, FF-12, FF-31
    body: "Care history, training, shoeing, feed and documents belong with the horse. When a horse moves barns or changes hands, the horse ledger and horse passport go with it, so the next owner is not starting from a blank page. Where something is not known, the record says so instead of guessing.",
  },
  {
    id: "clarity",
    name: "Clarity",
    title: "Everyone knows what matters today.",
    // FF-08 (care plans staff acknowledge); the day's work is the care and
    // facility feature groups below.
    body: "Each person opens EquineSync to their own day: the work that is due, what is late and what is waiting on them. Care plans are structured and dated, and staff acknowledge each change, so whoever steps in finds them written down.",
  },
  {
    id: "trust",
    name: "Trust",
    title: "Owners and barns read the same record.",
    // The owner's view is an owner-safe projection of the horse ledger
    // (backend/routes/horse_ledger.py), drawn from the barn's entry without
    // showing every staff field. FF-10, FF-11, FF-28; reports and the full
    // cost are the comms and money feature groups below.
    body: "One entry, two views. When the barn records what was fed, given, ridden or changed, the owner's view is drawn from that same entry, not from a retelling of it. A vet's or farrier's order stays in their words, reports say where every number came from, and the full cost is shown before you pay.",
  },
  {
    id: "barn",
    name: "Built for the Barn",
    title: "Built for real barn life.",
    // FF-39, FF-21, FF-48, and the interruption promise that runs through every family
    body: "Barns have dead spots, full hands and constant interruptions. Record work with no signal and it waits on your phone, marked pending, then syncs once when you are back in range. Get pulled away halfway, or have two people act at once, and what you entered is kept and is not recorded twice.",
  },
  {
    id: "respect",
    name: "Respect",
    title: "The horse comes first, and so do the people.",
    // FF-06, FF-38; provider access and guardians are the providers and
    // account feature groups below.
    body: "Vets and farriers see only the horses they have been granted, and access lasts as long as the work. Guardians are always present for young riders. Wellness notes stay observations, never a score and never a diagnosis, and EquineSync's AI drafts and proposes with the evidence shown while a person decides.",
  },
  {
    id: "growth",
    name: "Growth",
    title: "From one horse to a whole business.",
    // The account, training, money and providers feature groups below.
    body: "Owners, barns, trainers, vets, farriers and programs work on the same platform, with one account even if you are an owner, a trainer and a parent. Billing, lesson packages and provider profiles that clients can find and book are there as the work grows.",
  },
];

// Each row sets what horse people are used to beside what EquineSync does.
export const DIFFERENCES = [
  {
    id: "one_record",
    usual: "The owner hears about it later, in a text, if someone remembers.",
    // One entry, two views: the owner's is the owner-safe projection of what
    // the barn recorded, so it must not read as identical access. FF-11.
    here: "What the owner sees and what the barn sees are drawn from the same entry, made as the work is recorded.",
  },
  {
    id: "structured_care",
    usual: "Care instructions live in a group chat, on a whiteboard or in one person's memory, and no one else really knows how the barn runs.",
    here: "Care plans are structured and dated, so whoever steps in finds them written down. Only authorized people change them, and staff acknowledge each change.", // FF-08
  },
  {
    id: "orders_stay",
    usual: "A dose or a shoeing note gets retyped, and drifts.",
    here: "A vet's or farrier's order stays in their words. If two people record the same dose at once, it is kept as one record.", // FF-10
  },
  {
    id: "history_travels",
    usual: "A sale or a move wipes the slate clean.",
    here: "The horse's care history travels with the horse, to the next barn and the next owner.", // FF-07, FF-12; care only (3e-3: billing, incident notes and personal media stay with the earlier owner, F5a-1 #1551)
  },
  {
    id: "no_signal",
    usual: "No signal in the barn means nothing gets written down.",
    here: "Work is recorded on the phone with no signal and syncs later, exactly once.", // FF-39
  },
  {
    id: "no_guessing",
    usual: "Software fills the gaps with a guess, or an AI decides for you.",
    here: "Where EquineSync does not know, it says so. Its AI drafts and proposes with the evidence shown, and a person decides.", // FF-06, FF-38
  },
];

// The whole platform, in the ten groups a person would look for.
export const FEATURE_GROUPS = [
  {
    id: "record",
    title: "The horse's record",
    points: [
      "A horse ledger and horse passport that stay current",
      "Leases, shares and part-ownership built in",
      "Arrivals, departures and handovers as a managed process",
    ],
  },
  {
    id: "care",
    title: "Day-to-day care",
    points: [
      "Feeding, turnout and care plans staff acknowledge",
      "Medications given only by the people your barn authorizes, each dose recorded once",
      "Owner requests, wellness notes and incident reports",
    ],
  },
  {
    id: "training",
    title: "Training, lessons and shows",
    points: [
      "Training programs and a daily work queue",
      "Lesson booking, packages and credits clients can see",
      "Shows and clinics: entries, ride times, hauling and costs",
    ],
  },
  {
    id: "facility",
    title: "Running a facility",
    points: [
      "Stalls, paddocks and arenas with a shared schedule",
      "Staff shifts, handoffs and open work that gets claimed",
      "Feed, bedding, medication and tack tracked by item",
    ],
  },
  {
    id: "providers",
    title: "Vets, farriers and service providers",
    points: [
      "Providers see only the horses they have been granted",
      "Visits prepared in advance, results recorded per horse",
      "Public profiles that clients can find and book",
    ],
  },
  {
    id: "comms",
    title: "Messages, documents and reports",
    points: [
      "Messages that keep their context, and barn-wide updates",
      "Agreements and signatures on the exact version you read",
      "Reports where every number says where it came from",
    ],
  },
  {
    id: "money",
    title: "Billing and payments",
    points: [
      "Invoice lines drafted from recorded work, for a person to approve",
      "The full cost shown before you pay",
      "Refunds, credits and shared costs handled by rule",
    ],
  },
  {
    id: "field",
    title: "Works in the barn",
    points: [
      "iPhone, Android and the web, one account",
      "Record with no signal; it syncs when you are back",
      "Voice notes and watch taps when your hands are full",
    ],
  },
  {
    id: "ai",
    title: "AI that proposes, never decides",
    points: [
      "Drafts and suggestions with their evidence shown",
      "You review the exact version before anything is saved",
      "No health scores and no diagnoses, by design",
    ],
  },
  {
    id: "account",
    title: "Your account and your data",
    points: [
      "One account, even if you are an owner, a trainer and a parent",
      "Guardians always present for young riders",
      "Export your own records, and see what is kept before you close your account",
    ],
  },
];

// "See it work". Each item is a real screen of a sample barn, never a mock-up
// (FF-45-R004: a demonstration says plainly that its data is synthetic).
export const SHOWCASE_NOTE = "Every screen here is EquineSync itself, showing a sample barn. The people and horses are not real.";

// The founder's story, as the founder approved it on 14 Dec 2026 ("Yes,
// approve it"). Change no word of it without the founder's approval. Zoe and
// the horses are real, and the founder allowed Zoe to be named and pictured.
export const FOUNDER_STORY = {
  eyebrow: "Our story",
  title: "Why I built EquineSync",
  headline: "Built by a horse owner who needed it.",
  intro: "EquineSync started in a barn aisle, with two horses who couldn't say what was happening to them.",
  paragraphs: [
    "It started with me standing in the barn aisle, looking at Valencia and wishing she could tell me how her training was going. Wishing Ladybug could tell me why she was suddenly losing weight. They couldn't, and nobody else was telling me either.",
    "Updates on their training came only if I happened to catch my trainer at the barn, or in passing during Zoe's lessons. Worse, what the barn told me was happening wasn't what was being done. Ladybug was often being ridden while dinner was handed out, and instead of leaving her feed in her stall, they forgot her altogether. She wasn't brought in from turnout when I asked. Once, she was left alone in a pasture with no shelter during a tornado.",
    "I was paying several thousand dollars a year for their care, and I couldn't see any of it. I knew I couldn't be the only owner who felt that frustration: no communication, no accountability, no transparency, and no reason to trust.",
    "Valencia and Ladybug were my first horses. They came into our lives in November 2025, and since then Zoe and I have been at the barn about five days a week. Valencia was sold to us as kid-safe. She wasn't even broke. Four months later, by March 2026, she and Zoe were winning first-place ribbons. In June 2026 we added Rita, an off-track Thoroughbred, as Zoe's next horse for when Valencia, now 18, is ready to slow down or Zoe outgrows what she can do.",
    "I'm a horse owner, a rider, a lesson student, a show parent and an investor in an equine facility. I built EquineSync because the people who care for our horses should be on the same page as the people who love them.",
  ],
  // The home page's short version: whole sentences from the paragraphs above.
  highlights: [
    "It started with me standing in the barn aisle, looking at Valencia and wishing she could tell me how her training was going.",
    "I knew I couldn't be the only owner who felt that frustration: no communication, no accountability, no transparency, and no reason to trust.",
    "I built EquineSync because the people who care for our horses should be on the same page as the people who love them.",
  ],
  signOff: "Every Horse. Every Task. In Sync.",
};
