// A colour a look can change (founder, 17 Dec 2026): the value below is the fallback, used wherever no look is set (the
// public site, sign-in, the admin portal); src/index.css gives each look's own. The hex stays written in the palette.
const LOOK_COLOURS = [
  'black', 'soft', 'tertiary', 'hairline', 'lilac', 'lavender', 'lavenderSoft', 'lavenderDeep',
  'icy', 'icyLight', 'steel', 'brass', 'brassLight', 'saddle', 'saddleDeep', 'champagne',
  'ice', 'deepIce', 'action', 'actionHover', 'onAction', 'chosen', 'menu', 'menuEdge',
  'menuPanel', 'menuActive',
  // Night look, step 1 (docs/brand/night-look-plan.md): cards, inks and status colours become look settings. Each
  // look sets them to today's colours, so nothing changes on screen until a Night block sets its own.
  'surface', 'ink', 'inkMuted', 'sage', 'amber', 'clay', 'card', 'graphite', 'navy',
];
const withLooks = (palette) => Object.fromEntries(Object.entries(palette).map(([name, hex]) => {
  if (!LOOK_COLOURS.includes(name)) return [name, hex];
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(' ');
  return [name, `rgb(var(--look-${name}, ${channels}) / <alpha-value>)`];
}));
// The Admin Portal's palette: every name is a look setting under its own variable (--look-adminGraphite for graphite),
// so an admin role never follows the app's setting of the same name, such as action.
const withAdminLooks = (palette) => Object.fromEntries(Object.entries(palette).map(([name, hex]) => {
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(' ');
  return [name, `rgb(var(--look-admin${name[0].toUpperCase()}${name.slice(1)}, ${channels}) / <alpha-value>)`];
}));

