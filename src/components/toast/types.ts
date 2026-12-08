export type ToastProps = {
  message: string;
  /** Called once the toast has been shown for its duration; the owner then stops rendering it. */
  onHide: () => void;
};
