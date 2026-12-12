# Design

How the portal looks. The stylesheet is `smpldoc/portal/portal.css`; this page is the agreement it
follows. Checked in a browser in light, dark and at 390px wide; every text pair below is 6:1 or more.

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

## Components

Page shell, button, status badge, field, table, value list, timeline, notice, tabs and empty state.
All are CSS classes with an `sd-` prefix. Tests check that every page carries the CSP and loads
nothing from anywhere else.

- **Tables on phones:** below 720px a `sd-stack` table turns each row into a card, labelled from
  each cell's `data-label`.
- **One-time codes** are shown once, large, in `sd-code`, with who they are for and how long they last.
- **Dark theme** follows the reader's system setting (`prefers-color-scheme`); there is no switch yet.
  Dark status pairs (soft fill / ink): neutral `#2a2d2a`/`#c9ccc4`, info `#1c2a3d`/`#a9c7ee`, accent
  `#18302a`/`#9fdcc6`, warn `#3a2c14`/`#f0c987`, danger `#3d1f1a`/`#f3ab9d`.
