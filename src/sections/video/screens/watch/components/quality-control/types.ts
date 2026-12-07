import type { QualityMode } from '@/sections/video/services/playback';

export type QualityControlProps = {
  value: QualityMode;
  onChange: (mode: QualityMode) => void;
};
