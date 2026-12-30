import { useEffect, useMemo, useRef, useState } from "react";
import { debounce } from "@/lib/debounce";
import { Input } from "@/components/ui";

/** The search box of the content lists (BLOG-STREAMLINE).
 *
 *  The value lives HERE while typing and reaches the URL (and the query) only
 *  after a 300 ms pause. Before, each keystroke was a URL change, a new query,
 *  a loading state, and an unmounted input: the operator could type one letter.
 *  The other half of the fix is `placeholderData` on the lists, so a running
 *  search never swaps the list for "Loading…" in the first place.
 */
export default function SearchField({
  value,
  onSearch,
  placeholder,
  ariaLabel,
}: {
  value: string;
  onSearch: (value: string) => void;
  placeholder: string;
  ariaLabel: string;
}) {
  const [text, setText] = useState(value);
  const lastSent = useRef(value);
  const onSearchRef = useRef(onSearch);
  onSearchRef.current = onSearch;

  const debounced = useMemo(
    () =>
      debounce((next: string) => {
        lastSent.current = next;
        onSearchRef.current(next);
      }, 300),
    [],
  );
  useEffect(() => () => debounced.cancel(), [debounced]);

  // Follow the URL when it changes from OUTSIDE (back button, a link), but
  // never overwrite what is being typed with the echo of our own update.
  useEffect(() => {
    if (value !== lastSent.current) {
      lastSent.current = value;
      setText(value);
    }
  }, [value]);

  return (
    <Input
      dense
      className="w-48 max-md:w-full"
      type="search"
      placeholder={placeholder}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        debounced.call(e.target.value);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") debounced.flush();
      }}
      aria-label={ariaLabel}
    />
  );
}
