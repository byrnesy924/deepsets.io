// The same breakpoints as the CSS: Tailwind's `sm` is 40rem, and index.css targets coarse
// pointers. Read at event time (never at module load), so they follow rotation and resizing.

/** A phone-sized window: the layout where panels are bottom sheets (Tailwind `max-sm`). */
export const isPhoneLayout = (): boolean => window.matchMedia('(width < 40rem)').matches;

/** Touch is the main input, or the window is narrow: focusing a text field raises the keyboard. */
export const isTouchOrNarrow = (): boolean =>
  window.matchMedia('(pointer: coarse), (width < 40rem)').matches;
