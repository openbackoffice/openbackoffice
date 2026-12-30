import { useEffect, type RefObject } from "react";
import { useLocation } from "react-router-dom";

/** Gets the phone's bar out of the way while somebody reads down a page, and
 *  brings it back the moment they turn around, or reach the end.
 *
 *  It writes one attribute on <html> and nothing else. Scrolling must not
 *  re-render the shell, and the page's primary action, which moves down and folds
 *  to its icon at the same moment, sits somewhere else in the tree entirely. The
 *  styles are the `data-bar` rules in index.css.
 *
 *  `data-keyboard` is the second half of the same question. A phone's keyboard
 *  does not shrink the page, it lies over it, so what is fixed to the bottom ends
 *  up behind it, and in the middle of the screen while the page is being
 *  scrolled to the field. */
export function usePhoneBar(main: RefObject<HTMLElement>, active: boolean) {
  const { pathname } = useLocation();

  useEffect(() => {
    const el = main.current;
    const root = document.documentElement;
    if (!active || !el) return;
    let last = el.scrollTop;
    const onScroll = () => {
      const top = Math.max(0, el.scrollTop);
      const left = el.scrollHeight - el.clientHeight - top;
      if (top < 48 || left < 24) delete root.dataset.bar;
      else if (top > last + 8) root.dataset.bar = "hidden";
      else if (top < last - 8) delete root.dataset.bar;
      else return;
      last = top;
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      el.removeEventListener("scroll", onScroll);
      delete root.dataset.bar;
    };
  }, [main, active, pathname]);

  useEffect(() => {
    const view = window.visualViewport;
    const root = document.documentElement;
    if (!active || !view) return;
    const onResize = () => {
      if (view.scale < 1.01 && view.height < window.innerHeight - 150) root.dataset.keyboard = "open";
      else delete root.dataset.keyboard;
    };
    onResize();
    view.addEventListener("resize", onResize);
    return () => {
      view.removeEventListener("resize", onResize);
      delete root.dataset.keyboard;
    };
  }, [active]);
}
