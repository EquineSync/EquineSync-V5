# Launch materials: store listings and press sheet

Approved by the founder, 20 Dec 2026, with all four recommendations (see Decisions). Every word the App Store and Google Play listings carry, and a
one-page press and partner sheet. The six screenshot captions and the feature graphic are
already approved (tier 2 copy, section 6) and are not repeated here.

Each store field is in its own box, exactly as it is pasted into the store console. The
character counts beside them come from `scripts/check_launch_materials.py`, which also checks
the word rules below.

## Rules this copy follows

- **Led by the approved positioning.** Each listing opens with "the operating system for the life
  of a horse" and option A of `positioning-outline.md` (founder, 20 Dec 2026).
- **Drawn from approved words.** The lines come from the public site
  (`frontend/src/lib/landingContent.js`, `frontend/src/lib/roleShowcaseContent.js`) and the
  approved tier 2 copy, and stay inside their claims. Every build-plan feature is written as
  available (founder, 11 Nov 2026).
- **Checked against the build before upload.** Apple and Google reject a listing that
  describes something the submitted app does not do. On the day of upload, each line is
  checked against that build. A line whose feature is not in it is left out of that release.
- **Never used:** certified, guarantee, HIPAA, secure, compliant, verified, licensed, vetted,
  qualified.
- **Store rules:** no prices, trial lengths or discounts; no "best", "#1", "top", "free" or
  rankings; no emoji and no words in capitals; no other company's or app's name; no
  customer quotes until a real, approved one exists.
- **People:** no sample-barn names. The founder's words appear only on the press sheet, word
  for word from the approved story.
- US English. Titles in Title Case.

---

## 1. App Store (iPhone and iPad)

### Name (30 characters)

```text
EquineSync
```

### Subtitle (30 characters)

```text
Horse Care for the Whole Barn
```

Shown under the name in search, so it carries the words people search for: horse, care, barn.

### Promotional text (170 characters)

```text
The operating system for the life of a horse. Care, training, barn, billing and history in one place for owners, barns, trainers, vets and farriers, even with no signal.
```

This line can be changed at any time without a new app review, so it is the place for later
announcements.

### Keywords (100 characters, commas, no spaces)

```text
horse,barn,stable,boarding,farrier,vet,lessons,trainer,riding,feed,ledger,passport,show,care,owner
```

Apple already searches the name and subtitle, so their words are not repeated here except
"care", "horse" and "barn", which matter most. Apple ignores a keyword typed twice, so a
later edit can swap them for others.

### Description (4,000 characters)

```text
The operating system for the life of a horse.

EquineSync brings a horse's care, training, health records, barn operations, billing and history into one place, shared by everyone in the horse's circle: owners, riders, barns, trainers, vets and farriers. Each person sees what they need, the barn's work is recorded once, and the horse's story follows it from barn to barn and owner to owner.

The horse's whole life, in one place
• Daily care: feeding, turnout, medications and care plans
• Training, lessons and shows
• Health records, with vet and farrier orders kept in their words
• Stalls, paddocks, arenas, staff, equipment and inventory
• Invoices, lesson packages, and agreements signed on the exact version read
• A horse passport and ledger that keep the history whole

Written once in the barn
When the barn records what was fed, given, ridden or changed, the owner's view is drawn from that same entry, not from a retelling of it. Nothing is retyped, and nothing is lost in a text thread.

For barns and barn managers
• Feeding, turnout and care plans your staff acknowledge
• Stalls, paddocks and arenas on a shared schedule
• Staff shifts, handoffs and open work that gets claimed
• Owner updates written once, with sensitive ones reviewed before they are sent
• Invoice lines drafted from recorded work, for a person to approve

For horse owners
• A horse ledger and horse passport that stay current
• Updates from your barn, drawn from the same entry the barn recorded
• Requests you can follow through review to a decision
• Your horse's care history goes with it when it moves barns or changes hands

For trainers and instructors
• Training programs and a daily work queue
• Lesson booking, packages and credits clients can see
• Shows and clinics: entries, ride times, hauling and costs

For riders and families
• One account, even if you are an owner, a trainer and a parent
• Guardians always present for young riders

For vets, farriers and other service providers
• You see only the horses you have been granted
• Visits prepared in advance, results recorded per horse
• Your orders stay in your words: the barn carries them out and cannot quietly rewrite them
• Access lasts as long as the work

Works in the barn
• iPhone, iPad, Android and the web, one account
• Record with no signal. It waits on your phone, marked pending, and syncs once when you are back in range.
• Get pulled away halfway, and what you entered is kept

AI that proposes, never decides
• Drafts and suggestions with their evidence shown
• You review the exact version before anything is saved
• No health scores and no diagnoses, by design

Your account and your data
• Export your own records
• See what is kept before you close your account

Subscriptions
EquineSync offers subscription plans, bought in the app. A subscription renews automatically unless it is canceled at least 24 hours before the end of the current period. You can manage or cancel it in your App Store account settings. Plans and prices: www.equine-sync.com/pricing

Terms of Use: www.equine-sync.com/terms
Privacy Policy: www.equine-sync.com/privacy

Built by horse owners for the people who care for horses.
Every Horse. Every Task. In Sync.
```

