# Founder decisions — 19 October 2026

## FD-2026-10-19-01 — Lora and Source Sans 3 platform typography

**Decision owner:** Founder  
**Decision status:** Font selection confirmed; implementation directed.  
**Implementation status:** G3-WP2 foundation plus specifically released sign-in typography/layout work in progress under P-03 / V-02 / V-03. Full component migration, verification, merge, deployment and Founder visual acceptance remain separate, open statuses.  
**Source:** The Founder typography-selection conversation, the 19 October request for a Founder decision and implementation directive, and the subsequent “Send handoff and begin assigned work” authorization conveyed in the G3 implementation handoff.  
**Implementation owner:** “Find complementary platform fonts” chat.  
**Integration owner:** “Update G3 UX/UI plan” chat.

The approved platform pairing is **Lora + Source Sans 3**. Use Lora 600 upright for the **EquineSync** wordmark and selected prominent headings; Lora 500 for major page/section titles; Lora 400 only for spacious display text, normally at least 32px. Use Source Sans 3 500 upright for **Every Horse. Every Task. In Sync.**, navigation, labels, buttons and functional headings; Source Sans 3 400 for body and operational content, with 600 for meaningful emphasis. These are treatments within two families. The comparison fonts are not alternative production selections.

Preserve exact brand spelling, sentence-case tagline punctuation, approved horse mark, palettes, functional behavior and semantic heading order. Replace conflicting typography treatments in EquineSync-controlled web, Capacitor and supported output renderers. OS-owned and third-party controls may retain their documented native typography. The full scope, defaults and acceptance requirements are in the [accessioned directive](founder_directives/FD-2026-10-19-01_TYPOGRAPHY.md); the active implementation contract is [TYPOGRAPHY.md](TYPOGRAPHY.md).

### Record identity and source preservation

This ID was allocated after checking the current repository at `65b550e8affae2f99d3e55cdf04797b611efa783` and verifying remote `main` matched it on 19 October 2026. No `FD-2026-10-19-*` record existed. The date-scoped numbering follows the latest dated Founder record, `FD-2026-10-14-01`; the older September/2 October cross-date counter is not silently continued. This is repository intake verification, not a claim that an external decisions workbook was reconciled. `G3-FD-01` remains an intake working reference, not the filed decision ID.

The directive is copied without edits, including its original “assign the next available” intake instruction. This wrapper records the assigned ID and subsequent implementation authorization while preserving source identity:

- Original filename: `EquineSync_Founder_Typography_Decision_and_Implementation_Directive_2026-10-19.md`.
- Filed path: `docs/founder_directives/FD-2026-10-19-01_TYPOGRAPHY.md`.
- Bytes: `15920`.
- SHA-256: `4389eaa063a58278020c97a907f35304ad1c63040a882f58bae137b526888d1a`.

### Supersession

For active, controlled typography within this directive's scope, this decision supersedes:

- Cormorant Garamond/Benjamin display and Inter/Manrope interface choices in the former active brand guide.
- `NAV-FD-001`: Bright Demo display, Bodoni Moda for “In Sync.”, and Lora for routine body/editorial text.
- `NAV-FD-005`: Inter as preferred web utility face and the platform-native utility assignment where it would govern text rendered by EquineSync's shared Capacitor frontend. OS-owned native controls retain their documented system-font boundary.
- Conflicting uppercase, widely tracked section headings and tagline treatments.

The accessioned V0.3.1 navigation/visual-system PIA (`EquineSync_Core_Navigation_Visual_System_PIA_Section_V0_3_1_Founder_Approved.md`) and its predecessors remain unchanged. Its artifact location and manifest identity are recorded in the [V0.3.1 accession record](STEAD_DECISION_NOTE.md#4-accession-record). Its historical font-specific requirements and acceptance examples are interpreted through this supersession for current implementation. Other identity, accessibility, privacy, product and release controls remain applicable. This update does not approve a new palette, horse mark, dark-mode feature, provider, product behavior or launch.

### Delivery sequencing and evidence

The initial isolated branch is `codex/g3-typography-lora-source-sans-20261019`, based on the verified commit above. Its independent scope is bundled font assets, loading, shared typography styles/tokens, `Logo.jsx`, and active typography documentation. G3 subsequently released `frontend/src/pages/Login.jsx` for typography and necessary responsive layout only. The current scope is the foundation plus that released sign-in layout; platform-wide completion remains open.

G3's `File_Handover_01_Login_Layout.json` dated 19 October 2026 records Login source SHA-256 `3b86b38e0704dc49bf284a8d0f3b11cfe595db6b543f0f9f5a87371d025e92b9`, unchanged from this branch's base to functional head `d4373b717d6e3dbdb37b22524637e89cced10d4a`. It transfers the needed narrow-screen/text-reflow layout while preserving exact copy, routes, submit/login/MFA handling, validation, return/context and permissions. The handover does not prove the fix or its acceptance; relevant existing checks and before/after evidence are in progress.

G3 retains the functional component/page baseline and must hand over exact files before further migration. `ResetPassword.jsx`, `AuthContext.jsx`, `lib/api.js`, backend auth/session/MFA/token helpers and routes, and all other unhanded-over authentication/recovery work remain reserved. Protected drafts, Inbox/Messaging, owner/care flows, shared navigation and independent backend email/report/export/print renderers remain outside this edit set. Subsequent migration must reconcile with reviewed G3 functional changes instead of overwriting them.

The [directive queue](FOUNDER_DIRECTIVE_QUEUE.md) keeps the work open. G3 owns its central progress/decision/exit overlays. Required evidence includes real font loading and fallback behavior, representative responsive screens, accessibility checks, actual Capacitor iOS/Android renders, supported output-renderer samples, existing checks, exact integrated commit/build identity, and separately recorded Founder visual acceptance and release evidence. Font selection, document intake and a foundation patch close none of those acceptance items by themselves.
