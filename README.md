# TOXI Finanzas — Showcase Website

A professional showcase page for TOXI Finanzas, a finance management tool built for freelance teams. This repo includes the full source code under `source/` with its own install guide.

## Live Site

👉 **[View the live site](https://mneuronico.github.io/toxi-finanzas-showcase/)**

*(Update the URL above with your actual GitHub Pages URL after deploying.)*

## Source Code & Install

- Full source: `source/`
- Install guide: `source/README.md`

## Adding Screenshots

Drop your screenshots into `assets/screenshots/` with these exact filenames:

| Filename | What to capture |
|---|---|
| `dashboard.png` | The main homepage with project list and participant rankings |
| `project-detail.png` | A project's detail view showing participants, expenses, and payments |
| `debt-netting.png` | The debt equivalence/cycle netting page with detected cycles |
| `participant-profile.png` | A participant's personal profile page with financial summary |

Screenshots will automatically replace the placeholder cards on the site.

## Adding a Logo / Favicon

Place these files in `assets/icons/`:

| Filename | Purpose |
|---|---|
| `icon.png` | Browser tab icon (32×32 or 64×64 px) |

Optionally add `assets/og-image.png` (1200×630 px) for social media link previews.

## Deployment

This site is ready for GitHub Pages:

1. Push this repo to GitHub
2. Go to **Settings → Pages**
3. Set source to **Deploy from a branch → main → / (root)**
4. Your site will be live at `https://<username>.github.io/toxi-finanzas-showcase/`

## Customization

- **Colors**: Edit CSS custom properties in `style.css` under `:root`
- **Content**: All text is in `index.html` — edit directly

## Tech Stack

Pure HTML + CSS + vanilla JS. No build step, no frameworks, no dependencies.