The Subscriptions paragraph and the two links are there because the app sells subscriptions
that renew automatically: Apple asks for a link to the terms of use in the description or in
the license agreement field.

### What's New, first release (4,000 characters)

```text
Welcome to EquineSync, the operating system for the life of your horse: its care, training, barn, billing and history in one place.
```

### Links and settings

| Field | Value |
|---|---|
| Support URL | https://www.equine-sync.com/support |
| Marketing URL | https://www.equine-sync.com |
| Privacy Policy URL | https://www.equine-sync.com/privacy |
| Primary category | Business |
| Secondary category | Productivity |
| Copyright | 2026 `[Company legal name]` |

---

## 2. Google Play (phones and tablets)

### App name (30 characters)

```text
EquineSync: Barn & Horse Care
```

### Short description (80 characters)

```text
The operating system for a horse's life: care, training, barn and billing.
```

### Full description (4,000 characters)

The App Store description, with the Subscriptions paragraph worded for Google Play:

```text
The operating system for the life of a horse.

EquineSync brings a horse's care, training, health records, barn operations, billing and history into one place, shared by everyone in the horse's circle: owners, riders, barns, trainers, vets and farriers. Each person sees what they need, the barn's work is recorded once, and the horse's story follows it from barn to barn and owner to owner.

The horse's whole life, in one place
• Daily care: feeding, turnout, medications and care plans
• Training, lessons and shows
• Health records, with vet and farrier orders kept in their words
• Stalls, paddocks, arenas, staff, equipment and inventory
• Invoices, lesson packages, and agreements signed on the exact version read
• A horse passport and ledger that keep the history whole

Written once in the barn
When the barn records what was fed, given, ridden or changed, the owner's view is drawn from that same entry, not from a retelling of it. Nothing is retyped, and nothing is lost in a text thread.

For barns and barn managers
• Feeding, turnout and care plans your staff acknowledge
• Stalls, paddocks and arenas on a shared schedule
• Staff shifts, handoffs and open work that gets claimed
• Owner updates written once, with sensitive ones reviewed before they are sent
• Invoice lines drafted from recorded work, for a person to approve

For horse owners
• A horse ledger and horse passport that stay current
• Updates from your barn, drawn from the same entry the barn recorded
• Requests you can follow through review to a decision
• Your horse's care history goes with it when it moves barns or changes hands

For trainers and instructors
• Training programs and a daily work queue
• Lesson booking, packages and credits clients can see
• Shows and clinics: entries, ride times, hauling and costs

For riders and families
• One account, even if you are an owner, a trainer and a parent
• Guardians always present for young riders

For vets, farriers and other service providers
• You see only the horses you have been granted
• Visits prepared in advance, results recorded per horse
• Your orders stay in your words: the barn carries them out and cannot quietly rewrite them
• Access lasts as long as the work

Works in the barn
• Android phones and tablets, iPhone, iPad and the web, one account
• Record with no signal. It waits on your phone, marked pending, and syncs once when you are back in range.
• Get pulled away halfway, and what you entered is kept

AI that proposes, never decides
• Drafts and suggestions with their evidence shown
• You review the exact version before anything is saved
• No health scores and no diagnoses, by design

Your account and your data
• Export your own records
• See what is kept before you close your account

Subscriptions
EquineSync offers subscription plans, bought in the app. A subscription renews automatically until you cancel it, which you can do at any time in Google Play. Plans and prices: www.equine-sync.com/pricing

Terms of Use: www.equine-sync.com/terms
Privacy Policy: www.equine-sync.com/privacy

Built by horse owners for the people who care for horses.
Every Horse. Every Task. In Sync.
```

