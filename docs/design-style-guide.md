# fetchaller.com style guide (v4, December 2026)

A Windows 95 desktop at night, running 2000s keygens. Every section is a
program window on that desktop. `landing/index.html` holds the exact values;
this page holds the rules.

## The look

| Part | What it is |
| --- | --- |
| Background, "Night Drive" | Night sky, neon wireframe mountains, a road grid that rolls towards the visitor. It moves constantly by itself, never with scrolling |
| Nav | Dark metal bar, 50.8 px tall on every width. Setup, Sites, FAQ, KEYGEN TUNES, GitHub, in that order |
| `FETCHALLER.EXE` (hero) | Keygen window: chrome headline, green phosphor globe, command rows, install block, flashy COPY button |
| `FETCHALLER SETUP` | Keygen installer. Moves through its four steps by itself, 8 seconds each |
| `SITES.WAV - Winamp` | The supported sites as a playlist. Cycles by itself, 3 seconds a track |
| `FETCHALLER HELP` | Windows Help: topics on the left, a short answer on the right |
| Footer | Dark metal front panel: links and one line of stats |
| Taskbar | Grey Windows 95 bar with the Start menu, the one part left in the original colours |

The drive window opened from Start is the hidden treat. Clicking the hero's
close button still says "Ah ah ah".

## Colours

| Use | Value |
| --- | --- |
| Page and theme colour | `#060722` |
| Sky, top to horizon | `#060722`, `#25207c`, `#7334a6` |
| Mint, cyan and pink accents | `#7fffea`, `#95fcff`, `#ff9bf3` |
| Phosphor green, for the globe and terminal | `#33ff33` |
| Taskbar grey and its bevels | `#c0c0c0` with `#ffffff`, `#dfdfdf`, `#808080`, `#0a0a0a` |

Text contrast is at least 4.5:1. The logo (`icon.svg`) is never redrawn,
recoloured or stretched.

## Type

- IBM Plex Mono for everything people read, VT323 for the chrome headline, Doto
  for the track counter.
- Fonts are self-hosted WOFF2 subsets. A new character outside the subset needs
  a new subset, saved under a new file name.
- Code blocks share one font and size.

## Motion

- Automatic motion pauses offscreen and in a hidden tab. Reduced motion shows a
  finished still.
- Nothing blinks more than three times a second.
- Setup's art never freezes on screen, and hovering changes nothing. Its step
  waits only while someone selects text, chooses a file, scrolls, copies or
  uses the keyboard in it. Winamp keeps cycling after a site is picked; only
  Pause and Stop stop it.
- Sound is off on every visit until KEYGEN TUNES is pressed. The tune is
  generated in code.

## Rules learned from review

- No random objects added to the desktop, and no spectrum graph in the nav.
- Shorter text makes a section shorter. Never fill the space with padding.
- Copy is short and useful to someone who uses Claude Code. No internals.
- Every number is measured. Recorded results never pose as live ones.
- No underline swooshes, no emoji, no exclamation marks, no bullet character
  (U+2022).
- `llms.txt` and the site list grocery as one category, never each shop.

## Performance

The bar is Lighthouse 95 or more on phone, 99 or more on desktop, and 100 for
SEO and accessibility, with no layout shift.

- Every canvas has its size in the CSS from the first paint.
- The globe and the ribbons around it draw in workers. Sections below the hero
  start when they come near.
- One globe still per screen density. No image far larger than it is shown.
- `vercel.json` caches fonts for a year and images for a week, so a changed font
  or image needs a new file name. Pages and scripts are checked on every visit.
- There is no build step: Vercel serves `landing/` as it is.

## Share image

`og.png`, 1200 x 630: the globe over the mountains with "Unlock Claude's web
fetching". Only the title goes on it.
