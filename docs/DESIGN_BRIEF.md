# Design brief: Playlist Migrator UI

Paste everything below the line into the design tool (Figma AI / Figma Make, or
Claude Design). Attach `docs/UX_FLOW.md` and the "current UI" screenshots listed
in §3. The integration session builds from what comes back, so the deliverables
in §7 are not optional.

---

## 0. Before you design: research first

Do this before drawing a single screen, using whatever your tool can do: web
research, built-in inspiration and community libraries, its own design-system
features.

1. Study best-in-class current desktop utilities and onboarding flows. Good
   references include Linear, Raycast, Arc, Things 3, CleanShot X, 1Password's
   setup, Apple's Migration Assistant, and the Material 3 Expressive guidance
   (2025). Look specifically at:
   - multi-step account connection
   - long-running background tasks with a calm progress screen
   - empty, loading and error states
   - settings screens for non-technical users
2. Read the current guidance you will be held to:
   - Material 3 (color roles, type scale, components)
   - WCAG 2.2 contrast (4.5:1 body text, 3:1 large text and UI components)
   - Apple HIG on onboarding and progress
3. Put a one-page **Design rationale** frame first: what you learned, the 3–5
   principles you are applying, and 2–3 references per principle. Don't copy any
   product's look; take the reasoning, not the pixels.

Use your tool's strongest features rather than fighting them:
- **Figma:** Variables with Light/Dark modes for every token, Auto Layout
  everywhere, Components with variants for every state, prototype links for the
  main flow.
- **Claude Design:** one artboard per screen/state, a dedicated tokens artboard,
  and consistent reusable components.

## 1. The product

A desktop app (Windows, macOS, Linux) that moves someone's entire Spotify
library — every playlist, including private ones, plus Liked Songs — to YouTube
Music. Libraries can be huge: up to ~50,000 songs, which takes hours to days.
The app runs patiently in the background and resumes after interruptions.
Everything happens on the user's own computer.

**The user is not technical.** They will never open a terminal, edit a file, or
read a log. The target feeling is: *Connect Spotify → Connect YouTube Music →
choose what to move → Start → walk away.* The UI should feel calm, trustworthy,
quietly confident, never alarming, and say clearly what is happening and what
(if anything) the user needs to do.

## 2. Identity

- Give the app its **own** identity. The working name is "Playlist Migrator";
  design a simple wordmark and app icon around it.
- Do **not** use Spotify green or YouTube red as the app's palette. Show each
  service only through a small, faithful logo mark next to its name, used per
  that service's brand guidelines.
- Design **both a light and a dark theme**. Both are first-class, and the user
  can pick Light / Dark / Match system.

## 3. What is wrong today (attached screenshots: do not repeat these)

Attach from `.temp/cowork-audit/`: `01`, `04`, `12`, `24`, `32`, `38`.

- Near-black text on near-black backgrounds. Colours were hard-coded instead of
  coming from a theme, so dark mode broke them.
- The playlist list shows only about two rows.
- Buttons are clipped at the default window size.
- The layout breaks at small widths, and nothing scrolls.
- Primary buttons are enabled when they should be disabled ("Continue" with
  nothing connected, "Start" with nothing selected).
- A loading overlay covers other content.
- There is a "Step 1 of 5" counter that means nothing.
- There is no visible Settings entry.
- There is no way to see which songs failed.
- Secondary buttons look disabled when they aren't.

## 4. Hard technical constraints (the app is built with Flet 0.28 = Flutter, Material 3)

Design only with things these building blocks can render. Anything else will be
dropped at build time.

**Layout:**
- Row, Column, Stack, ResponsiveRow, ListView, GridView
- Container (padding, margin, border radius, border, gradient, shadow, blur,
  background image)
- Divider

**Controls:**
- Buttons: FilledButton, FilledTonalButton, OutlinedButton, TextButton,
  IconButton
- Inputs: Checkbox, Switch, Radio, Slider, SegmentedButton, TextField,
  SearchBar, Dropdown
- Display: Chip, Badge, Card, ListTile, ExpansionTile, Tabs, NavigationRail,
  CircleAvatar, Tooltip, ProgressBar, ProgressRing, Text, Icon, Image (SVG or
  PNG), Markdown
