import type { Tag } from "@/lib/types";
import TagBadge, { TagToggle } from "@/components/TagBadge";
import NewTagForm from "@/components/NewTagForm";
import { Eyebrow } from "@/components/ui";

/** The tag block on a contact, shared by the person and the company page.
 *
 *  It exists as one component because the two pages had a copy each and both
 *  copies carried the same contrast defect — the picker painted the tag colour
 *  as text on the dark surface (see `TagToggle`). One copy is one place to fix.
 *
 *  It also settles which mode shows what. The promise in CLAUDE.md §8 is that
 *  view mode shows only fields that are filled in, so view mode lists the tags
 *  this contact actually carries and nothing at all when it carries none. The
 *  full palette of every tag in the system is a picker, and a picker belongs to
 *  edit mode — before this, view mode rendered all tags with the unassigned
 *  ones dimmed, which is the opposite of that promise. Toggling still writes
 *  immediately; there is no separate save for tags. */
export default function TagSection({
  tags,
  allTags,
  editing,
  onToggle,
}: {
  tags: Tag[];
  allTags: Tag[];
  editing: boolean;
  onToggle: (tag: Tag) => void;
}) {
  if (!editing) {
    if (tags.length === 0) return null;
    return (
      <div className="space-y-1.5">
        <Eyebrow>Tags</Eyebrow>
        <div className="flex flex-wrap gap-1.5">
          {tags.map((t) => (
            <TagBadge key={t.id} tag={t} />
          ))}
        </div>
      </div>
    );
  }

  const assigned = new Set(tags.map((t) => t.id));
  return (
    <div className="space-y-2">
      <Eyebrow>Tags</Eyebrow>
      <div className="flex flex-wrap gap-1.5">
        {allTags.map((tag) => (
          <TagToggle
            key={tag.id}
            tag={tag}
            active={assigned.has(tag.id)}
            onToggle={() => onToggle(tag)}
          />
        ))}
      </div>
      <NewTagForm />
    </div>
  );
}
