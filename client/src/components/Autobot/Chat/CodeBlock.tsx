import { useState } from "react";
import { Prism as SyntaxHighlighter } from "react-syntax-highlighter";
import { Copy, Check } from "lucide-react";
import { useTheme } from "@/contexts/theme/theme-context";
import { getDarkTheme, getLightTheme } from "@/utils/getCodeTheme";

export const CodeBlock = ({
  code,
  language,
}: {
  code: string;
  language: string;
}) => {
  const [copied, setCopied] = useState(false);
  const { isDark } = useTheme();
  const theme = isDark ? getDarkTheme() : getLightTheme();

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch (err) {
      console.error("Failed to copy code:", err);
    }
  };

  // Token-backed so the code well follows the theme (the Prism theme above
  // still switches on isDark for token colours).
  const surfaceBg = "rgb(var(--ui-sunken))";
  const surfaceText = "rgb(var(--ui-ink))";

  return (
    <div
      className="relative w-full my-4 border border-ui-line rounded-lg overflow-hidden thin-scrollbar bg-ui-sunken"
      style={{ backgroundColor: surfaceBg }}
    >
      {/* Header strip: language label (left) + copy button (right). Stays
       * compact and matches the body bg so it reads as one surface. */}
      <div className="flex items-center justify-between px-3 py-1.5 border-b border-ui-line">
        <span className="text-[11px] font-mono uppercase tracking-wide text-ui-ink-3 select-none">
          {language || "code"}
        </span>
        <button
          onClick={handleCopy}
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-medium text-ui-ink-2 hover:bg-ui-hover hover:text-ui-ink transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40"
          aria-label={copied ? "Copied" : "Copy code"}
        >
          {copied ? (
            <>
              <Check className="w-3.5 h-3.5 text-ui-ok" />
              <span className="text-ui-ok">
                Copied
              </span>
            </>
          ) : (
            <>
              <Copy className="w-3.5 h-3.5" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>

      <SyntaxHighlighter
        style={theme}
        language={language}
        PreTag="div"
        customStyle={{
          margin: 0,
          padding: "0.75rem 1rem",
          background: "transparent",
          backgroundColor: surfaceBg,
          color: surfaceText,
          fontSize: "0.85rem",
          lineHeight: "1.5",
          // The Prism theme injects its own background on <pre>. Override
          // so our wrapper's color wins consistently.
          border: "none",
          borderRadius: 0,
        }}
        codeTagProps={{
          style: {
            background: "transparent",
            fontFamily:
              'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace',
          },
        }}
      >
        {code}
      </SyntaxHighlighter>
    </div>
  );
};
