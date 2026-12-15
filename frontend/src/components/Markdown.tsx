import { renderMarkdown } from "@a2ui/markdown-it";
import { useEffect, useState } from "react";

/** Assistant replies: Markdown rendered with A2UI's sanitising renderer (DOMPurify). */
export function Markdown({ text, className = "" }: { text: string; className?: string }) {
  const [html, setHtml] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    renderMarkdown(text).then((rendered) => live && setHtml(rendered));
    return () => {
      live = false;
    };
  }, [text]);
  if (html === null) return <div className={`prose-chat ${className}`}>{text}</div>;
  return <div className={`prose-chat ${className}`} dangerouslySetInnerHTML={{ __html: html }} />;
}
