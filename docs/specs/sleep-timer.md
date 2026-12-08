# Sleep Timer

## Problem

Falling asleep to a Video means it plays on until it ends, and it keeps playing in the background with the screen off.

## Solution

From the Watch page you set a Sleep Timer of 5, 10, 15, 30 minutes or 1 hour. When it runs out, the Video fades out and pauses, exactly as if you had paused it yourself.

## User flow

Modelled on YouTube's sleep timer (⋮ → Sleep timer → list of durations).

1. A ⋮ button sits in the top-right corner of the inline player, always visible and semi-transparent.
2. ⋮ opens a bottom sheet with one row: "Sleep timer" on the left, and on the right the state, `Off` or `12 min left`, followed by a › arrow.
3. Tapping the row switches the sheet to the options, with the current one checked: Off, 5 minutes, 10 minutes, 15 minutes, 30 minutes, 1 hour.
4. Picking an option closes the sheet and shows a toast:
   - a duration: `Sleep timer set to 5 minutes` … `Sleep timer set to 1 hour`
   - Off: `Sleep timer off`

## Rules

1. A Sleep Timer belongs to the current Video on the current Watch page. It always starts as Off and is never saved.
2. It counts wall-clock time. Pausing, resuming and buffering do not affect it, whatever caused them: the native controls, the notification, headphones or a call.
3. Picking any duration, the current one included, restarts the countdown from that value. Picking Off ends it.
4. It ends when it runs out, when you pick Off, when you open another Video (a Related Video or the Up Next), or when you leave the Watch page (leaving and coming back included).
5. Tapping Replay on the same Video does not end it.
6. If it runs out while the Video plays, the volume fades over the last ~10 seconds, then the Video pauses as a manual pause would, with the Resume Position saved. The volume then returns to normal.
7. If it runs out while the Video is paused, it ends quietly: no toast, the label returns to `Off`, and pressing play later plays normally.
8. Pausing during the fade restores the volume at once. The countdown continues under Rules 6 and 7.
9. The label rounds up to whole minutes: `60 min left` just after setting 1 hour, `5 min left` at 4:01, and `1 min left` under a minute.

## Limits

- `expo-video` 58 emits no event when its native controls show or hide, and accepts no extra buttons in them. So ⋮ cannot follow the controls' visibility.
- On Android, native fullscreen is a separate Activity, and React Native cannot draw over it. So ⋮ is unavailable in fullscreen.
- React Native pauses JS timers on Android while the app is in the background. The deadline is checked on the player's time updates (every second, delivered during background playback) instead of with `setTimeout`.
- The player exposes `volume`, which makes the fade possible.

## Implementation decisions

- The Sleep Timer is part of the Watch page's session, alongside Quality Mode and History. A new Watch page means a new session, which is what ends it under Rule 4.
- It stores a deadline (a wall-clock time), not a remaining duration. The label and the fade are computed from the deadline.
- The pure logic lives in its own module and is unit-tested: the remaining-minutes label, the fade volume at a given time, and the outcome on each time update (keep playing, fade, pause, end quietly).
- The ⋮ button, the bottom sheet and the toast are plain React Native components, so they look the same on Android and iOS. The toast is a shared component.
- No new native dependencies.

## Verification

- Unit tests for the label rounding (Rule 9), the fade curve, and the outcome on each time update (Rules 2, 6, 7, 8).
- On an Android device, screen off, app in the background, Sleep Timer set to 5 minutes: playback fades and pauses within a few seconds of the deadline.
- On a device: ⋮ does not cover any native control in the inline player.

## Out of scope

- Our own player controls. Only they would let ⋮ appear in fullscreen and hide with the controls; candidate for a later feature.
- A Sleep Timer that survives switching Videos.
- An "End of Video" option: the Up Next never autoplays.
- Custom durations.
- Remembering the last chosen duration.
- Showing the countdown in the now-playing notification.
