# Shared theme

The tokens, self-hosted type and shared components for the Pinax field apps.
`theme.css` holds the palette, type, base resets and common controls
(`.eyebrow`, `.badge`, `.btn`); `fonts.css` holds the `@font-face` rules for
the files in `fonts/`. Pinax serves this folder at `/theme/`, and AUGURY and
Phyllomancy each carry an identical copy at `web/theme/`, so every app works
standalone and the three share one visual system. Keep the copies in sync.

These are self-hosted subsets. No external font service is contacted at
runtime. All four are licensed under the SIL Open Font License, Version 1.1;
the full licence text for each is beside its files.

| Family | Role | Source | Licence |
|---|---|---|---|
| **Fraunces** | display serif, headings | https://fonts.google.com/specimen/Fraunces | `fraunces-OFL.txt` |
| **Instrument Sans** | interface text | https://fonts.google.com/specimen/Instrument+Sans | `instrument-sans-OFL.txt` |
| **IBM Plex Mono** | hashes, sizes, codes | https://fonts.google.com/specimen/IBM+Plex+Mono | `ibm-plex-mono-OFL.txt` |
| **GFS Didot** | the Greek wordmark Πίναξ | https://fonts.google.com/specimen/GFS+Didot | `gfs-didot-OFL.txt` |

The `.woff2` files are Latin (and Greek for GFS Didot) subsets downloaded from
Google Fonts. `fonts.css` contains the matching `@font-face` rules and
unicode ranges. To change a family, update both, then copy the theme folder
into AUGURY and Phyllomancy.
