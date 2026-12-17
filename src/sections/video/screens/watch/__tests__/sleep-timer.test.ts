import {
  FADE_SECONDS,
  SLEEP_TIMER_OPTIONS,
  fadeVolume,
  remainingLabel,
  sleepTimerTick,
  toastFor,
} from '../sleep-timer';

const MINUTE = 60_000;
const deadline = 1_000_000_000;
/** The wall-clock time `ms` before the deadline. */
const before = (ms: number) => deadline - ms;

describe('remainingLabel', () => {
  it('shows whole minutes right after setting 1 hour', () => {
    expect(remainingLabel(deadline, before(60 * MINUTE))).toBe('60 min left');
  });

  it('rounds up', () => {
    expect(remainingLabel(deadline, before(4 * MINUTE + 1_000))).toBe('5 min left');
    expect(remainingLabel(deadline, before(4 * MINUTE))).toBe('4 min left');
  });

  it('shows 1 min left under a minute', () => {
    expect(remainingLabel(deadline, before(59_000))).toBe('1 min left');
    expect(remainingLabel(deadline, before(1))).toBe('1 min left');
    expect(remainingLabel(deadline, deadline)).toBe('1 min left');
  });
});

describe('fadeVolume', () => {
  it('is full until the fade starts', () => {
    expect(fadeVolume(deadline, before(5 * MINUTE))).toBe(1);
    expect(fadeVolume(deadline, before(FADE_SECONDS * 1000))).toBe(1);
  });

  it('falls steadily over the last seconds', () => {
    const volumes = [8, 6, 4, 2].map((s) => fadeVolume(deadline, before(s * 1000)));
    expect(volumes[0]).toBeLessThan(1);
    for (let i = 1; i < volumes.length; i++) expect(volumes[i]).toBeLessThan(volumes[i - 1]);
    expect(fadeVolume(deadline, before((FADE_SECONDS / 2) * 1000))).toBeCloseTo(0.5);
  });

  it('is silent at and after the deadline', () => {
    expect(fadeVolume(deadline, deadline)).toBe(0);
    expect(fadeVolume(deadline, deadline + 5_000)).toBe(0);
  });
});

describe('sleepTimerTick', () => {
  it('keeps playing at full volume before the fade, whether playing or not (Rule 2)', () => {
    expect(sleepTimerTick(deadline, before(3 * MINUTE), true)).toEqual({ action: 'play', volume: 1 });
    expect(sleepTimerTick(deadline, before(3 * MINUTE), false)).toEqual({ action: 'play', volume: 1 });
  });

  it('fades over the last seconds while playing (Rule 6)', () => {
    expect(sleepTimerTick(deadline, before(5_000), true)).toEqual({ action: 'play', volume: 0.5 });
  });

  it('restores the volume while paused during the fade (Rule 8)', () => {
    expect(sleepTimerTick(deadline, before(5_000), false)).toEqual({ action: 'play', volume: 1 });
  });

  it('pauses once it runs out while playing (Rule 6)', () => {
    expect(sleepTimerTick(deadline, deadline, true)).toEqual({ action: 'pause' });
    // Background ticks can arrive late; the outcome is the same.
    expect(sleepTimerTick(deadline, deadline + 3_000, true)).toEqual({ action: 'pause' });
  });

  it('ends quietly once it runs out while paused (Rule 7)', () => {
    expect(sleepTimerTick(deadline, deadline, false)).toEqual({ action: 'end' });
    expect(sleepTimerTick(deadline, deadline + 10 * MINUTE, false)).toEqual({ action: 'end' });
  });
});

describe('SLEEP_TIMER_OPTIONS and toastFor', () => {
  it('offers 5, 10, 15, 30 minutes and 1 hour', () => {
    expect(SLEEP_TIMER_OPTIONS.map((o) => o.minutes)).toEqual([5, 10, 15, 30, 60]);
  });

  it('confirms the picked option', () => {
    expect(toastFor(5)).toBe('Sleep timer set to 5 minutes');
    expect(toastFor(60)).toBe('Sleep timer set to 1 hour');
    expect(toastFor(null)).toBe('Sleep timer off');
  });
});
