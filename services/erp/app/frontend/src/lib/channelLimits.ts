/** What each channel will actually accept — pictures and characters.
 *
 *  WHY THIS FILE EXISTS
 *  --------------------
 *  Because the composer showed NONE of it, and the channels enforce it
 *  silently. Attach twelve pictures and pick X: the adapter logs a warning and
 *  throws eight of them away
 *  (`the bot-telegram-bot.py`, `social_post_to_x`, "X: %d Bilder > 4-Limit,
 *  kürze auf erste 4"). Write 300 characters and pick X: the adapter answers
 *  "X-Caption 300 chars > 280 Limit" and the channel is recorded as `failed`,
 *  five minutes after the person walked away from the screen. Both are cheap to
 *  learn while writing and expensive to learn afterwards.
 *
 *  ⚠️ **THE NUMBERS LIVE IN THE ADAPTERS, AND THIS IS A SECOND COPY.** That is
 *  worth stating plainly rather than pretending otherwise. The ERP holds no
 *  channel token and never calls Facebook, Instagram or X — the bot does, with
 *  code the ERP cannot read. So a mirror is the only shape available, and the
 *  question is not "how do we avoid two lists" but "what happens when they
 *  drift". Two answers, both here:
 *
 *    1. Each number carries the adapter function it was read from, so the next
 *       person can check it in one grep instead of guessing.
 *    2. **An unknown channel does not fall through to "no limits".**
 *       `limitsFor` returns `null` and `channelWarnings` says so out loud. The
 *       calm default — silence — is exactly what a fifth channel would inherit,
 *       and silence here reads as "nothing to worry about". Same rule
 *       `lib/tokenScopes.ts` learned the hard way when a `publish` token
 *       rendered as "read only".
 *
 *  WARN, NEVER BLOCK
 *  -----------------
 *  the operator’s decision in the SO-2 Teil D scope sync: say "X takes the first 4 of
 *  7" and leave it there. Nothing in this file disables Save. A post that
 *  breaks a limit is a post somebody may still want to write and fix later, and
 *  a composer that refuses to store what was typed is the draft-loss problem
 *  SO-2 Teil A was built to end.
 */

/** The four the catalogue knows. Mirrors `CHANNELS` in
 *  `backend/app/models/content.py`; `channelLimits.test.ts` holds them side by
 *  side so a fifth channel cannot arrive here unnoticed. */
export const ALL_CHANNELS = ["facebook", "instagram", "x", "website"] as const;

export type KnownChannel = (typeof ALL_CHANNELS)[number];

export const CHANNEL_LABEL: Record<string, string> = {
  facebook: "Facebook",
  instagram: "Instagram",
  x: "X",
  website: "Website",
  wordpress: "WordPress (old)",
};

/** How this channel is named on screen, and its own name when we have none. */
export function channelLabel(channel: string): string {
  return CHANNEL_LABEL[channel] ?? channel;
}

export interface ChannelLimits {
  /** Fewest pictures the channel will accept. 1 means text-only is impossible. */
  minImages: number;
  /** Most pictures that will actually go out. `null` = no cap anybody enforces. */
  maxImages: number | null;
  /** Longest text the channel takes. `null` = nothing our adapters check. */
  maxChars: number | null;
  /** Whether the bot can publish here at all. */
  postable: boolean;
  /** Where the numbers above were read from, for whoever checks them next. */
  measuredIn: string;
}

/** ⚠️ Every value below was read out of an adapter, not looked up on a
 *  platform's documentation page. What matters is what OUR code does with a
 *  post, and in two places that is stricter than the platform and in one place
 *  it is looser. */
export const CHANNEL_LIMITS: Record<string, ChannelLimits> = {
  facebook: {
    // ⚠️ **0, not 1**, and the previous version of this screen said otherwise.
    // `social_post_to_facebook` has an explicit `len(valid_paths) == 0` branch
    // that posts the text to `/feed`; Facebook is only grouped with Instagram
    // in the old warning, never measured. Instagram is the one that genuinely
    // refuses.
    minImages: 0,
    // Nothing in our code caps this — every picture goes out as
    // `attached_media[i]`. Meta's own limit is 10, so the eleventh may be
    // dropped by them rather than by us, and the warning says which.
    maxImages: 10,
    maxChars: null,
    postable: true,
    measuredIn: "social_post_to_facebook",
  },
  instagram: {
    // ⚠️ **A MINIMUM, and the only one of the four.** The Graph endpoint takes
    // `image_url` or, for a Reel, `video_url`; there is nothing to post with
    // neither: "IG braucht ein Bild oder ein Video". A video counts toward it
    // (`channelWarnings`, `videoCount`).
    minImages: 1,
    // 1 is a single post, 2–10 a carousel. Past 10 the adapter truncates
    // silently, with a log line nobody reads.
    maxImages: 10,
    maxChars: null,
    postable: true,
    measuredIn: "social_post_to_instagram",
  },
  x: {
    minImages: 0,
    // Truncated silently: "X: %d Bilder > 4-Limit, kürze auf erste 4".
    maxImages: 4,
    // A hard refusal, not a truncation — the adapter returns
    // `(False, "X-Caption N chars > 280 Limit — bitte kürzen.")` before it
    // uploads anything, and the channel is recorded as `failed`.
    maxChars: 280,
    postable: true,
    measuredIn: "social_post_to_x",
  },
  website: {
    minImages: 0,
    maxImages: null,
    maxChars: null,
    // ⚠️ **The bot cannot publish a blog article.** It goes out as a pull
    // request from the article (tenant B-WEB-1), so a draft planned for the
    // website reaches Teil C, finds no adapter, and comes back `failed` with a
    // reason. Saying that here costs one line.
    postable: false,
    measuredIn: "bf2_bridge.POSTABLE_CHANNELS",
  },
};

