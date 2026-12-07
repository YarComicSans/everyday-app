import type { PickerLine } from '@/sections/bus/services/gspns';

export type DirectionPickerProps = {
  line: PickerLine;
  selectedIndex: number;
  onSelect: (index: number) => void;
  onRemove: () => void;
};
