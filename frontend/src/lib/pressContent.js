// The Press page's words. Every sentence below is the press and partner sheet's
// own, approved by the founder on 20 Dec 2026 (section 3 of
// docs/brand/marketing/copy/launch-materials.md). The sheet's placeholders
// (store links, press kit address) are left off this page
// until they are known, so no bracketed text reaches the public site.
export const PRESS = {
  eyebrow: "Press",
  headline: "EquineSync. Every Horse. Every Task. In Sync.",
  oneLine:
    "EquineSync is the operating system for the life of a horse, shared by everyone who cares for it: owners, riders, barns, trainers, vets and farriers.",
  whatItIs: {
    title: "What It Is",
    text:
      "EquineSync is the operating system for the life of a horse. It brings the horse's care, training, health records, barn operations, billing and history into one place, shared by everyone in the horse's circle: owners, riders, barns, trainers, vets and farriers. Each person sees what they need, the barn's work is recorded once, and the horse's story follows it from barn to barn and owner to owner. It runs on iPhone, iPad, Android and the web, and it works in the barn with no signal.",
  },
  apart: {
    title: "What Sets It Apart",
    points: [
      ["The horse comes first.", "A vet's or farrier's order stays theirs, and wellness notes are observations, never a score or a diagnosis."],
      ["Owners and barns read the same record.", "One entry, two views."],
      ["The horse's story stays whole.", "The care history goes with the horse when it moves barns or changes hands."],
      ["Built for real barn life.", "It works with no signal, and work is never recorded twice."],
      ["AI proposes. A person decides.", "Drafts show their evidence, and nothing is saved until someone reviews it."],
    ],
  },
  whoItIsFor: {
    title: "Who It Is For",
    text: "barn owners and managers · barn staff · horse owners · riders and their families · trainers and instructors · vets, farriers and other service providers",
  },
  about: {
    title: "About EquineSync",
    text:
      "EquineSync is the operating system for the life of a horse. Barns, owners, riders, trainers, vets and farriers run the horse's care, training, barn and business in one place, on iPhone, iPad, Android and the web, even where the barn has no signal. Built by horse owners for the people who care for horses. www.equine-sync.com",
  },
  // Founding year and city: the founder, 20 Dec 2026.
  facts: { title: "Fast Facts", text: "Website www.equine-sync.com · Founded 2026 · Based in Kansas City, MO" },
  contact: { title: "Press Contact", email: "press@equine-sync.com" },
  logos: {
    title: "Logos", // "and Screenshots" once the store pictures exist
    // Served from frontend/public/brand/ (built by scripts/build_brand_logo_set.py).
    files: [
      { name: "Horizontal Logo", ground: "light", svg: "/brand/lockup-horizontal-on-light.svg", png: "/brand/png/lockup-horizontal-on-light-1200w.png" },
      { name: "Stacked Logo", ground: "light", svg: "/brand/lockup-stacked-on-light.svg", png: "/brand/png/lockup-stacked-on-light-1200w.png" },
      { name: "Horizontal Logo, One Color", ground: "light", svg: "/brand/lockup-horizontal-mono-dark.svg", png: "/brand/png/lockup-horizontal-mono-dark-1200w.png" },
      { name: "Horizontal Logo, White", ground: "dark", svg: "/brand/lockup-horizontal-mono-white.svg", png: "/brand/png/lockup-horizontal-mono-white-1200w.png" },
      { name: "Horse Mark", ground: "light", svg: "/brand/mark-on-light.svg", png: "/brand/png/mark-on-light-512.png" },
    ],
  },
};
