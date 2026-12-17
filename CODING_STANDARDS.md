# Coding standards

Conventions the code already follows. `AGENTS.md` covers Expo and tooling, `GLOSSARY.md` the domain vocabulary, `docs/adr/` the architecture. Enforced by `npm run lint` (eslint-config-expo plus Section import rules in `eslint.config.js`), `npx tsc --noEmit` (strict) and `npm test` (Jest, `jest-expo`).

## Layout

- Routes live in `src/sections/<id>/routes/` and are re-exported into `src/app/` by `scripts/sections` (ADR 0001). A route file only re-exports a screen.
- A screen is a folder: `index.tsx` (the default-exported component), `styles.ts`, optional `helpers.ts` (pure logic), hooks (`use-*.ts`), `components/<name>/` and `__tests__/`. See `src/sections/video/screens/watch/`.
- A component is a folder of `index.tsx` (named export), `styles.ts` (`StyleSheet.create`) and `types.ts` (`<Name>Props`). Shared components are in `src/components/`, primitives in `src/base/`, shared hooks in `src/hooks/`.
- A Section is internal to itself. Code outside it uses only `@/sections/generated/enabled`, and only the youtube service imports `youtubei.js`. ESLint enforces both.
- Imports use `@/` for anything outside the current folder and are grouped: packages, then `@/…`, then relative.

## Code

- Files and folders are kebab-case. Components are PascalCase and hooks are `useX`. Constants are UPPER_SNAKE_CASE.
- Name things with the glossary's terms (Video, Watch page, Resume Position, Quality Mode, …) and capitalise them in comments as the glossary does.
- Keep logic pure and separate from React and native APIs (`helpers.ts`, service modules), and unit-test it there. Hooks and components wire it to the player, storage and UI.
- Give each exported function, type and non-obvious field a one-line doc comment that says why or what, not how.
- Style with the theme's `Spacing` and `useTheme()` colours. Colours over video are fixed (white on black).
- The expo-video player is configured by mutating it. Disable `react-hooks/immutability` for just that line or file, with a reason (`use-watch-session.ts`).
- Animate with Reanimated layout animations (`entering`/`exiting`), as `animated-icon` does.

## Tests

- Jest tests go in `__tests__/<module>.test.ts` beside the module, and test public functions through `describe`/`it` sentences that state the behaviour, often citing the rule they cover.
- Prefer real logic and recorded fixtures (`__fixtures__/`) to mocks. Don't snapshot UI.
