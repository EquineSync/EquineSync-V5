// Copy for the public landing page and the founder's story.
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
  eyebrow: "For owners, barns, trainers, vets and farriers",
  title: ["Everyone who cares for your horse, ", "on the same page", "."],
  body: "One shared record of what was planned, what was done and what changed. The horse comes first, and the horse's story stays whole when it moves barns or changes hands.",
};
export const BRAND_FOOTLINE = "Built by horse owners for the people who care for horses";

// What the company stands for: the four aims the founder gave. The page leads
// with the horse; the founder named openness between owner and barn first.
export const PRINCIPLES = [
  {
    id: "horse_first",
    title: "The horse comes first.",
    // FF-10, FF-11, FF-38
    body: "Every decision in EquineSync starts with what is right for the horse. A vet's or farrier's order stays theirs: the barn carries it out and cannot quietly rewrite it. Wellness notes stay observations, never a score and never a diagnosis.",
  },
  {
    id: "same_record",
    title: "Owners and barns read the same record.",
    // The owner's view is an owner-safe projection of the horse ledger
    // (backend/routes/horse_ledger.py), so it is drawn from the barn's entry
    // without showing every staff field. FF-11, FF-28.
    body: "One entry, two views. When the barn records what was fed, given, ridden or changed, the owner's view is drawn from that same entry, not from a retelling of it. Questions reach the right person, and a sensitive update is reviewed at the barn before it reaches you.",
  },
  {
    id: "story_intact",
    title: "The horse's story stays intact.",
    // FF-06, FF-07, FF-12, FF-31
    body: "Care history, training, shoeing, feed and documents belong with the horse. When a horse moves barns or changes hands, the horse ledger and horse passport go with it, so the next owner is not starting from a blank page. Where something is not known, the record says so instead of guessing.",
  },
  {
    id: "barn_life",
    title: "Built for real barn life.",
    // FF-39, FF-21, FF-48, and the interruption promise that runs through every family
    body: "Barns have dead spots, full hands and constant interruptions. Record work with no signal and it waits on your phone, marked pending, then syncs once when you are back in range. Get pulled away halfway, or have two people act at once, and what you entered is kept and is not recorded twice.",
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
    usual: "Care instructions live in a group chat and a whiteboard.",
    here: "Care plans are structured and dated. Only authorised people change them, and staff acknowledge each change.", // FF-08
  },
  {
    id: "orders_stay",
    usual: "A dose or a shoeing note gets retyped, and drifts.",
    here: "A vet's or farrier's order stays in their words. If two people record the same dose at once, it is kept as one record.", // FF-10
  },
  {
    id: "history_travels",
    usual: "A sale or a move wipes the slate clean.",
    here: "The horse's history travels with the horse, to the next barn and the next owner.", // FF-07, FF-12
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
      "Medications given by qualified people, each dose recorded once",
      "Owner requests, wellness notes and incident reports",
    ],
  },
  {
    id: "training",
    title: "Training, lessons and shows",
    points: [
      "Training programmes and a daily work queue",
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
      "Reviewed public profiles that clients can find and book",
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

// The founder's story (told to us 11 Nov 2026). Every fact here is the
// founder's. Nothing is added: no name, date, number or scene, no "first", and
// nothing about other owners or about what the horses' previous keepers knew.
// The only words that are ours join one fact to the next. An independent
// review of 571868ed found earlier wording that went further than that, and it
// was removed. The text is still the founder's to approve.
export const FOUNDER_TEASER = {
  // No brand name here: the eyebrow style is uppercase, and the name is never
  // set in capitals.
  eyebrow: "Why we built it",
  title: "Three horses, and what each of them needed.",
  body: "Two were bought sight unseen and were not the horses described. The third, an off-the-track Thoroughbred who had earned six figures racing, arrived with a Coggins and a travel approval, and nothing else. Reconstructing what each of them needed is where EquineSync began.",
  link: "Read the founder's story",
};

export const FOUNDER_STORY = {
  eyebrow: "Our story",
  title: ["Three horses, and ", "what each of them needed", "."],
  intro: "EquineSync started with three horses, and with the work of reconstructing what each of them needed.",
  sections: [
    {
      heading: "Two horses, bought sight unseen",
      paragraphs: [
        "We bought two horses sight unseen. Neither turned out to be the horse that had been described to us.",
      ],
    },
    {
      heading: "A six-figure racehorse, a Coggins and a travel approval",
      paragraphs: [
        "Then we bought a third: an off-the-track Thoroughbred who had earned six figures racing.",
        "Despite that record, the horse arrived with a Coggins and a travel approval. Nothing else.",
      ],
    },
    {
      heading: "Reconstructing what each horse needed",
      paragraphs: [
        "We reconstructed their training. We reconstructed what each of them needed for shoeing and for diet. We learned what they wanted, what they liked, and what kind of living situation suited each of them best.",
        "Today all three are ridden daily, by me, by my daughter or by our trainer.",
        "That experience is why I built EquineSync.",
      ],
    },
  ],
  // The band under the story is the company speaking, not the founder: its
  // cards are product copy. The intro restates the aims the founder gave.
  beliefsHeading: "What EquineSync stands for",
  beliefsIntro: "More openness and better communication between a horse's owner and the barn, trainer and care providers who look after it. The horse first. The horse's story and record kept intact. A product that holds up in real barn life.",
  signature: "Founder, EquineSync",
};
