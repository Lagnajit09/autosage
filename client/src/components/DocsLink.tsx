import type { MouseEvent, ReactNode } from "react";
import { ArrowUpRight } from "lucide-react";

import { docsUrl, type DocsTopic } from "@/lib/docs";
import { cn } from "@/lib/utils";

/** Inline "Learn more" link to a docs section, opened in a new tab.
 * Sits at the end of a hint or description line. */
export const DocsLink = ({
  to,
  children = "Learn more",
  className,
}: {
  to: DocsTopic;
  children?: ReactNode;
  className?: string;
}) => (
  <a
    href={docsUrl(to)}
    target="_blank"
    rel="noopener noreferrer"
    // Links inside clickable rows/menus/composers must not trigger them.
    onClick={(e: MouseEvent) => e.stopPropagation()}
    onMouseDown={(e: MouseEvent) => e.stopPropagation()}
    className={cn(
      "inline-flex items-center gap-0.5 whitespace-nowrap font-medium text-ui-accent underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40 rounded-sm",
      className,
    )}
  >
    {children}
    <ArrowUpRight className="h-3 w-3" aria-hidden />
    <span className="sr-only"> (opens the docs in a new tab)</span>
  </a>
);

export default DocsLink;
