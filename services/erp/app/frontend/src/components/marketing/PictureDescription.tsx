import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import type { ContentAsset } from "@/lib/types";
import { Input, cx } from "@/components/ui";

/** One picture's description (alt text), saved when the field is left
 *  (BLOG-STREAMLINE). Every picture of an article had none except the cover:
 *  of the four Fiona pictures three went out as `alt=""`, and the fourth
 *  carried a wrong one nobody could correct. Works for imported pictures too.
 *
 *  Saved on its own and at once, not with "Save draft": the description
 *  belongs to the PICTURE, which other entries may show as well. */
export default function PictureDescription({
  asset,
  required,
  disabled,
}: {
  asset: ContentAsset;
  /** The picture goes onto the website: empty is a blocker there. */
  required: boolean;
  disabled: boolean;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [value, setValue] = useState(asset.alt_text ?? "");
  const [saved, setSaved] = useState(asset.alt_text ?? "");
  useEffect(() => {
    setValue(asset.alt_text ?? "");
    setSaved(asset.alt_text ?? "");
  }, [asset.id, asset.alt_text]);

  const save = useMutation({
    mutationFn: async (alt: string) => {
      const { data } = await api.patch<ContentAsset>(`/content/assets/${asset.id}`, { alt_text: alt });
      return data;
    },
    onSuccess: (data) => {
      setSaved(data.alt_text ?? "");
      queryClient.invalidateQueries({ queryKey: ["content-item"] });
      queryClient.invalidateQueries({ queryKey: ["content-website"] });
      queryClient.invalidateQueries({ queryKey: ["content-assets"] });
    },
    onError: () => toast("The description could not be saved.", "error"),
  });

  const missing = required && !value.trim();
  return (
    <div className="space-y-0.5">
      <Input
        dense
        fluid
        className={cx("w-full", missing && "border-amber-600")}
        value={value}
        placeholder="Describe the picture"
        aria-label={`Description of picture ${asset.id}`}
        title="What a reader who cannot see the picture should know. Saved when you leave the field."
        disabled={disabled || save.isPending}
        onChange={(e) => setValue(e.target.value)}
        onBlur={() => {
          if (value.trim() !== saved.trim()) save.mutate(value);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") (e.target as HTMLInputElement).blur();
        }}
      />
      {missing && <p className="text-xs text-amber-600">Needed for the website.</p>}
    </div>
  );
}
