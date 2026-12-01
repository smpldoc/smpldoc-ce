# Design

How the portal looks, once it exists (`FEATURES.md`: `portal`, planned). Until then this page is the
agreement, so the first page built starts from it instead of from scratch.

**Calm, stable, friendly.** Neutral surfaces, one green accent, plain words, data in tables.

## Rules

- Plain server-rendered HTML and one stylesheet. No JavaScript needed to read or act.
- No web fonts, no CDNs, no images from anywhere else. The reader's system font (`system-ui`) and
  `ui-monospace` for ids and raw values. This keeps the no-outbound-call promise and a strict CSP.
- Light and dark themes, chosen with `data-theme` on `<html>`. Every text pair is 4.5:1 or more in
  both; control borders and the focus ring are 3:1 or more.
- Every job state is shown as a word in a badge, never as colour alone.
- Sentence case, "you", no emoji, no exclamation marks. Errors say what happened, then what to do.

## Tokens

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| `surface` | `#f7f7f4` | `#151715` | Page background |
| `surface-raised` | `#ffffff` | `#1d201d` | Panels, tables, inputs |
| `surface-sunken` | `#efeee9` | `#111311` | Table headers, side navigation |
| `line` | `#e3e2dc` | `#2d312d` | Hairlines |
| `line-control` | `#8b8a82` | `#7b8079` | Input and secondary button borders |
| `ink` | `#1c1d1a` | `#ecede7` | Text |
| `ink-muted` | `#5b5d56` | `#a5a89f` | Labels, help, timestamps |
| `accent` | `#1d6b58` | `#72c7ab` | Primary buttons, links, current nav item |
| `on-accent` | `#ffffff` | `#0c2620` | Text on `accent` |
| `focus` | `#2c62b8` | `#8ab4f8` | 2px focus ring |

Status pairs (soft fill / ink): neutral `#ecebe6`/`#4c4e48`, info `#e5edf7`/`#1f4f86`, accent
`#e2efe9`/`#165244`, warn `#f8eedb`/`#7a4b0c`, danger `#f9e7e3`/`#9e2f1f` (light theme; dark values in
the design system).

| Job state | Badge |
| --- | --- |
| `received`, `closed` | neutral |
| `extracting` | info |
| `ready`, `done` | accent |
| `held` | warn |
| `failed` | danger |

Spacing is a 4px base (4, 8, 12, 16, 24, 32, 48). Radii: 6px controls, 10px panels, full for dots.
Controls are 36px tall. Text: 28/36 page title, 20/28 panel title, 15/24 body, 13/20 small,
12/16 label.

## Brand assets

In `docs/assets/`, all drawn from the tokens above with text turned into outlines, so nothing loads a
font or calls out.

| File | Use |
| --- | --- |
| `icon.svg`, `icon-512.png` | The mark: a page whose lines end in an arrow (read the values, route the job). Organisation avatar, favicon, portal header |
| `logo-light.svg`, `logo-dark.svg` | Mark and wordmark, for light and dark backgrounds (the README picks one) |
| `social-preview.svg`, `social-preview.png` | 1280 by 640 card for the repository's social preview |

The mark stays `accent` light (`#1d6b58`) on every background; only the wordmark's ink changes.

## Components

Page shell, button, status badge, field, table, value list, document card, timeline, notice and empty
state. All are CSS classes with an `sd-` prefix. The stylesheet arrives with the portal pull request,
with tests that each page renders under the CSP.
