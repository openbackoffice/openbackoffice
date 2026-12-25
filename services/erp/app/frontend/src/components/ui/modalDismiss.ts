/** When a backdrop gesture really means "close this dialog".
 *
 *  Extracted from `Modal` so it can be tested (see modalDismiss.test.ts). The
 *  rule is small; what it prevents is not.
 *
 *  A DOM `click` fires on the nearest common ancestor of the mousedown and
 *  mouseup targets. Drag a text selection from inside the dialog out past its
 *  edge and that ancestor is the backdrop — so `onClick` on the backdrop ran
 *  although nobody clicked the backdrop, and the dialog closed mid-selection.
 *  In this app that meant losing whatever had been typed into it.
 *
 *  `stopPropagation` on the dialog cannot fix it: the event never travels
 *  through the dialog, it is dispatched above both of them.
 *
 *  Both ends of the gesture must therefore be the backdrop itself.
 */
export function shouldDismissOnBackdrop({
  enabled,
  pressedBackdrop,
  releasedOnBackdrop,
}: {
  /** The dialog's `dismissOnBackdrop` prop. */
  enabled: boolean;
  /** mousedown happened on the backdrop, not inside the dialog. */
  pressedBackdrop: boolean;
  /** The click's target is the backdrop, not inside the dialog. */
  releasedOnBackdrop: boolean;
}): boolean {
  return enabled && pressedBackdrop && releasedOnBackdrop;
}