- Overlays: SnackBar (toasts), AlertDialog, BottomSheet, Banner

**Motion:**
- Implicit animations on opacity, scale, size, position and colour
- AnimatedSwitcher for state changes
- Lottie or Rive files for richer motion (optional)
- Name curves using Flutter's Curves, e.g. `easeOutCubic`, `easeInOut`

**Not available:**
- Shimmer (do skeletons as softly pulsing blocks instead)
- CSS-only effects
- Custom shaders or complex SVG filters
- Video backgrounds
- Text baked into images
- Hover-only affordances: every action must also be visible without hover

**Fonts and icons:**
- Fonts must be open-licence (SIL OFL) TTF/OTF that can be bundled with the app.
  Google Fonts is fine. Maximum two families.
- Icons: Material Symbols. Supply any custom icon or illustration as SVG.

**Window:**
- Resizable; default **1100 × 760**, minimum **860 × 600**.
- Every screen must work at both sizes: content reflows, long content scrolls
  inside the screen, and nothing is clipped.

**Theme:**
- **Every colour comes from tokens (§7a); zero one-off hex values in any frame.**
- Every interactive element has default, hover, pressed, focused (visible focus
  ring) and disabled states, plus loading where relevant.

## 5. Screen and state inventory (design all of it)

Use the exact wording from the attached `UX_FLOW.md` (section numbers below).
Don't rewrite the copy; if a string truly doesn't work, keep it and flag it in a
note.

**Global**
- Header with the app wordmark, a three-dot stepper "Connect · Choose · Move"
  (S1–S3 only; *no* "Step n of 5"), and a Settings gear (S1, S2, S4; shown
  disabled on S3).
- Toasts (success / info / error).
- Confirmation dialogs.
- App icon: Windows .ico sizes 16–256, macOS 1024, Linux 512.
- System-tray icon at 16 / 24 / 32 / 48 px, in variants for light and dark
  taskbars, plus the tray menu (Show · Quit).

