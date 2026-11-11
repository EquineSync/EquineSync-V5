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

// What the company stands for. Four, in the founder's own order.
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
    // FF-09, FF-11, FF-28
    body: "One entry, two views. When the barn records what was fed, given, ridden or changed, the owner reads that same entry, not a retelling of it. Questions reach the right person, and an update is read by someone at the barn before it reaches you.",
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
    body: "Barns have dead spots, full hands and constant interruptions. Record work with no signal and it waits on your phone, marked pending, then syncs once when you are back in range. Get pulled away halfway, or have two people act at once, and nothing is lost or recorded twice.",
  },
];

// Each row sets what horse people are used to beside what EquineSync does.
export const DIFFERENCES = [
  {
    id: "one_record",
    usual: "The owner hears about it later, in a text, if someone remembers.",
    here: "The owner and the barn read one record of what was done, as it is recorded.", // FF-09
  },
  {
    id: "structured_care",
    usual: "Care instructions live in a group chat and a whiteboard.",
    here: "Care plans are structured and dated. Only authorised people change them, and staff acknowledge each change.", // FF-08
  },
  {
    id: "orders_stay",
    usual: "A dose or a shoeing note gets retyped, and drifts.",
    here: "A vet's or farrier's order stays in their words. The same dose cannot be given twice by mistake.", // FF-10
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
      "Medications given by qualified people, never doubled",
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
      "Verified public profiles that clients can find and book",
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
      "Invoices built from recorded work, not from memory",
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
      "Export your data, or close your account, whenever you choose",
    ],
  },
];

// "See it work". Each item is a real screen of a sample barn, never a mock-up
// (FF-45-R004: a demonstration says plainly that its data is synthetic).
export const SHOWCASE_NOTE = "Every screen here is EquineSync itself, showing a sample barn. The people and horses are not real.";

export const FOUNDER_TEASER = {
  eyebrow: "Why EquineSync exists",
  title: "Three horses arrived with almost none of their history.",
  body: "Two were bought sight unseen and were not the horses described. The third, a Thoroughbred who earned six figures on the track, arrived with a Coggins and a travel approval, and nothing else. Rebuilding what each of them needed is where EquineSync began.",
  link: "Read the founder's story",
};

// The founder's story (told to us 11 Nov 2026). Every fact is the founder's:
// no name, date or detail is added. The connecting sentences are ours, and the
// whole text is the founder's to approve before it is promoted.
export const FOUNDER_STORY = {
  eyebrow: "Our story",
  title: ["Three horses, and ", "almost no history", "."],
  intro: "EquineSync started with three horses and a list of questions nobody could answer.",
  sections: [
    {
      heading: "Two horses, bought sight unseen",
      paragraphs: [
        "We bought our first two horses sight unseen. Neither turned out to be the horse that had been described to us.",
        "It is not an unusual story. Plenty of horse owners have their own version of it. A horse changes hands, and what the last person knew about that horse stays behind.",
      ],
    },
    {
      heading: "A six-figure racehorse, and two pieces of paper",
      paragraphs: [
        "Then we bought a third: an off-the-track Thoroughbred who had earned six figures racing. A horse does not have a career like that without years of careful feeding, shoeing and training behind it.",
        "That horse arrived with a Coggins and a travel approval. Nothing else. No feed chart, no shoeing record, no training notes.",
      ],
    },
    {
      heading: "Starting again from a blank page",
      paragraphs: [
        "So we started again, three times over. We reconstructed their training. We worked out what each one needed from a farrier and what each one needed in a feed bucket. We learned what they wanted, what they liked, and what kind of living situation suited each of them best.",
        "It took time, and it worked. Today all three are ridden daily, by me, by my daughter or by our trainer.",
      ],
    },
    {
      heading: "None of it should have been lost",
      paragraphs: [
        "Every one of those horses had a history before they reached us. Somebody knew what they ate, how they were shod and how they went under saddle. That knowledge existed. It simply did not travel with the horse.",
        "That experience is why I built EquineSync.",
      ],
    },
  ],
  beliefsHeading: "What I wanted it to do",
  beliefsIntro: "Four things, and the product is built around them.",
  closing: "If you have ever stood in a barn aisle trying to work out what a horse was fed last month, EquineSync was built for you, and for the horse.",
  signature: "Founder, EquineSync",
};
