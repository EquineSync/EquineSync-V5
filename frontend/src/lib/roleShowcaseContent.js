// Copy for "See it for your role": the role switcher on the landing page and
// the role pages at /for/<role>. The founder, 21 Nov 2026: "depending on the
// role the customer is considering they can see the functionalities in action."
//
// The same rules as lib/landingContent.js. Marketing copy is written against
// the build plan (founder, 11 Nov 2026), but every function named here is a
// screen that exists in the app: the comment beside each line names the route
// and page it restates, so a claim can be checked against the code. Captures
// are real screens of a sample barn (FF-45-R004), and the pages say so.
//
// Each role's `signup` is the sign-up link for the first profile type that
// creates that role, the same links the landing page uses (FD-2026-09-09-30).

export const ROLE_ORDER = ["barns", "trainers", "owners", "riders", "providers"];

export const ROLE_SAMPLE_NOTE = "Every screen here is EquineSync itself, showing a sample barn. The people and horses are not real.";

export const ROLES = {
  barns: {
    id: "barns",
    path: "/for/barns",
    tab: "Barns",
    who: "Barn owners and managers",
    signup: "/signup?profile_type=equine_facility_owner&role=barn_owner",
    join: "Join as a barn",
    switcher: {
      title: "Run the day from one board, and keep every owner in the loop.",
      points: [
        "Today's care and chores for every horse, ticked off as they are done", // /today (Today.jsx, "Tasks")
        "Every stall on one map, and the arena on a shared schedule", // /stall-map, /arena-schedule
        "Owner updates, requests and invoices drawn from the same records", // /review-queue, /billing/drafts
      ],
      capture: "barnToday",
    },
    page: {
      eyebrow: "For barn owners and managers",
      title: ["The whole barn, ", "on one board", "."],
      body: "Feeding, turnout, medications and chores for every horse, the stalls and arenas they use, the owners who pay for them and the staff who do the work. Each person sees the part that is theirs, and the barn sees all of it.",
      capture: "barnToday",
      captureFrame: "browser",
      captureCaption: "Today's board: a bring-in is ticked off as it is done. Sample barn.", // /today: grouped by urgency (task_engine.py /tasks/today)
      othersTitle: ["The people your barn works with ", "see their part", " too."],
      rows: [
        {
          id: "stalls",
          eyebrow: "Stalls",
          title: "Every horse in its place, on one map.",
          body: "The stall map shows who is where, which stalls are open, which are held for an arrival and which are out of use.", // /stall-map (StallMap.jsx); statuses occupied, open, hold, maintenance
          points: [
            "Occupied, open, held and out-of-use stalls counted at a glance",
            "A stall held for a horse that has not arrived yet",
            "Stalls moved around the grid to match the barn", // StallMap.jsx: the arrows on each stall card
          ],
          captures: [
            { key: "barnStalls", frame: "browser", span: 12, caption: "At the barn: the stall map" },
          ],
        },
        {
          id: "arena",
          eyebrow: "Arena schedule",
          title: "Book the arena without the back-and-forth.",
          body: "The barn keeps one schedule of lessons, open rides, bookings and footing work, and publishes it to owners. A requested slot is confirmed in one step.", // /arena-schedule (ArenaSchedule.jsx); status buttons
          points: [
            "Lessons, open rides, bookings and maintenance in one list",
            "Owners see when the arena is taken, never who has booked it", // routes/backlog.py _arena_schedule_payload owner_view
            "A note to everyone, like Thursday's closure",
          ],
          captures: [
            { key: "barnArena", frame: "browser", span: 8, caption: "At the barn: a requested slot is confirmed" },
            { key: "ownerSchedule", frame: "phone", span: 4, caption: "On the owner's phone" },
          ],
        },
        {
          id: "updates",
          eyebrow: "Owners in the loop",
          title: "Write it once. The owner reads it beside their horse.",
          body: "A manager writes a note on a horse and publishes it. It reaches that horse's owner, in their portal, with nothing retyped into a text thread.", // horse profile Updates tab -> /owner-portal
          points: [
            "Drafts stay private until they are published",
            "Sensitive updates go through review before they are sent", // /review-queue
            "Each owner sees only their own horses",
          ],
          captures: [
            { key: "barnUpdate", frame: "browser", span: 8, caption: "At the barn: the manager publishes an update" },
            { key: "ownerUpdates", frame: "phone", span: 4, caption: "On the owner's phone" },
          ],
        },
        {
          id: "broadcasts",
          eyebrow: "Barn-wide updates",
          title: "One message to everyone, without a group chat.",
          body: "Before a broadcast goes out, the barn sees exactly who will receive it. Replies come back as private conversations.", // /broadcasts
          points: [
            "The audience is reviewed by name, every time",
            "A minor is reached through their guardian",
            "Delivered and read counts, so nobody has to ask twice",
          ],
          captures: [
            { key: "ownerBroadcast", frame: "phone", span: 4, caption: "On every client's phone" },
            { key: "barnBroadcast", frame: "browser", span: 8, caption: "At the barn: review the audience, then send" },
          ],
        },
      ],
      more: {
        title: "Everything else a barn runs on",
        groups: [
          {
            title: "Horses and care",
            points: [
              "Care plans staff acknowledge when they change", // /care/instruction-reviews ("Changed instructions")
              "Feeding and turnout plans, and every medication dose recorded once", // /feed, /turnout, /medications
              "Health alerts and incident reports", // /health, /incidents
            ],
          },
          {
            title: "Stalls, arenas and the yard",
            points: [
              "A stall map that shows which horse is where", // /stall-map ("Stalls & Locations")
              "An arena schedule owners can see", // /arena-schedule: owners' "Barn Schedule" and the Owner Portal arena card (horse_owner); no guardian menu item links it
              "Maintenance issues, equipment and inventory", // /maintenance, /equipment, /inventory
            ],
          },
          {
            title: "Staff and shifts",
            points: [
              "Today's tasks, and each person's own list", // /today, /my-work ("My Tasks")
              "Staff schedules and a time clock", // /staff, /time-clock
              "Shift handoffs so nothing is lost between shifts", // /handoff-reports
            ],
          },
          {
            title: "Arrivals, moves and providers",
            points: [
              "Arrivals and departures as a managed process", // /horse-stays ("Arrivals & Departures")
              "Moving a horse between barns, with its history", // /horse-moves, /horse-transfers
              "Vet and farrier visits for several horses at once", // /care/group-visits ("Group provider visits")
            ],
          },
          {
            title: "Money and paperwork",
            points: [
              "Invoice lines drafted from recorded work, for you to approve", // /billing/drafts ("Invoice drafts")
              "Lesson packages clients can buy", // /lesson-packages
              "Documents and signatures on the exact version read", // /forms-signatures
            ],
          },
          {
            title: "Seeing how it is going",
            points: [
              "Reports where every number says where it came from", // /reports
              "AI drafts you review before anything is saved", // /ai-automation ("AI Drafts")
              "Messages that keep their context", // /messaging
            ],
          },
        ],
      },
    },
  },
  trainers: {
    id: "trainers",
    path: "/for/trainers",
    tab: "Trainers",
    who: "Trainers and instructors",
    signup: "/signup?profile_type=horse_trainer&role=trainer",
    join: "Join as a trainer",
    switcher: {
      title: "Lessons, training and every rider's progress, in one place.",
      points: [
        "Private and group lessons, with a roster and a waitlist", // /lessons, group lesson editor and date roster (#1580-#1582)
        "A training log the horse's owner can read", // /training; owners' /my-horses/training ("Training Notes")
        "Rider assessments and practice lists", // /rider-assessments, /rider-practice
      ],
      capture: null,
    },
  },
  owners: {
    id: "owners",
    path: "/for/owners",
    tab: "Owners and families",
    who: "Horse owners, parents and guardians",
    signup: "/signup?profile_type=horse_owner&role=horse_owner",
    join: "Join as an owner",
    switcher: {
      title: "Know how your horse's day went, without chasing anyone.",
      points: [
        "Updates from the barn, beside the horse they are about", // /owner-portal
        "Daily care, training notes and health in one place", // /my-horses/care, /my-horses/training, /my-horses/health
        "Requests, lessons and bills, for you and for your children", // /my-horses/requests, /my-lessons, /owner-portal; guardian "Rider Overview"
      ],
      capture: "ownerUpdates",
      captureFrame: "phone",
    },
    page: {
      eyebrow: "For horse owners, parents and guardians",
      title: ["Know how your horse's day went, ", "without chasing anyone", "."],
      body: "The barn records the care and the training as the work is done, and sends its bills here. You read them on your phone, beside the horse they are about, and ask the barn when you need something. Parents see their children's lessons the same way.", // /owner-portal, /my-horses/*, /my-bills, /my-lessons
      capture: "ownerUpdates",
      captureFrame: "phone",
      captureCaption: "Updates from the barn on the owner's phone. Sample barn.",
      othersTitle: ["Everyone who cares for your horse ", "works from the same record", "."],
      rows: [
        {
          id: "day",
          eyebrow: "Care, training and the arena",
          title: "Your horse's day, from the barn's own records.",
          body: "What your horse eats, when it goes out, how its training is going and when the arena is free. Each comes from what the barn and the trainer recorded, not from a retelling.", // owner care ledger (/owner/horses/:id), /my-horses/training, /arena-schedule
          points: [
            "Current care instructions for each of your horses", // OwnerCareLedger: "Current care instructions"
            "Training sessions your trainer shares with you", // "Shared by your trainer" (POST /training/{id}/share)
            "The barn's arena schedule, without other clients' names", // routes/backlog.py _arena_schedule_payload owner_view
          ],
          captures: [
            { key: "ownerCare", frame: "phone", span: 4, caption: "Juniper's care instructions" },
            { key: "ownerTraining", frame: "phone", span: 4, caption: "Atlas's training notes" },
            { key: "ownerSchedule", frame: "phone", span: 4, caption: "The barn's arena schedule" },
          ],
        },
        {
          id: "bills",
          eyebrow: "Bills",
          title: "The full cost, before you pay.",
          body: "Each bill lists what it is for and the dates the work was done, then any service fee and the amount due.", // /my-bills (OwnerBillingCard)
          points: [
            "Every line with its service dates",
            "The service fee shown before you pay",
            "A voided bill stays on the record, marked void",
          ],
          captures: [
            { key: "ownerBill", frame: "browser", span: 10, caption: "An owner's bill for November" },
          ],
        },
        {
          id: "broadcasts",
          eyebrow: "From the barn",
          title: "When the barn tells everyone, you hear it too.",
          body: "Barn-wide updates arrive in the app, and a reply goes privately to the barn, not to everyone else.", // /broadcasts/received, BroadcastReceived reply
          points: [
            "Replies stay between you and the barn",
            "A young rider's updates reach their guardian",
            "Every update kept, so you can look back",
          ],
          captures: [
            { key: "ownerBroadcast", frame: "phone", span: 4, caption: "On the owner's phone" },
            { key: "barnBroadcast", frame: "browser", span: 8, caption: "At the barn: the audience is reviewed, then the update is sent" },
          ],
        },
      ],
      more: {
        title: "Everything else for owners and families",
        groups: [
          {
            title: "Your horse's record",
            points: [
              "Health information and documents for each horse", // /my-horses/health
              "Questions and care requests to the barn", // /my-horses/requests ("Ask the barn")
              "Moving a horse, or transferring one to a new owner", // /horse-moves, /horse-transfers
            ],
          },
          {
            title: "Parents and guardians",
            points: [
              "Each child's lessons and schedule", // /my-lessons (guardian "Rider Overview", "Schedule")
              "Lesson packages you can buy for them", // /lesson-packages (ROLE_GROUPS.lessonPackageBuyers includes parent)
              "Documents and bills for the lessons you pay for", // /owner-documents, guardian "Billing" (/owner-portal)
            ],
          },
          {
            title: "Your own account",
            points: [
              "Your own lessons and lesson packages", // /my-lessons, /lesson-packages
              "Messages with your barn", // /messaging
              "A plan of your own if your barn is not on EquineSync", // individual owner plan: INDIVIDUAL_OWNER_NAVIGATION, /billing/subscription
            ],
          },
        ],
      },
    },
  },
  riders: {
    id: "riders",
    path: "/for/riders",
    tab: "Riders",
    who: "Riders over 18",
    signup: "/signup?profile_type=rider_lesson_participant&role=rider",
    join: "Join as a rider",
    switcher: {
      title: "Your lessons and what to practise, in your own account.", // /my-lessons: schedule and "Practice list"
      points: [
        "Your lesson schedule, and what is booked next", // /my-lessons ("Schedule", "Lessons")
        "Documents your barn shares with you, and where each one stands", // /owner-documents: status only; staff record acknowledgements (FormsSignatures)
        "Messages and barn-wide updates from your barn", // /messaging, /broadcasts/received
      ],
      capture: null,
    },
  },
  providers: {
    id: "providers",
    path: "/for/providers",
    tab: "Vets and farriers",
    who: "Vets, farriers and other service providers",
    signup: "/signup?profile_type=veterinarian_equine_health_professional&role=service_provider",
    join: "Join as a provider",
    switcher: {
      title: "See the horses you have been granted, and nothing else.",
      points: [
        "Visit requests from clients, accepted into your own visit list", // /service-provider/visits (ProviderVisits.jsx)
        "Recommendations that change nothing until the owner accepts them", // /service-provider/recommendations ("Nothing changes until it's accepted")
        "Invoices for your visits, paid through EquineSync", // /service-provider/invoices
      ],
      capture: null,
    },
  },
};

// Own keys only, so a path like /for/constructor finds no role.
export const roleById = (id) => (Object.prototype.hasOwnProperty.call(ROLES, id) ? ROLES[id] : null);
