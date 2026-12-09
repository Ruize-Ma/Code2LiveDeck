# Third-party notices

This project includes the following third-party software and fonts. Their respective licenses apply to those components. This notice does not assign a license to the project’s original code, manuscript, showcase outputs, or generated imagery.

## Three.js — project homepage

- Version: **0.187.0**, installed through the `three` npm package.
- Use: the homepage’s interactive 3D scene and Three.js post-processing modules.
- License: **MIT**.
- Copyright: © 2010–2026 three.js authors.
- Full license text shipped with this site: `public/licenses/three.txt`.

The build bundles the imported Three.js modules. The full license text is also copied into the deployed site at `licenses/three.txt`.

## Three.js — imported showcases

- Version: **r128**, vendored as `public/vendor/three-r128.min.js`.
- Use: existing showcase decks that reference this older Three.js runtime.
- License: **MIT**.
- Copyright: © 2010–2021 three.js authors.
- Full license text shipped with this site: `public/vendor/THREE-r128-LICENSE.txt`.

The homepage and showcase runtimes are intentionally separate. Keep the r128 license alongside its vendored runtime when exporting or redistributing the showcases.

## DM Sans

- Package: `@fontsource-variable/dm-sans`, version **5.3.1**.
- Use: locally hosted variable font for homepage typography.
- License: **SIL Open Font License 1.1**.
- Full copyright, reserved-name, and license information: `public/licenses/dm-sans.txt`.

## IBM Plex Mono

- Package: `@fontsource/ibm-plex-mono`, version **5.3.2**.
- Use: locally hosted monospace font for code details and labels.
- License: **SIL Open Font License 1.1**.
- Full copyright, reserved-name, and license information: `public/licenses/ibm-plex-mono.txt`.

## README resource badges

The arXiv, GitHub, and Hugging Face glyphs in `docs/badges/` are from Simple Icons under CC0 1.0. The full license and source references are retained in that directory. Brand names and logos remain their owners’ trademarks. These badges are used by the repository README.

## Maintaining these notices

Retain the complete license files when distributing source or built assets. `public/` is copied into `dist/` during the Vite build, so the referenced license files accompany the deployed site. When upgrading a bundled dependency or replacing a font, update its version here and check the corresponding license file against the installed package.
