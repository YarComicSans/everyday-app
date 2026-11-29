# Sections are excluded at build time through generated routes

Internal-testing Android builds can include any subset of Sections (`npm run build:android -- --sections bus`), and an excluded Section must not ship at all: no JS, no config plugins, no section-only native modules. Expo Router bundles every file under `src/app/` through one hardcoded `require.context`, and its `ignore`/`Stack.Protected` options only hide routes at runtime, so each Section's real routes live in `src/sections/<id>/routes/` and `scripts/sections` generates gitignored re-export stubs into `src/app/(<id>)/` (plus the registry `src/sections/generated/enabled.ts`) for the selected Sections only. The native modules of excluded Sections are left out through `expoAutolinking.exclude` in the generated `android/settings.gradle` (set by `plugins/autolinking-exclude`), because the documented `expo.autolinking.exclude` lives in the tracked package.json.

## Considered Options

- **Runtime flag** (hide the Menu tile, block the routes): rejected. The code still ships.
- **Metro `resolver.blockList`** for excluded Section folders: rejected. It relies on undocumented `blockList`/`require.context` interplay and on Metro's file-map cache, and typed routes would still list excluded routes.

## Consequences

- Dev commands (`start`, `android`, `ios`, `web`) always include every Section. The selection exists only for `build:android`, which restores the all-Sections stubs afterwards. `android/` is re-prebuilt on the next `npm run android` if its native config differs (`android/.sections-native.json`).
- A Section is a deep module. Outside code reaches it only through its manifest, via `@/sections/generated/enabled`, and ESLint forbids importing its internals or its section-only packages (listed in its `section.json`) from anywhere else.
- A running Metro server does not notice stubs being removed. Switching selection needs a fresh Metro process, which every build gets anyway.
- iOS has no section-aware build yet. `ios/` is always prebuilt with every Section.
