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
              "An arena schedule owners can see", // /arena-schedule: owners' "Barn Calendar" and the Owner Portal arena card (horse_owner); no guardian menu item links it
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
              "AI drafts you review before anything is saved", // /ai-automation ("AI Assistant")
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
      capture: "trainerLessons",
      captureFrame: "browser",
    },
    page: {
      eyebrow: "For trainers and instructors",
      title: ["Lessons, training and every rider's progress, ", "in one place", "."],
      body: "Book private and group lessons, log each horse's training and share it with the owner, and keep every rider's work-on list between lessons. The barn sees the schedule, and each family sees what is theirs.", // /lessons, /training, /rider-practice; /my-lessons for riders and guardians
      capture: "trainerLessons",
      captureFrame: "browser",
      captureCaption: "The lesson program: upcoming lessons, safety stops and riders. Sample barn.",
      othersTitle: ["The riders, owners and barns you work with ", "see their part", " too."],
      rows: [
        {
          id: "group",
          eyebrow: "Group lessons",
          title: "Publish a group lesson. Riders take their own places.",
          body: "Set the day, the time, the length and how many riders it takes. Riders and families pick a date and join from their phones, and the roster for each date fills as they do.", // Lessons.jsx "Lesson openings"; /my-lessons "Find group lessons"
          points: [
            "Only the riders you choose can join", // the opening's eligible riders
            "A waitlist for each date when the lesson is full", // roster "Waitlist" (#1581, #1582)
            "A day off blocks joining that date", // "A day off blocks joining that date across this trainer's openings."
          ],
          captures: [
            { key: "trainerRoster", frame: "browser", span: 8, caption: "The trainer's group lesson and its roster" },
            { key: "riderJoin", frame: "phone", span: 4, caption: "A rider joins from her phone" },
          ],
        },
        {
          id: "training",
          eyebrow: "Training log",
          title: "Log the ride. Share it with the owner when it is ready.",
          body: "Each session records the exercises, a rating and the homework. Nothing reaches the owner until you share it, and you can take it back.", // /training: owner_visible is internal by default; "Unshare from owner"
          points: [
            "Exercises, a rating and homework for every ride",
            "Shared with the owner one session at a time",
            "A substitute or a cancelled session recorded, never deleted", // "Substitute", "Cancel"; a cancelled session stays, marked cancelled
          ],
          captures: [
            { key: "trainerShare", frame: "browser", span: 8, caption: "In the trainer's training log" },
            { key: "ownerTraining", frame: "phone", span: 4, caption: "Shared notes, on an owner's phone" },
          ],
        },
        {
          id: "practice",
          eyebrow: "Practice lists",
          title: "Homework that does not get lost between lessons.",
          body: "Keep each rider's work-on list. The rider, or their guardian, sees it on their phone and logs their practice.", // /rider-practice; /my-lessons "Practice list", "Log practice"
          points: [
            "Items added, reordered or archived as the rider moves on", // "Move up", "Move down", "Archive"
            "Riders and guardians log their own practice", // "Self-reports come from the rider or their guardian."
            "No scores, just the work", // "There is no score here."
          ],
          captures: [
            { key: "trainerPractice", frame: "browser", span: 8, caption: "The trainer adds to a rider's list" },
            { key: "riderPractice", frame: "phone", span: 4, caption: "Another rider's list, on her phone" },
          ],
        },
      ],
      more: {
        title: "Everything else for trainers",
        groups: [
          {
            title: "Lessons",
            points: [
              "Private lessons, rescheduling and safety stops", // /lessons: "Reschedule", "Safety stops"
              "Lesson requests you approve before they are booked", // "A request isn't booked until you approve it here."
              "Lesson packages: one credit comes off for each lesson you complete", // Lessons.jsx "Lesson packages"
            ],
          },
          {
            title: "Riders",
            points: [
              "Rider assessments signed against the barn's rubric", // /rider-assessments
              "Each rider's level and goals", // Lessons.jsx "Riders"
              "Training events and shows", // /training-events (its kinds include "show")
            ],
          },
          {
            title: "Horses and owners",
            points: [
              "Training notes the owner reads on their phone", // /my-horses/training
              "Owner updates reviewed before they are sent, and each horse's care record", // /review-queue (trainer menu "Pending Owner Updates": owner updates waiting for a reviewer; owner_update:review includes trainer), /horses
              "A trainer plan of your own, with lesson billing", // trainer plans (/billing/subscription; pricing "Lesson billing and revenue reports")
            ],
          },
        ],
      },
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
          body: "What your horse eats, when it goes out, how its training is going and, for owners, when the arena is free. Each comes from what the barn and the trainer recorded, not from a retelling.", // owner care ledger (/owner/horses/:id), /my-horses/training, /arena-schedule
          points: [
            "Current care instructions for each of your horses", // OwnerCareLedger: "Current care instructions"
            "Training sessions your trainer shares with you", // "Shared by your trainer" (POST /training/{id}/share)
            "For owners, the barn's arena schedule without other clients' names", // routes/backlog.py _arena_schedule_payload owner_view; horse_owner only: GUARDIAN_NAVIGATION has no /arena-schedule
          ],
          captures: [
            { key: "ownerCare", frame: "phone", span: 4, caption: "Juniper's care instructions" },
            { key: "ownerTraining", frame: "phone", span: 4, caption: "Atlas's training notes" },
            { key: "ownerSchedule", frame: "phone", span: 4, caption: "The arena schedule, on an owner's phone" },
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
      capture: "riderSchedule",
      captureFrame: "phone",
    },
    page: {
      eyebrow: "For riders over 18",
      title: ["Your lessons and what to practise, ", "in your own account", "."],
      body: "See what is booked, on which horse and with whom, take a place in a group lesson, and keep your trainer's practice list in your pocket.", // /my-lessons
      capture: "riderSchedule",
      captureFrame: "phone",
      captureCaption: "A rider's lesson schedule. Sample barn.",
      othersTitle: ["Your trainer and your barn ", "work from the same schedule", "."],
      rows: [
        {
          id: "join",
          eyebrow: "Group lessons",
          title: "Take a place in a group lesson from your phone.",
          body: "Choose a date, see how many places are left and join. The lesson goes straight into your schedule, and your trainer sees you on the roster.", // /my-lessons "Find group lessons", "Join lesson", "Group lesson booked."; trainer roster
          points: [
            "Places left, shown before you join", // "4 of 4 places available"
            "Your schedule updated at once",
            "A request for a private time goes to your trainer to confirm", // "A request is not a booking. The trainer confirms by booking the lesson."
          ],
          captures: [
            { key: "riderJoin", frame: "phone", span: 4, caption: "On the rider's phone" },
            { key: "trainerRoster", frame: "browser", span: 8, caption: "The trainer's roster for that date" },
          ],
        },
        {
          id: "practice",
          eyebrow: "Practice",
          title: "Your trainer's practice list, between lessons.",
          body: "What to work on until the next lesson, from your trainer, with a place to log what you practised.", // /my-lessons "Practice list", "Log practice"
          points: [
            "Kept up to date by your trainer",
            "Log your practice as you go",
            "No scores, just the work", // "There is no score here."
          ],
          captures: [
            { key: "riderPractice", frame: "phone", span: 4, caption: "On the rider's phone" },
            { key: "trainerPractice", frame: "browser", span: 8, caption: "Where a trainer keeps a rider's list" },
          ],
        },
      ],
      more: {
        title: "Everything else for riders",
        groups: [
          {
            title: "Lessons",
            points: [
              "Each lesson with its time, horse and trainer", // /my-lessons
              "Your recorded lesson allowances", // /my-lessons "Lesson allowances"
              "Group lessons by date, and their waitlists", // /my-lessons group lessons, waitlist
            ],
          },
          {
            title: "Your barn",
            points: [
              "Documents your barn shares with you", // /owner-documents
              "Barn-wide updates", // /broadcasts/received
              "Messages with your barn", // /messaging
            ],
          },
          {
            title: "Your account",
            points: [
              "A membership of your own", // RIDER_NAVIGATION "My Membership", OWN_PLAN_ROLES includes rider
              "One account, even if you also own a horse or teach", // landing FEATURE_GROUPS account
            ],
          },
        ],
      },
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
        "Visit requests from clients, accepted into your visit list on the Provider plan", // /service-provider/visits; accepting needs pv.CAPABILITY (provider_visit_requests.py), declining does not
        "Recommendations that change nothing until the owner accepts them", // /service-provider/recommendations ("Nothing changes until it's accepted")
        "Invoices for your visits, paid through EquineSync", // /service-provider/invoices
      ],
      capture: "providerCenter",
      captureFrame: "browser",
    },
    page: {
      eyebrow: "For vets, farriers and other service providers",
      title: ["See the horses you have been granted, ", "and nothing else", "."],
      body: "Owners, trainers and barns share the horses you look after. You see their care and health records, recommend changes the owner decides on, and bill for your visits.", // dashboard "What you can see"; /service-provider/recommendations; /service-provider/invoices
      capture: "providerCenter",
      captureFrame: "browser",
      captureCaption: "A vet's own center, limited to the horses shared with her. Sample barn.",
      othersTitle: ["The owners and barns you work for ", "see the same record", "."],
      rows: [
        {
          id: "recommend",
          eyebrow: "Recommendations",
          title: "Recommend a change. The owner decides.",
          body: "Choose the horse and what it is about, and say what you recommend. It reaches the owner with your name on it, and nothing changes until they accept it.", // ProviderRecommendations.jsx; owner care ledger "Recommendations from providers"
          points: [
            "Exercise, feed, medication, turnout and more", // "What it's about"
            "Withdraw it while it waits for a decision", // "Withdraw"
            "The barn is brought in where its staff carry it out", // ProviderRecommendations.jsx header: barn management decides too where barn staff carry it out
          ],
          captures: [
            { key: "providerRecommend", frame: "browser", span: 8, caption: "In the vet's account" },
            { key: "ownerRecommendation", frame: "phone", span: 4, caption: "On the owner's phone" },
          ],
        },
        {
          id: "bill",
          eyebrow: "Billing",
          title: "Bill the owner for the visit.",
          body: "Choose the horse, add the lines and a note to the owner, and create the invoice. The owner pays by card through EquineSync.", // ProviderInvoices.jsx "Bill a visit"; "Payment collects through Stripe Checkout"
          points: [
            "Lines, a discount, tax and a due date",
            "A note to the owner on every invoice",
            "Every invoice you have issued, in one list", // "Issued by you"
          ],
          captures: [
            { key: "providerBill", frame: "browser", span: "4c", caption: "A vet bills a visit" },
          ],
        },
      ],
      more: {
        title: "Everything else for providers",
        groups: [
          {
            title: "Your clients' horses",
            points: [
              "Only the horses an owner, a trainer or a barn has shared with you", // dashboard "What you can see"
              "Each shared horse's vet and farrier history", // "their vet and farrier records"
              "Access that ends when the people responsible end it", // "Your access can be ended at any time by the people responsible"
            ],
          },
          {
            title: "Visits",
            points: [
              "Visit requests from clients, accepted on the Provider plan", // provider_visit_requests.py: accept requires pv.CAPABILITY ("client_notes"); decline is open on any plan
              "Visits planned and followed, on the Provider plan", // "Planning visits is part of the Provider plan."
              "Visit notes the horse's owner can read, on the Provider plan", // "Visit notes you save can be read by everyone a horse's records are shared with"
            ],
          },
          {
            title: "Billing",
            points: [
              "Invoices paid by card through EquineSync", // "Payment collects through Stripe Checkout"
              "Recurring invoices and payment reminders, on the Provider plan", // "Recurring invoices" (locked on the free plan)
              "Your business name and logo on every invoice, on the Provider plan", // "Branding" (locked on the free plan)
            ],
          },
        ],
      },
    },
  },
};

// Own keys only, so a path like /for/constructor finds no role.
export const roleById = (id) => (Object.prototype.hasOwnProperty.call(ROLES, id) ? ROLES[id] : null);
