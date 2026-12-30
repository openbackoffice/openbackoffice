import { useCallback } from "react";
import { useNavigate } from "react-router-dom";

/** One step back in the browser history if there is one INSIDE the app, else
 *  `fallback`.
 *
 *  For the arrow at the top of a phone screen that a tap in a list has opened:
 *  going back must remove the step, or the back gesture afterwards returns to the
 *  very screen the arrow just left. A page opened from a link has no step below
 *  it, and `navigate(-1)` there would leave the app. React Router numbers its
 *  entries in `history.state.idx`, which is what tells the two apart. */
export function useStepBack(): (fallback: () => void) => void {
  const navigate = useNavigate();
  return useCallback(
    (fallback: () => void) => {
      if ((window.history.state as { idx?: number } | null)?.idx) navigate(-1);
      else fallback();
    },
    [navigate],
  );
}
