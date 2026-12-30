# Newport History Stroll

A lightweight, offline-first reference site for the Newport History Stroll (part of Newport Cornucopia), built from Markdown files and hosted on GitHub Pages at <https://stroll.newportcornucopia.co.uk>.

## Structure

- `areas/` — numbered area folders, e.g. `01-st-woolos`, `02-stow-hill`. Folder names have their numeric prefix removed and are converted to Title Case (`St Woolos`, `Stow Hill`).
- `areas/<area>/<NN>-<stop>.md` — numbered Markdown files for each stop, e.g. `01-81-stow-hill.md`, `02-108-stow-hill.md`.
- Each Markdown file uses its `# Heading` as the stop title. An optional `## Quick Facts` (or `### Quick Facts`) section is styled as a highlight box at the top, followed by the full text.

## Updating the site

1. Add, edit, or reorder area folders and `.md` files inside `areas/`.
2. Commit and push to `main`.
3. GitHub Actions automatically runs `python3 build.py` and deploys to GitHub Pages.
4. On your iPhone, open the site once with a connection so the Service Worker updates the offline cache.

## Local preview

```bash
python3 build.py
python3 -m http.server -d dist 8000
```
