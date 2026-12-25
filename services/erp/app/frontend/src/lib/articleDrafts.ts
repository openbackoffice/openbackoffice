/** The sentences the composer says about one drafting run (Session BLOG-2).
 *
 *  WHY THESE LIVE HERE AND NOT IN THE COMPONENT
 *  --------------------------------------------
 *  Both have a plural or a zero case, both are statements about what the system
 *  just did, and this module is the only marketing surface where such a sentence
 *  can be tested. That matters more here than the line count suggests: four
 *  times in three sessions the composer has shipped a sentence that was false
 *  about its own system — "Nothing is published from here yet" after the posting
 *  step existed, a warning naming Facebook as refusing text-only posts when its
 *  adapter has an explicit text-only branch, and two more. Every one of them was
 *  prose inside a component, where no test could reach it.
 *
 *  ⚠️ **`draftRunSummary` and `activeVariant` are gone** (Durchspielrunde
 *  2026-08-28). They existed to count variants and to survive a tab whose angle
 *  was missing from a partial result. With one draft per press there is nothing
 *  to count and no tab to lose, so both went rather than being kept "in case" —
 *  and their four tests went with them.
 */

/** What to say about the style corpus the run had available.
 *
 *  ⚠️ **Zero is a real state and gets its own sentence rather than "0
 *  articles".** A company whose catalogue holds no published article yet — tenant A
 *  Ridge today — gets a draft written against the voice specification alone, and
 *  that is a meaningfully different result from one anchored in real posts.
 *  Saying so is the difference between a reader trusting the output and a reader
 *  wondering why it sounds generic.
 *
 *  ⚠️ **It says WHERE the corpus came from since the BLOG-3 run-through**, and
 *  the old sentence — "N published articles used for tone" — is exactly the kind
 *  of true-sounding line this module exists to prevent. It was true and it hid
 *  the finding: those published articles were the wrong corpus, and nothing on
 *  the screen could have told anybody. The server now names the source, and the
 *  two states a reader must be able to tell apart are "the knowledge mount" and
 *  "the catalogue, because the mount had nothing".
 */
export function styleAnchorSummary(count: number, corpus = ""): string {
  if (count <= 0) return "No writing to take the tone from yet";
  if (corpus.trim()) return `Tone from ${corpus.trim()}`;
  return `${count} ${count === 1 ? "article" : "articles"} used for tone`;
}

/** Whether the drafting button can do anything at all, and why not.
 *
 *  Returns `null` when it can run. The two blockers are deliberately different
 *  sentences: an unsaved draft is a step away from working, a missing voice is
 *  a decision somebody has to make.
 */
export function draftingBlocker(
  itemId: string | null,
  hasVoiceSpec: boolean,
): string | null {
  if (!itemId) {
    return "Save the draft first. Drafting reads this entry's own text and pictures, so it needs a saved entry to read.";
  }
  if (!hasVoiceSpec) {
    return "This company has no voice yet, so there is nothing to write in. Open Voice and describe how it should sound.";
  }
  return null;
}