/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: ["class"],
  content: ["./src/**/*.{js,jsx,ts,tsx}", "./public/index.html"],
  theme: {
    extend: {
      fontFamily: {
        hero: ['var(--font-hero)'],
        display: ['var(--font-display)'],
        sans: ['var(--font-interface)'],
      },
      colors: {
        equine: withLooks({
          /* ============ SURFACES (light) ============ */
          black:       '#F7F5FA',  // primary BG — soft lavender ivory
          soft:        '#EAE7F2',  // secondary surface — lavender mist
          card:        '#FDFBFF',  // elevated card — pearl white
          elevated:    '#FFFFFF',  // top elevation
          surface:     '#FFFFFF',  // a card or panel: white in every day look; replaces bg-white, area by area
          tertiary:    '#F0EDF5',
          hairline:    '#E0DCEC',
          field:       '#828292',  // form-control border: 3.78:1 on white, 3.10:1 on soft (WCAG 1.4.11)
          graphite:    '#B8BDC9',  // brushed silver (borders, dividers)

          /* ============ TEXT (ink-style) ============ */
          ink:         '#2A2A32',  // primary text
          inkMuted:    '#666674',  // secondary text
          inkSoft:     '#9A98A8',  // muted text

          /* ============ Legacy text aliases ============ */
          ivory:       '#2A2A32',  // legacy: text-equine-ivory now = primary ink
          cream:       '#2E3448',
          silver:      '#666674',
          platinum:    '#9A98A8',

          /* ============ ACCENTS ============ */
          navy:        '#2E3448',  // deep charcoal navy (sidebar, primary brand)
          navyDeep:    '#22262F',
          navyLift:    '#3D445A',
          icy:         '#A7B7E7',  // icy blue (primary accent)
          icyLight:    '#C2CDEC',  // light icy blue
          ice:         '#DCEEFA',  // ice blue (approved accent alias)
          glacier:     '#BCC9D6',  // Glacier Silver Blue (Approved Brand Color System; sidebar options alternative)
          lilac:       '#B8AECF',  // smoky lilac (approved accent alias)
          lavender:    '#D8D2E3',  // frosted lavender gray (approved accent alias)
          lavenderSoft:'#C7B6D9',  // dusty lavender
          lavenderDeep:'#A593C0',
          /* Lilac air (public site, founder 14 Dec 2026: light, lilac-led, no navy blocks) */
          lilacMist:   '#E8E3EF',  // Lilac Atmosphere end; charcoal/ink text only (inkMuted is 4.48:1 here)
          frost:       '#F7F8FA',  // Frost White
          iceMist:     '#EEF4F9',  // Ice Mist
          deepIce:     '#3A6788',  // Deep Ice: labels and links on light grounds, never on lavender (4.1:1)
          charcoal:    '#1E2128',  // Rich Charcoal: text on lilac and lavender
          taupe:       '#B8BDC9',  // brushed silver
          steel:       '#A7B7E7',  // icy blue (alias)

          /* ============ Legacy accent aliases ============ */
          brass:       '#A7B7E7',
          brassLight:  '#C2CDEC',
          saddle:      '#C7B6D9',
          saddleDeep:  '#A593C0',
          champagne:   '#B8AECF',

          /* ============ STATUS (muted, refined) ============ */
          sage:        '#7AA08A',  // soft sage (darker for contrast on light)
          amber:       '#B5894A',  // muted golden sand (darkened)
          clay:        '#8B5E6B',  // muted mauve
          slate:       '#666674',

          /* ============ ROLES A LOOK SETS (fallbacks: today's navy, and a light menu) ============ */
          action:      '#2E3448',  // a button you press
          actionHover: '#3D445A',
          onAction:    '#FFFFFF',  // words on action
          chosen:      '#2E3448',  // switched on or selected, with white words: deep, so on and off differ by 3:1
          menu:        '#F0EDF5',  // the side menu and banners
          menuEdge:    '#E0DCEC',
          menuPanel:   '#FFFFFF',  // an open section's options
          menuActive:  '#E8E3EF',
        }),
        // ------------------------------------------------------------------
        // Equine·Sync Admin Portal palette (Brand Guide 22 — Admin-1).
        // Used EXCLUSIVELY for /admin/* surfaces. Do not bleed into the
        // marketing or product pages — they already have their lavender
        // palette above. These four tokens are an exact, locked match of
        // the master spec for the platform control center.
        // ------------------------------------------------------------------
        // ------------------------------------------------------------------
        // `brand-*` alias (23 Sep 2026). Signup, Enrollment, RoleIntake and
        // AppShell were written against these names, which were never
        // defined: the classes silently produced nothing, so signup inputs
        // kept the browser's white background under white text and the
        // white buttons had no text colour. Same values as the palettes above.
        // ------------------------------------------------------------------
        brand: {
          graphite: '#232734',
          slate:    '#2E3448',
          frost:    '#F7F8FA',
          lilac:    '#B8AECF',
          lavender: '#D8D2E3',
          mist:     '#EAE7F2',
          disabled: '#9A98A8',
        },
        // Each name is a ROLE, not a colour: a Night look will make graphite light and frost dark. Pick a name by the job
        // it does. lib/adminColourRoles.test.js refuses the wrong one.
        equinesync: withAdminLooks({
          graphite: '#232734', // words, borders and faint tints (/5, /10). Never a solid ground
          slate:    '#2E3448', // accent: status pills, chosen tabs, focus lines, accent words and icons
          frost:    '#F7F8FA', // page ground and row hovers. Never words
          lilac:    '#B8AECF', // quiet accent: tints, dots, words on dark and darkLift
          action:   '#232734', // a button you press, or a chosen option
          onAction: '#F7F8FA', // words on action or slate
          dark:     '#232734', // always dark: the menu, sign-in, the no-access page, and the shade behind a drawer
          darkLift: '#2E3448', // always dark: a raised part of dark, or a dark card
          onDark:   '#F7F8FA', // words on dark or darkLift
          onLilac:  '#232734', // words on solid lilac
        }),
        background: 'hsl(var(--background))',
        foreground: 'hsl(var(--foreground))',
        card: { DEFAULT: 'hsl(var(--card))', foreground: 'hsl(var(--card-foreground))' },
        popover: { DEFAULT: 'hsl(var(--popover))', foreground: 'hsl(var(--popover-foreground))' },
        primary: { DEFAULT: 'hsl(var(--primary))', foreground: 'hsl(var(--primary-foreground))' },
        secondary: { DEFAULT: 'hsl(var(--secondary))', foreground: 'hsl(var(--secondary-foreground))' },
        muted: { DEFAULT: 'hsl(var(--muted))', foreground: 'hsl(var(--muted-foreground))' },
        accent: { DEFAULT: 'hsl(var(--accent))', foreground: 'hsl(var(--accent-foreground))' },
        destructive: { DEFAULT: 'hsl(var(--destructive))', foreground: 'hsl(var(--destructive-foreground))' },
        border: 'hsl(var(--border))',
        input: 'hsl(var(--input))',
        ring: 'hsl(var(--ring))',
      },
      borderRadius: {
        lg: 'var(--radius)',
        md: 'calc(var(--radius) - 2px)',
        sm: 'calc(var(--radius) - 4px)',
      },
      keyframes: {
        'accordion-down': { from: { height: '0' }, to: { height: 'var(--radix-accordion-content-height)' } },
        'accordion-up': { from: { height: 'var(--radix-accordion-content-height)' }, to: { height: '0' } },
        'fade-in': { from: { opacity: '0', transform: 'translateY(8px)' }, to: { opacity: '1', transform: 'translateY(0)' } },
      },
      animation: {
        'accordion-down': 'accordion-down 0.2s ease-out',
        'accordion-up': 'accordion-up 0.2s ease-out',
        'fade-in': 'fade-in 0.5s ease-out backwards',   // not 'both': see the fade-in rules in src/index.css
      },
    },
  },
  plugins: [require("tailwindcss-animate")],
};
