# Tier 2 marketing copy

Approved by the lead, 15 Nov 2026, with three edits (applied below). On 17 Nov the lead changed
"history" to "care history" in two lines: a sale passes on the horse's care history, not every
note about it (FF-31-R009).

Every word that tier 2's templates will carry: the post templates, three sell sheets, the
deck template, letterhead and proposal template, the flyer and poster, app-store captions
and display ads. Nothing here is laid out yet; the builder reads this file once it is approved.

## Rules this copy follows

- **Against the build plan:** every planned feature is written as available (founder,
  11 Nov 2026). The wording is drawn from the public landing page
  (`frontend/src/lib/landingContent.js`, `frontend/src/pages/Landing.jsx`), which already
  follows these rules, and stays inside its claims.
- **Never used:** "certified", "guarantee", "HIPAA", "secure", "compliant", "verified",
  "licensed", "vetted".
- **No claims about providers' credentials.** Nothing says EquineSync checks, verifies or
  approves a provider (Q24 is open). The landing line "Medications given by qualified
  people" is not used, because it implies a check.
- **No health-data claims**, about horses or riders: horse care is described as care
  (medications, vet and farrier visits, wellness notes), never as health data or health
  records.
- **No prices, trial lengths or discounts.** Every piece points to the live pricing section
  at www.equine-sync.com/#pricing instead.
- **No founder's-story content**, and no line about who built EquineSync.
- **Placeholders, never invented values:**
  - `[Name]`, `[Title]`, `[Phone]`, `[Email]`, `[Mailing address]`;
  - `[Barn or client name]`, `[Prepared by]`, `[Presentation title]`, `[Date]`, `[Your words]`;
  - `[Customer quote]` and `[Customer name, role]`, used only for a real, approved quote;
  - `[Number]` and `[What it counts]`, used only for a real figure.
- **Sample screens** in app-store frames come from the staging sample barn. The frames say
  so in their small print. App stores also require a screenshot to
  show the app as it is: a caption is used only with a real sample-barn screen of that
  feature behind it, and dropped otherwise.
- **Character limits** are counted, and the tagline counts too.

Web address on every piece: **www.equine-sync.com**. Every QR code opens https://www.equine-sync.com
(the founder, 17 Dec 2026; drawn by `scripts/brand_qr.py`). Tagline: **Every Horse. Every Task. In Sync.**

---

## 1. Post templates (1080×1350 and 1080×1080, on the tier 1 backgrounds)

Each template has a fixed label, slots for the poster's own words, and an example fill
drawn from the landing page. Only the fixed labels are drawn into the template files;
the example fills appear only on the overview sheet.

### 1a. Tip of the week
- Fixed label: **Barn tip**
- Slots: `[Tip headline]` (up to 8 words), `[Tip, 1–3 short sentences]`
- Example fill: **Write it once, in the barn.** Record a feed change as you make it, and
  the owner's view is drawn from that same entry. Nothing retyped, nothing lost in a text thread.

### 1b. Feature spotlight
- Fixed label: **Inside EquineSync**
- Slots: `[Feature name]`, `[What it does, one sentence]`, up to three `[Point]` lines
- Example fill: **Works with no signal.** Record work in a barn aisle with no signal. It
  waits on your phone, marked pending, then syncs once when you are back in range.
  - Nothing recorded twice
  - Kept if you are pulled away
  - iPhone, Android and the web, one account

### 1c. Quote
- Fixed label: none
- Slots: `[Customer quote]`, `[Customer name, role]`
- Rule: only a real quote, with that person's approval to publish it. No example fill.

### 1d. By the numbers
- Fixed label: **By the numbers**
- Slots: `[Number]`, `[What it counts]`, `[Source, one line]`
- Rule: only a real, sourced figure. No example fill.

### 1e. Announcement
- Fixed label: **New in EquineSync**
- Slots: `[Headline]`, `[What changed, 1–2 sentences]`, call to action
- Call to action: **See it at www.equine-sync.com**
- Example fill: **One message to the whole barn.** Before a broadcast goes out, the barn
  sees exactly who will receive it. Replies come back as private conversations.

### 1f. Countdown
- Fixed label: **Coming up**
- Slots: `[Event name]`, `[Date]`, `[Days to go]`, `[One line about it]`
- No example fill: it is used only for a real event.

---

## 2. Sell sheets (US Letter, one page each)

### 2a. For barns and barn managers
- **Headline:** Run the barn from one shared record.
- **Subhead:** Feeding, care, staff, scheduling and billing in one place, with owners kept
  up to date from the same entries your team records.
- **What you get:**
  - Feeding, turnout and care plans your staff acknowledge
  - Stalls, paddocks and arenas on a shared schedule
  - Staff shifts, handoffs and open work that gets claimed
  - Owner updates written once; sensitive ones reviewed before they are sent
  - Invoice lines drafted from recorded work, for a person to approve
  - Works in a barn aisle with no signal, and syncs when you are back
- **How it starts:**
  1. Add your horses, stalls and paddocks.
  2. Invite your staff and your owners.
  3. Record the day's work; owners see what is theirs.
- **Call to action:** See plans and pricing at www.equine-sync.com/#pricing
- **Footer:** EquineSync · Every Horse. Every Task. In Sync. · QR code to https://www.equine-sync.com