**S1 Connect** (§2)
- Title, subtitle and two service cards. Each card has four states:
  `not_connected`, `connecting` (with a **Cancel** button), `connected` ("✓
  Connected as {name}", a Premium pill for Spotify, Disconnect), and `error`
  (one-sentence problem + remedy button).
- Primary button "Choose what to move →", disabled until both cards are
  connected.
- Spotify setup wizard as an in-app modal: steps A0 (why), A1 (create the app,
  with a copy-button checklist and "Copied ✓" feedback), A2 (paste Client ID,
  with valid, invalid and empty states — Connect disabled unless valid), A3
  (waiting in the browser, with Cancel and a timeout message).
- Error variants from §2.2: Premium required, wrong redirect address, unknown
  Client ID, not allowed, cancelled, network, and port busy.
- Skip "Option B" (§2.3). Instead design the state: "Spotify Premium required
  right now — Free support is coming in a future update."
- YouTube Music card first-run mini-wizard (§2.4): extension not detected,
  install buttons per browser, "waiting for the extension", and a 2-minute
  timeout with "Check again". Plus the "not signed in to YouTube Music" error.

**S2 Select** (§3)
- Loading skeleton.
- The "Everything" switch, ON and OFF (cards dimmed when ON).
- Search and Select all / none.
- Playlist card variants: normal, selected, Liked Songs (pinned, heart), Private,
  Collaborative, "Will be split into K playlists" (amber, with an info tooltip),
  Empty (disabled), Already moved.
- Footer summary "{P} playlists · {T} songs · about {estimate}"; Start disabled
  with helper text, enabled, and "Start moving everything".
- Large-run confirmation sheet.
- Empty-library state.
- **The list must show at least 6–8 playlists at the default window size.**

**S3 Progress** (§4)
- Normal and resumed ("Welcome back").
- Overall bar with numbers, "Right now" line, Matched / Couldn't-find counters,
  ETA (including the "working it out", overnight and multi-day variants), and a
  per-playlist list (collapsed and expanded) with status chips (Waiting, Moving,
  Needs reconnect, Done, Stopped).
- Every banner in the §4.1 table: reconnect needed, reconnected automatically,
  rate break until HH:MM, daily limit, paused.
- Background note, Pause / Resume / Stop, the Stop dialog (§4.2), and the
  first-close "still running in the background" toast.
- Calm, not alarming: "Couldn't find" is muted, not red.

**S4 Results** (§5)
- Three title variants: Done / Done with gaps / Stopped early.
- Summary card, per-playlist list (including split playlists' "(1) (2) (3)"
  links), and the actions: Open YouTube Music, Save a report, Retry the ones
  that stopped early, Migrate more.
- **NEW, not yet in UX_FLOW:** a "Songs we couldn't find" view — a searchable
  list (song · artist · playlist · reason) reachable from the summary, with its
  empty state.

**Settings** (§6)
- Sections: Accounts, Matching (slider with Looser ⟷ Stricter), Notifications,
  Appearance (Light / Dark / Match system), Storage (Clear cache; "Delete
  everything and start over" with a double confirmation), About.

**Error and empty states** (§7): design the visual pattern once, then apply it to
every entry in that catalogue.

## 6. Quality bar (self-check every frame before handing over)

- Contrast passes WCAG AA in **both** themes, including secondary text, disabled
  text (it can be quieter but still readable) and text on coloured surfaces.
- Exactly one primary action per view, and it is obvious.
- Nothing is clipped or overlapping at 860 × 600, and lists scroll.
- No text smaller than 12 px; body text 14–16 px.
- Every state in §5 has a frame; no "imagine the rest".
- The wording is the UX_FLOW wording.

## 7. Deliverables (needed to integrate the design without guesswork)

**a. Design tokens**, as a table *and* as JSON, in one Light and one Dark set:

- **Color:** map every colour to a Material 3 `ColorScheme` role, so it can be
  set directly in the app's theme:
  - `primary`, `onPrimary`, `primaryContainer`, `onPrimaryContainer`
  - `secondary`, `onSecondary`, `secondaryContainer`, `onSecondaryContainer`
  - `tertiary`, `onTertiary`, `tertiaryContainer`, `onTertiaryContainer`
  - `error`, `onError`, `errorContainer`, `onErrorContainer`
  - `surface`, `onSurface`, `onSurfaceVariant`
  - `surfaceContainerLowest` through `surfaceContainerHighest`
  - `outline`, `outlineVariant`, `inverseSurface`, `onInverseSurface`,
    `inversePrimary`, `shadow`, `scrim`

  Plus semantic extras: `success`, `onSuccess`, `successContainer`, `warning`,
  `onWarning`, `warningContainer`, `info`, `infoContainer`.
- **Typography:** map to Material 3 text styles (`displaySmall`,
  `headlineMedium`, `headlineSmall`, `titleLarge`, `titleMedium`, `titleSmall`,
  `bodyLarge`, `bodyMedium`, `bodySmall`, `labelLarge`, `labelMedium`,
  `labelSmall`). Give family, size, weight, line height and letter spacing for
  each, plus a monospace style for the Client ID.
- **Spacing:** a 4-pt scale, e.g. 4, 8, 12, 16, 24, 32, 48.
- **Radii.**
- **Elevation:** each shadow as x, y, blur, spread and colour/opacity.
- **Motion:** durations in ms, each paired with a Flutter curve name.

**b. Component sheet:** every component with all its variants and states. Label
each one with the Flet control it maps to from §4, e.g. "Service card =
Container + Row + FilledButton".

**c. Screens:** every frame in §5, in both Light and Dark, at the default size,
plus the main screens at 860 × 600. Build them with Auto Layout (or equivalent),
with padding and gaps taken from the spacing scale. No absolute positioning
except dialogs, sheets and toasts.

**d. Naming:** name frames `<screen>/<element>/<state>/<theme>`, e.g.
`S1-connect/spotify-card/connecting/dark` or `S3-progress/banner/throttle-rate/light`.
This lets each frame map one-to-one to code and to `UX_FLOW.md`.

**e. Assets:**
- SVG: wordmark, app icon master, any illustrations, custom icons.
- PNG at 1x and 2x for any raster images.
- ICO / PNG sets for the app and tray icons.
- Lottie JSON for any motion beyond simple transitions (optional).

**f. Rationale page** (§0) and a short **"Open questions"** note listing any
place where you deviated from or questioned `UX_FLOW.md`.
