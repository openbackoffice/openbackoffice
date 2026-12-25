import { Link, useLocation } from "react-router-dom";
import { Button, EmptyState, PageHeader } from "@/components/ui";
import { topicForPath } from "@/lib/help-content";

/* An address that leads nowhere (23-D).
 *
 * Until this existed the app rendered NOTHING for an unknown path: no message,
 * no header, no way back, just the toast container on an empty surface. Found by
 * mistyping a route while measuring in 23-C, left standing as a finding rather
 * than fixed in passing.
 *
 * A page rather than a silent redirect to the dashboard (the operator’s choice at the
 * 23-D scope sync): being moved somewhere without being told reads as your own
 * misclick, and a stale bookmark then looks like a working link to the wrong
 * screen. Saying it plainly is shorter than wondering.
 *
 * It renders a `PageHeader`, which is not decoration — since D155 the bell and
 * the `?` live there and nowhere else, so a page without one is a page where a
 * lost reader has no help link. That is the same reason `PageState` exists.
 */
export default function NotFoundPage() {
  const location = useLocation();
  // If the address named a module we know, offer that module's help rather than
  // the table of contents. A wrong URL under /staff is still a question about
  // staff.
  const topic = topicForPath(location.pathname);

  return (
    <div className="max-w-4xl space-y-4">
      <PageHeader title="Page not found" />
      <EmptyState
        title="There is nothing at this address."
        hint={`“${location.pathname}” does not match any screen. The link may be old, or a word in it may be misspelled.`}
        action={
          <div className="flex items-center gap-2 flex-wrap justify-center">
            <Link to="/">
              <Button variant="primary">Go to the dashboard</Button>
            </Link>
            <Link to={`/help?topic=${topic}`}>
              <Button>Open help</Button>
            </Link>
          </div>
        }
      />
    </div>
  );
}
