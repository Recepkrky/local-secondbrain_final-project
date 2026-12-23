import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Root, Element, ElementContent } from "hast";
import { useEffect, useMemo, useState } from "react";
import type { Answer, AnswerSource, BackendError } from "../backend";
import { getLocationLabel } from "../utils";

export interface ChatTurn {
  id: number;
  query: string;
  filesOnly: boolean;
  state: "loading" | "done" | "error" | "approval";
  approval?: string;
  provider?: string;
  answer: Answer | null;
  error: BackendError | null;
  /** The model's own answer, asked for under an answer from the files (or a "not found"). */
  general: { state: "loading" | "done" | "error"; answer: Answer | null; error: BackendError | null } | null;
}

interface ChatMessageProps {
  compacting?: boolean;
  turn: ChatTurn;
  onStreamStep?: () => void;
  onWebDecision: (allow: boolean) => void;
}

/** Seconds since `running` became true: a CPU answer takes 5-30 s, so show it is still working. */
function useElapsed(running: boolean): number {
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (!running) {
      return;
    }
    const started = Date.now();
    setElapsed(0);
    const timer = window.setInterval(() => setElapsed(Math.round((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [running]);
  return elapsed;
}

const WORD_TICK_MS = 28;
const MAX_TICKS = 90;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    (window.matchMedia("(prefers-reduced-motion: reduce)").matches ||
      document.body.classList.contains("motion-paused"))
  );
}

// Convert only literal citations in prose. Leave links and code examples intact.
function citations(turnId: number, sources: Set<number>) {
  return () => (tree: Root) => {
    function visit(node: Element) {
      if (["code", "pre", "a"].includes(node.tagName)) return;
      node.children = node.children.flatMap((child): ElementContent[] => {
        if (child.type === "element") visit(child);
        if (child.type !== "text") return [child];
        return child.value.split(/(\[\d+\])/g).map((part, index): ElementContent => {
          const number = Number(part.slice(1, -1));
          if (index % 2 && sources.has(number)) {
            return {
              type: "element", tagName: "a",
              properties: { className: ["cite"], href: `#source-${turnId}-${number}`, ariaLabel: `Source ${number}` },
              children: [{ type: "text", value: String(number) }],
            };
          }
          return { type: "text", value: part };
        });
      });
    }
    if (sources.size) {
      for (const child of tree.children) if (child.type === "element") visit(child);
    }
  };
}

function AnswerText({ text, turnId, sources }: { text: string; turnId: number; sources: Set<number> }) {
  return (
    <div className="answer-text">
      <Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[citations(turnId, sources)]} skipHtml
        components={{
          img: ({ alt }) => <span>{alt}</span>,
          a: ({ href, children, className, ...props }) => {
            if (className === "cite") return <a className="cite" href={href} aria-label={props["aria-label"]}>{children}</a>;
            return href && /^https?:\/\//i.test(href)
              ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
              : <>{children}</>;
          },
        }}>{text}</Markdown>
    </div>
  );
}

function SourceItem({ source, turnId }: { source: AnswerSource; turnId: number }) {
  const location = getLocationLabel({ page: source.page, heading: source.heading });
  return (
    <li id={`source-${turnId}-${source.number}`} className="answer-source">
      <details>
        <summary>
          <span className="answer-source-number">{source.number}</span>
          <span className="result-filename" title={source.path}>
            {source.name}
          </span>
          {location && <span className="result-location">{location}</span>}
        </summary>
        <p className="result-passage">{source.text}</p>
      </details>
    </li>
  );
}

