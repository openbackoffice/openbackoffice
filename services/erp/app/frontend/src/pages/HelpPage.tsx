import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import { Card, CardBody, Field, PageHeader, Select } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import { HELP_TOPICS, fillAssistant, topicByKey } from "@/lib/help-content";
import { useInstanceBranding } from "@/lib/useInstanceBranding";

/** The in-app user guide (Session 23-A, D153).
 *
 *  The `?` in the header links here with `?topic=` set to the module you were
 *  standing in, so help opens on the thing you were looking at rather than at
 *  a table of contents you then have to read.
 *
 *  Topics whose module you do not hold are left out. That is shortening, not
 *  hiding: nothing here is confidential, it just spares a POS-only account ten
 *  sections about leave cycles. */
export default function HelpPage() {
  const [params, setParams] = useSearchParams();
  const { can } = useAuth();
  const isMobile = useIsMobile();
  const { assistantName, assistantMention } = useInstanceBranding();
  const fill = (text: string) => fillAssistant(text, assistantName, assistantMention);

  const topics = useMemo(
    () => HELP_TOPICS.filter((t) => !t.module || can(t.module)),
    [can],
  );

  const requested = params.get("topic") ?? "";
  // Fall back to the first topic the reader may see rather than to a fixed
  // key: a POS-only account asking for /help?topic=staff must land somewhere
  // real, not on a blank page.
  const active = topicByKey(requested) && topics.some((t) => t.key === requested)
    ? topicByKey(requested)!
    : topics[0];

  function select(key: string) {
    setParams({ topic: key }, { replace: true });
  }

  if (!active) {
    return <PageHeader title="Help" subtitle="Nothing to show for this account yet." />;
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Help"
        subtitle="How this system works, module by module."
      />

      {/* Stacks under lg so the topic list sits above the text on a phone
          instead of squeezing it into a column too narrow to read.

          But stacked, THIRTEEN topic buttons are 468px of navigation before the
          first sentence — the chrome-share check measured 0.83 of the fold at
          320px, the worst number anywhere in the app (23-D). Below md the same
          list is one `<select>`: identical choice, one row, and a native picker
          is the better thumb target anyway. Two branches rather than CSS,
          because a list and a dropdown are different ELEMENTS, not one element
          in two styles. */}
      <div className="grid grid-cols-1 lg:grid-cols-[16rem_minmax(0,1fr)] gap-4 items-start">
        {isMobile ? (
          <Field label="Topic" htmlFor="help-topic">
            <Select id="help-topic" value={active.key} onChange={(e) => select(e.target.value)}>
              {topics.map((topic) => (
                <option key={topic.key} value={topic.key}>{topic.title}</option>
              ))}
            </Select>
          </Field>
        ) : (
          <Card as="nav" className="p-2">
            <ul className="space-y-0.5">
              {topics.map((topic) => {
                const isActive = topic.key === active.key;
                return (
                  <li key={topic.key}>
                    <button
                      type="button"
                      onClick={() => select(topic.key)}
                      aria-current={isActive ? "page" : undefined}
                      className={`w-full max-md:min-h-[44px] text-left px-3 py-2 rounded-lg text-sm transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 ${
                        isActive
                          ? "bg-accent-50 text-accent-700 font-medium"
                          : "text-gray-500 hover:bg-gray-100 hover:text-gray-800"
                      }`}
                    >
                      {topic.title}
                    </button>
                  </li>
                );
              })}
            </ul>
          </Card>
        )}

        <Card as="article">
          <CardBody className="space-y-6">
            <div>
              <h2 className="text-lg font-semibold text-gray-900">{active.title}</h2>
              <p className="text-sm text-gray-400 mt-0.5">{active.summary}</p>
            </div>

            {active.sections.map((section) => (
              <section key={section.heading} className="space-y-2">
                <h3 className="text-sm font-semibold text-gray-800">{section.heading}</h3>
                {section.body && (
                  // max-w-prose, not a fixed column: forms and prose want a
                  // readable line length even when the page is full width (D51).
                  <p className="text-sm text-gray-500 leading-relaxed max-w-prose">
                    {fill(section.body)}
                  </p>
                )}
                {section.points && (
                  <ul className="space-y-1.5 max-w-prose">
                    {section.points.map((point) => (
                      <li key={point} className="flex gap-2 text-sm text-gray-500 leading-relaxed">
                        <span aria-hidden className="text-gray-400 flex-shrink-0">
                          •
                        </span>
                        <span>{fill(point)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ))}
          </CardBody>
        </Card>
      </div>
    </div>
  );
}