### Release notes, first release (500 characters)

```text
Welcome to EquineSync, the operating system for the life of your horse: its care, training, barn, billing and history in one place.
```

### Links and settings

| Field | Value |
|---|---|
| Website | https://www.equine-sync.com |
| Contact email | support@equine-sync.com |
| Privacy policy | https://www.equine-sync.com/privacy |
| Category | Business |
| Tags | Up to five from Google's list, chosen in the console on the day: business management, scheduling, productivity |

---

## 3. Press and partner sheet (US Letter, one page)

For journalists, show organizers, associations and possible partners. Laid out by
`scripts/build_brand_press_sheet.py` in `../press/`, in the lilac look; every word it draws is
checked against this section. Labels are in Title Case.

- **Headline:** EquineSync. Every Horse. Every Task. In Sync.
- **In One Line:**
  EquineSync is the operating system for the life of a horse, shared by everyone who cares
  for it: owners, riders, barns, trainers, vets and farriers.
- **What It Is** (option A of `positioning-outline.md`, approved 20 Dec 2026):
  EquineSync is the operating system for the life of a horse. It brings the horse's care,
  training, health records, barn operations, billing and history into one place, shared by
  everyone in the horse's circle: owners, riders, barns, trainers, vets and farriers. Each
  person sees what they need, the barn's work is recorded once, and the horse's story
  follows it from barn to barn and owner to owner. It runs on iPhone, iPad, Android and the
  web, and it works in the barn with no signal.
- **Why It Was Built** (word for word from the approved story):
  > It started with me standing in the barn aisle, looking at Valencia and wishing she could
  > tell me how her training was going.
  >
  > I knew I couldn't be the only owner who felt that frustration: no communication, no
  > accountability, no transparency, and no reason to trust.
  >
  > I built EquineSync because the people who care for our horses should be on the same page
  > as the people who love them.

  — `[Founder name]`, Founder (decision 3: the builder sets the founder's name here on the
  laid-out sheet; it is not written into this public file)
- **Who It Is For:** barn owners and managers · barn staff · horse owners · riders and
  their families · trainers and instructors · vets, farriers and other service providers
- **What Sets It Apart:**
  - **The horse comes first.** A vet's or farrier's order stays theirs, and wellness notes
    are observations, never a score or a diagnosis.
  - **Owners and barns read the same record.** One entry, two views.
  - **The horse's story stays whole.** The care history goes with the horse when it moves
    barns or changes hands.
  - **Built for real barn life.** It works with no signal, and work is never recorded twice.
  - **AI proposes. A person decides.** Drafts show their evidence, and nothing is saved
    until someone reviews it.
- **Available On:** the App Store and Google Play `[store links: to come]`, and on the web
  at www.equine-sync.com
- **Fast Facts:** Website www.equine-sync.com · Founded 2026 · Based in Kansas City, MO
  (founder, 20 Dec 2026)
- **Press Contact:** press@equine-sync.com (decision 4)
- **Logos and Screenshots:** www.equine-sync.com/press
- **About EquineSync** (the boilerplate, for the end of a press release):
  EquineSync is the operating system for the life of a horse. Barns, owners, riders,
  trainers, vets and farriers run the horse's care, training, barn and business in one
  place, on iPhone, iPad, Android and the web, even where the barn has no signal. Built by
  horse owners for the people who care for horses. www.equine-sync.com

---

## Decisions

Decided by the founder on 20 Dec 2026: all four as recommended.

1. **Subtitle and store names.** "Horse Care for the Whole Barn" as the App Store subtitle,
   and "EquineSync: Barn & Horse Care" as the Google Play app name. Google has no subtitle,
   so its app name carries the search words.
2. **Store category.** Business, with Productivity second on the App Store. Barns, trainers
   and providers are the ones who subscribe.
3. **Founder credit on the press sheet.** The founder's name and "Founder" under the three
   sentences, so a journalist can quote them. The repository is public, so the name is set
   only on the laid-out sheet.
4. **Press contact.** press@equine-sync.com, forwarding to the founder, kept apart from
   support@equine-sync.com. The address has to be set up before the sheet is sent out.
