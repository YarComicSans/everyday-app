/**
 * The Sleep Timer's pure logic. A Sleep Timer is a wall-clock deadline (ms since the epoch);
 * the label, the fade and the outcome on each time update are all computed from it.
 */

/** The durations offered, in the order shown. */
export const SLEEP_TIMER_OPTIONS: readonly { minutes: number; label: string }[] = [
  { minutes: 5, label: '5 minutes' },
  { minutes: 10, label: '10 minutes' },
  { minutes: 15, label: '15 minutes' },
  { minutes: 30, label: '30 minutes' },
  { minutes: 60, label: '1 hour' },
];

/** A running Sleep Timer: the duration picked and the wall-clock deadline it counts down to. */
export type RunningSleepTimer = { minutes: number; deadline: number };

/** Seconds before the deadline over which the volume fades to silence. */
export const FADE_SECONDS = 10;

/** The deadline for a Sleep Timer of `minutes` set at `now`. */
export function deadlineFor(minutes: number, now: number): number {
  return now + minutes * 60_000;
}

/** `12 min left`: the time to the deadline rounded up to whole minutes, never below 1. */
export function remainingLabel(deadline: number, now: number): string {
  return `${Math.max(1, Math.ceil((deadline - now) / 60_000))} min left`;
}

/** The player volume at `now`: full until the last `FADE_SECONDS`, then falling linearly to 0 at the deadline. */
export function fadeVolume(deadline: number, now: number): number {
  const seconds = (deadline - now) / 1000;
  if (seconds >= FADE_SECONDS) return 1;
  return Math.max(0, seconds / FADE_SECONDS);
}

/**
 * What a running Sleep Timer asks of the player at `now`:
 * - `play`: not run out yet; set the volume (faded only while playing, so a pause restores it).
 * - `pause`: ran out while playing; pause as a manual pause would.
 * - `end`: ran out while paused; end without touching playback.
 */
export type SleepTimerOutcome = { action: 'play'; volume: number } | { action: 'pause' } | { action: 'end' };

/** The outcome on a time update at `now`. `playing` includes buffering: the countdown ignores both (Rule 2). */
export function sleepTimerTick(deadline: number, now: number, playing: boolean): SleepTimerOutcome {
  if (now >= deadline) return playing ? { action: 'pause' } : { action: 'end' };
  return { action: 'play', volume: playing ? fadeVolume(deadline, now) : 1 };
}

/** The toast confirming a picked option; `null` is Off. */
export function toastFor(minutes: number | null): string {
  const option = SLEEP_TIMER_OPTIONS.find((o) => o.minutes === minutes);
  return option ? `Sleep timer set to ${option.label}` : 'Sleep timer off';
}
