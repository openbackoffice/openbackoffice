/** Putting a hashtag into a post, without taking anything out of it.
 *
 *  WHY THE RULE IS "APPEND, NEVER REWRITE"
 *  ---------------------------------------
 *  The bot has a cleaner (`_social_clean_caption`) that strips every tag not on
 *  its approved list, de-duplicates, removes URLs and advertising phrases, and
 *  caps a pure-X post at two tags. **None of it runs for a post written in the
 *  ERP** — `_erp_post_one_channel` hands `body` to the adapter unchanged — and
 *  the first real post proved it: "#the town #Gardenroute #MapofAfrica" went
 *  out on 2026-08-22 with three tags where the cleaner allows two, and
 *  `#MapofAfrica` has never been on the list at all.
 *
 *  That difference is a DECISION, not a gap. Rewriting what somebody typed,
 *  behind their back, at the moment they press Save, is the worse default. So
 *  this module only ever adds, and a tag typed by hand stays exactly as typed —
 *  spelling, casing and all — whether or not the curated list has heard of it.
 *
 *  What replaces the silent correction is the composer showing the list, which
 *  is the whole of SO-2 Teil D Block 3.
 */

/** Every hashtag in a text, lowercased, as a set for membership tests.
 *
 *  ⚠️ Whole tokens, never prefixes. `#the town` and `#wildernesssouthafrica`
 *  are two tags, and a `includes("#the town")` check would call the second
 *  one the first and refuse to insert it.
 */
export function tagsInText(text: string): Set<string> {
  const found = text.match(/#\w+/g) ?? [];
  return new Set(found.map((tag) => tag.slice(1).toLowerCase()));
}

/** Is this tag already in the text? Case-insensitive, because `#the town` and
 *  `#the town` are one tag to every channel that reads them. */
export function textHasTag(text: string, tag: string): boolean {
  return tagsInText(text).has(normaliseTag(tag));
}

/** A tag as it is stored and compared: no leading `#`, lowercase, trimmed.
 *
 *  The display form keeps whatever casing it was given — `#GardenRoute` reads
 *  better than `#gardenroute` and both post identically — so the two forms are
 *  kept apart rather than folded into one.
 */
export function normaliseTag(tag: string): string {
  return tag.trim().replace(/^#+/, "").toLowerCase();
}

/** Add a tag to the end of the text, or hand back the text untouched.
 *
 *  ⚠️ **A single space, not a new line**, and that is a choice worth naming.
 *  The bot's cleaner puts its tags in a block two lines down, which is the
 *  usual advice for a caption. This does not, because it is not composing a
 *  finished post — it is helping somebody type, one tag at a time, and a
 *  function that pushes the cursor two lines away after every click fights the
 *  person using it. The block is theirs to make if they want one.
 */
export function appendTag(text: string, tag: string): string {
  const clean = normaliseTag(tag);
  if (!clean) return text;
  // Already there: this is the second click on the same chip, and the answer is
  // to do nothing at all rather than to add a duplicate the channels would
  // then de-duplicate for us, differently on each one.
  if (textHasTag(text, clean)) return text;

  // The display form, not the normalised one — a tag stored as "GardenRoute"
  // goes in as "#GardenRoute".
  const display = tag.trim().replace(/^#+/, "");
  const body = text.replace(/\s+$/, "");
  return body ? `${body} #${display}` : `#${display}`;
}
