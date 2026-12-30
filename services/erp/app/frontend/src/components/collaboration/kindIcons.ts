import type { IconName } from "@/components/Icon";

/** What stands beside a pinned resource, the same in a post's chip and in the
 *  panel, so the two are recognisably one thing. */
export const KIND_ICONS: Record<string, IconName> = {
  note: "file",
  link: "link",
  entity: "user",
  mail: "mail",
  kb: "file",
  kb_branch: "folder",
};