### 2b. For horse owners and trainers
- **Headline:** Everyone who cares for your horse, on the same page.
- **Subhead:** One shared record of what was planned, what was done and what changed, so
  nobody is left guessing.
- **For owners:**
  - A horse ledger and horse passport that stay current
  - Updates from your barn, drawn from the same entry the barn recorded
  - Requests you can follow through review to a decision
  - Your horse's care history goes with it when it moves barns or changes hands
- **For trainers:**
  - Training programmes and a daily work queue
  - Lesson booking, packages and credits clients can see
  - Shows and clinics: entries, ride times, hauling and costs
- **Call to action:** Join at www.equine-sync.com
- **Footer:** EquineSync · Every Horse. Every Task. In Sync. · QR code to https://www.equine-sync.com

### 2c. For vets, farriers and other service providers
- **Headline:** Every visit prepared before you arrive.
- **Subhead:** Barns and owners share the horses you treat, and you see the horses shared
  with you.
- **What you get:**
  - Visits prepared in advance, results recorded per horse
  - A vet's or farrier's orders stay in their words: the barn carries them out and cannot quietly rewrite them
  - Messages that keep their context
  - Visit invoices paid through EquineSync
  - A public profile, once it's published, that clients can find and book
- **Access lasts as long as the work:** a barn or owner can end your access to a horse when
  the work is done.
- **Call to action:** See plans and pricing at www.equine-sync.com/#pricing
- **Footer:** EquineSync · Every Horse. Every Task. In Sync. · QR code to https://www.equine-sync.com

---

## 3. Deck template (16:9)

- **Title slide:** `[Presentation title]` · `[Presenter name, role]` · `[Date]`, with the
  stacked lockup.
- **Section slide:** `[Section title]`
- **Content slide:** `[Slide title]`, `[Up to five points]`
- **Feature slide:** `[Feature name]`, `[One sentence]`, `[Screenshot from the sample barn]`
- **Pricing slide:** **Plans and pricing.** Current plans and prices are at
  www.equine-sync.com/#pricing.
  - Builder note, not on the slide: no figures are typed into the deck.
- **Closing slide:** **Every Horse. Every Task. In Sync.** · www.equine-sync.com ·
  `[Name]` · `[Email]`

---

## 4. Letterhead and proposal template (US Letter)

- **Letterhead:** horizontal lockup top left; footer line: www.equine-sync.com ·
  `[Phone]` · `[Email]` · `[Mailing address]`
- **Proposal template:**
  - **Title:** Proposal for `[Barn or client name]`
  - **Fields:** `[Date]` · `[Prepared by]`
  - **Sections:** What you asked for · What we propose · Plan and price · Next steps, each
    with `[Your words]` under it (Plan and price with the line below instead)
  - **Plan and price:** `[Plan name, price and billing cycle (monthly or annual), copied from
    www.equine-sync.com/#pricing on the date above]`. List prices only.
  - **Closing line:** Questions? `[Name]` · `[Email]` · `[Phone]`

---

## 5. Flyer (US Letter) and bulletin-board poster (11×17)

- **Headline:** Everyone who cares for your horse, on the same page.
- **Three lines:**
  - One shared record for owners, barns, trainers, vets and farriers
  - The horse's care history goes with it when it moves barns or changes hands
  - Works in the barn aisle, even with no signal
- **Call to action:** Scan to learn more · QR code to https://www.equine-sync.com
- **Footer:** www.equine-sync.com · Every Horse. Every Task. In Sync.

---

## 6. App-store screenshot captions (iPhone and Android frames)

Up to 6 frames, one caption each (up to 30 characters for the headline, 60 for the line
under it):

1. **One record for the whole barn** — Owners, barns, trainers, vets and farriers.
2. **Written once in the barn** — Owners see updates drawn from the barn's own entry.
3. **Works with no signal** — Record in the aisle. It syncs when you are back.
4. **The horse's story stays whole** — Ledger and passport go with the horse.
5. **Lessons, shows and training** — Booking, packages, entries and ride times.
6. **AI proposes. You decide.** — You review it before anything is saved.

Small print on every frame: Sample barn for illustration. (The founder, 17 Dec 2026. It replaces
"Sample barn. The people and horses are not real.", which is not true of every sample person and horse.)

**Google Play feature graphic (1024×500):** the horizontal lockup and the tagline
**Every Horse. Every Task. In Sync.** No other words.

---

## 7. Display and social ads

Two lines each: a headline of up to 30 characters and a call to action.

| Size | Headline | Call to action |
|---|---|---|
| 300×250 | One record for the whole barn. | See it work |
| 728×90 | Every horse, on the same page. | Learn more |
| 160×600 | Written once in the barn. | Learn more |
| 320×50 | Works with no signal. | Learn more |
| Meta 1080×1080 | One record for the whole barn. | See it work |
| Meta 1080×1920 | Written once in the barn. | See it work |

Every ad shows the logo with the tagline beneath it, except the 320×50, which can't carry it
at 14px (the lead, 15 Nov 2026). Each ad links to
www.equine-sync.com, or to `[Campaign address]` where a campaign gives one.

---

## Follow-up carried in tier 2

The banner tagline (tier 1 and the kit's banners) shows at 10–14px. The guide's minimum
is 14px, and three of the four banners fall under it. Tier 2 enlarges it to at least 14px
as shown, in both builders.
