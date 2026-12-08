import type { RunningSleepTimer } from '../../sleep-timer';

export type SleepTimerMenuProps = {
  /** The running Sleep Timer, or null when it is Off. */
  value: RunningSleepTimer | null;
  /** A picked option: minutes, or null for Off. The sheet closes first. */
  onPick: (minutes: number | null) => void;
};