export function ChatMessage({ turn, compacting, onStreamStep, onWebDecision }: ChatMessageProps) {
  const answer = turn.answer;
  const words = useMemo(() => (answer ? answer.answer.match(/\S+\s*|\s+/g) ?? [] : []), [answer]);
  // Only reveal answers that finish while mounted; remounting after returning from another page
  // shows already-finished answers whole immediately.
  const [shouldReveal, setShouldReveal] = useState(() => turn.state !== "done");
  const [shown, setShown] = useState(() => (shouldReveal ? 0 : words.length));
  const elapsed = useElapsed(turn.state === "loading");

  // Reveal the finished answer word by word (it arrives whole; this is only presentation).
  useEffect(() => {
    if (!shouldReveal || turn.state !== "done" || words.length === 0 || prefersReducedMotion()) {
      setShown(words.length);
      if (shouldReveal && turn.state === "done") {
        setShouldReveal(false);
      }
      return;
    }
    const step = Math.max(1, Math.ceil(words.length / MAX_TICKS));
    let count = 0;
    setShown(0);
    const timer = window.setInterval(() => {
      count = Math.min(words.length, count + step);
      setShown(count);
      onStreamStep?.();
      if (count >= words.length) {
        window.clearInterval(timer);
        setShouldReveal(false);
      }
    }, WORD_TICK_MS);
    return () => window.clearInterval(timer);
  }, [shouldReveal, turn.state, words, onStreamStep]);

  const revealing = turn.state === "done" && shown < words.length;
  const cited = new Set(answer?.cited ?? []);
  const sources = (answer?.sources ?? []).filter((source) => answer?.basis === "tools" || cited.has(source.number));

  return (
    <div className="chat-turn">
      <div className="chat-message user">{turn.query}</div>
      <div className="chat-message assistant">
        <strong className="assistant-name">Core</strong>
        {turn.state === "approval" && (
          <div className="answer-general">
            <p>Send this exact query to {turn.provider}?</p>
            <blockquote>{turn.approval}</blockquote>
            <button className="btn-secondary" onClick={() => onWebDecision(true)}>Search once</button>
            <button className="btn-secondary" onClick={() => onWebDecision(false)}>Decline</button>
          </div>
        )}
        {turn.state === "loading" && (
          <p className="search-loading">
            {compacting ? "Compacting conversation context. This may take a few minutes." : turn.query.startsWith("/tools ") ? "Using tools…" : turn.filesOnly ? "Reading your files…" : "Thinking…"}{" "}
            <span className="answer-elapsed">{elapsed} s</span>
            {elapsed >= 8 && (
              <span className="answer-hint">
                The local model runs on this computer; the first answer also loads it.
              </span>
            )}
          </p>
        )}

        {turn.state === "error" && turn.error && (
          <div className="error-box" role="alert">
            <div className="error-box-header">
              <span className="error-code">{turn.error.code}</span>
            </div>
            <p className="error-message">{turn.error.message}</p>
          </div>
        )}

        {turn.state === "done" && answer && answer.basis === "none" && (
          <div className="search-empty">
            <p className="search-empty-title">Not found in your files</p>
            <p className="search-empty-hint">
              Try other words or check the indexed documents in Files.
            </p>
          </div>
        )}

        {turn.state === "done" && answer && answer.basis !== "none" && (
          <>
            <span className={answer.basis === "files" ? "answer-basis" : "answer-basis is-general"}>
              {answer.basis === "inventory" ? "Indexed files" : answer.basis === "tools" ? "Tool-assisted answer · verify sources" : answer.basis === "files"
                ? `From your files · ${sources.length} ${sources.length === 1 ? "source" : "sources"}`
                : "General knowledge"}
            </span>
            <AnswerText text={words.slice(0, shown).join("")} turnId={turn.id} sources={cited} />
            {revealing && <span className="stream-cursor" aria-hidden="true" />}
            {!revealing && sources.length > 0 && (
              <ol className="answer-sources" aria-label="Sources">
                {sources.map((source) => (
                  <SourceItem key={source.number} source={source} turnId={turn.id} />
                ))}
              </ol>
            )}
          </>
        )}

        {/* Preserve secondary replies in historical transcripts. */}
        {turn.general?.answer && (
          <div className="answer-general">
            <span className="answer-basis is-general">General knowledge</span>
            <AnswerText text={turn.general.answer.answer} turnId={turn.id} sources={new Set()} />
          </div>
        )}
      </div>
    </div>
  );
}