/** What this channel accepts, or `null` when this build has never heard of it. */
export function limitsFor(channel: string): ChannelLimits | null {
  return CHANNEL_LIMITS[channel] ?? null;
}

export interface ChannelWarning {
  /** Stable across renders, so React has a key that is not the index. */
  id: string;
  tone: "warning" | "danger";
  text: string;
}

/** Everything worth saying about this combination of channels, pictures and text.
 *
 *  ONE function rather than a warning per rule, because the composer has ONE
 *  place to put them — the existing "no picture" line under the channel chips.
 *  A second warning surface beside it is how a screen ends up with two
 *  half-truths in different colours.
 *
 *  `imageCount` and `videoCount` are counted apart, because the bot treats
 *  them apart. **A post is pictures OR one video** (SOCIAL-VIDEO-1,
 *  2026-10-25, `bf2_bridge.select_post_assets`): with a video attached, the
 *  first video goes out as a Facebook video, an Instagram Reel and an X video,
 *  and the pictures stay behind. Before that the bot dropped every video and
 *  a video-only draft reached Instagram with nothing, so the count was
 *  pictures only; counting attachments would have hidden that behind a
 *  reassuring "one attached".
 */
export function channelWarnings(
  channels: string[],
  imageCount: number,
  text: string,
  videoCount = 0,
): ChannelWarning[] {
  const warnings: ChannelWarning[] = [];
  const chars = text.length;
  const hasVideo = videoCount > 0;

  // ⚠️ Grouped rather than one line per channel, because this is the case that
  // fires most often and two identical sentences stacked on top of each other
  // read as a bug in the screen. A video satisfies the minimum: Instagram
  // takes it as a Reel.
  const needMedia = hasVideo
    ? []
    : channels.filter((c) => imageCount < (limitsFor(c)?.minImages ?? 0)).map(channelLabel);
  if (needMedia.length > 0) {
    warnings.push({
      id: "min-images",
      tone: "warning",
      text:
        `${needMedia.join(" and ")} will not accept a post without a picture or video. ` +
        "Add one before this goes out.",
    });
  }

  // Said once, not per channel: the rule is the same on all three.
  const leftBehind = hasVideo ? imageCount + videoCount - 1 : 0;
  if (leftBehind > 0 && channels.some((c) => limitsFor(c)?.postable)) {
    warnings.push({
      id: "video-alone",
      tone: "warning",
      text:
        "With a video attached, this goes out as a video and only the first video is sent. " +
        `The other ${leftBehind} ${leftBehind === 1 ? "file stays" : "files stay"} behind.`,
    });
  }

  for (const channel of channels) {
    const limits = limitsFor(channel);
    const label = channelLabel(channel);

    if (!limits) {
      // The fifth channel, arriving in a build that predates it. It gets the
      // loudest tone available rather than the quietest, because "we know
      // nothing about this" and "there is nothing to worry about" must not
      // look the same.
      warnings.push({
        id: `unknown-${channel}`,
        tone: "danger",
        text:
          `No limits are recorded here for ${label}, so nothing on this screen ` +
          "can tell you what it will accept. Check before scheduling it.",
      });
      continue;
    }

    if (!limits.postable) {
      warnings.push({
        id: `unpostable-${channel}`,
        tone: "danger",
        text:
          `${label} cannot be published from here. The bot can only create a ` +
          `${label} draft, so this channel will come back as failed.`,
      });
    }

    // With a video the pictures do not go out at all, which "video-alone"
    // already says; a second "only 4 of 7" line would contradict it.
    if (!hasVideo && limits.maxImages !== null && imageCount > limits.maxImages) {
      const dropped = imageCount - limits.maxImages;
      warnings.push({
        id: `max-images-${channel}`,
        tone: "warning",
        text:
          `${label} takes ${limits.maxImages} pictures. Of the ${imageCount} ` +
          `attached, the first ${limits.maxImages} go out and ${dropped} ` +
          `${dropped === 1 ? "does" : "do"} not.`,
      });
    }

    if (limits.maxChars !== null && chars > limits.maxChars) {
      warnings.push({
        id: `max-chars-${channel}`,
        // Danger rather than warning: this one is not a truncation. The
        // adapter refuses the whole post and the channel is recorded failed.
        tone: "danger",
        text:
          `${label} allows ${limits.maxChars} characters and this text has ` +
          `${chars}. ${label} will refuse the post — shorten it by ` +
          `${chars - limits.maxChars}.`,
      });
    }
  }

  return warnings;
}
