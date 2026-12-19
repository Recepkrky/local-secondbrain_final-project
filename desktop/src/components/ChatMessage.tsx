import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react";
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
  turn: ChatTurn;
  onStreamStep?: () => void;
  onAskGeneral?: () => void;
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

/** **bold**, `code` and [n] citations inside one line of the answer. */
function renderInline(line: string, turnId: number, sources: Set<number>): ReactNode[] {
  const parts = line.split(/(\*\*[^*]+\*\*|`[^`]+`|\[\d+\])/g);
  return parts.map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={index}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }
    const citation = /^\[(\d+)\]$/.exec(part);
    if (citation) {
      const number = Number(citation[1]);
      return sources.has(number) ? (
        <a key={index} className="cite" href={`#source-${turnId}-${number}`}>
          {number}
        </a>
      ) : null;
    }
    return <Fragment key={index}>{part}</Fragment>;
  });
}

const BULLET = /^\s*[*\-•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

type Block = { kind: "p"; lines: string[] } | { kind: "ul" | "ol"; items: string[] };

/** Paragraphs and the model's markdown lists ("* item", "- item", "1. item"). */
function toBlocks(text: string): Block[] {
  const blocks: Block[] = [];
  for (const paragraph of text.split(/\n{2,}/)) {
    for (const line of paragraph.split("\n")) {
      if (!line.trim()) {
        continue;
      }
      const bullet = BULLET.exec(line);
      const numbered = bullet ? null : NUMBERED.exec(line);
      const kind = bullet ? "ul" : numbered ? "ol" : "p";
      const content = bullet?.[1] ?? numbered?.[1] ?? line;
      const last = blocks[blocks.length - 1];
      if (kind === "p") {
        if (last?.kind === "p") {
          last.lines.push(content);
        } else {
          blocks.push({ kind, lines: [content] });
        }
      } else if (last?.kind === kind) {
        last.items.push(content);
      } else {
        blocks.push({ kind, items: [content] });
      }
    }
    // A blank line ends a paragraph or a list.
    blocks.push({ kind: "p", lines: [] });
  }
  return blocks.filter((block) => block.kind !== "p" || block.lines.length > 0);
}

function AnswerText({ text, turnId, sources }: { text: string; turnId: number; sources: Set<number> }) {
  return (
    <div className="answer-text">
      {toBlocks(text).map((block, index) => {
        if (block.kind === "p") {
          return (
            <p key={index}>
              {block.lines.map((line, lineIndex) => (
                <Fragment key={lineIndex}>
                  {lineIndex > 0 && <br />}
                  {renderInline(line, turnId, sources)}
                </Fragment>
              ))}
            </p>
          );
        }
        const List = block.kind;
        return (
          <List key={index}>
            {block.items.map((item, itemIndex) => (
              <li key={itemIndex}>{renderInline(item, turnId, sources)}</li>
            ))}
          </List>
        );
      })}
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

export function ChatMessage({ turn, onStreamStep, onAskGeneral, onWebDecision }: ChatMessageProps) {
  const answer = turn.answer;
  const words = useMemo(() => (answer ? answer.answer.match(/\S+\s*|\s+/g) ?? [] : []), [answer]);
  // Only reveal answers that finish while mounted; remounting after returning from another page
  // shows already-finished answers whole immediately.
  const [shouldReveal, setShouldReveal] = useState(() => turn.state !== "done");
  const [shown, setShown] = useState(() => (shouldReveal ? 0 : words.length));
  const elapsed = useElapsed(turn.state === "loading");
  const generalElapsed = useElapsed(turn.general?.state === "loading");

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
            {turn.query.startsWith("/tools ") ? "Using tools…" : turn.filesOnly ? "Reading your files…" : "Thinking…"}{" "}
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
              Try other words or open Indexed files to check the list.
            </p>
          </div>
        )}

        {turn.state === "done" && answer && answer.basis !== "none" && (
          <>
            <span className={answer.basis === "files" ? "answer-basis" : "answer-basis is-general"}>
              {answer.basis === "tools" ? "Tool-assisted answer · verify sources" : answer.basis === "files"
                ? `From your files · ${sources.length} ${sources.length === 1 ? "source" : "sources"}`
                : "General knowledge · not from your files"}
            </span>
            <AnswerText text={words.slice(0, shown).join("")} turnId={turn.id} sources={cited} />
            {revealing && <span className="stream-cursor" aria-hidden="true" />}
            {!revealing && answer.basis === "general" && (
              <p className="answer-note">
                Your files did not cover this, so the local model answered from what it knows. Check
                important facts.
              </p>
            )}
            {!revealing && sources.length > 0 && (
              <ol className="answer-sources" aria-label="Sources">
                {sources.map((source) => (
                  <SourceItem key={source.number} source={source} turnId={turn.id} />
                ))}
              </ol>
            )}
          </>
        )}

        {turn.state === "done" && answer && answer.basis !== "general" && answer.basis !== "tools" && !revealing && (
          <div className="answer-general">
            {!turn.general && onAskGeneral && (
              <button type="button" className="answer-general-button" onClick={onAskGeneral}>
                Also answer from general knowledge
              </button>
            )}
            {turn.general?.state === "loading" && (
              <p className="search-loading">
                Thinking… <span className="answer-elapsed">{generalElapsed} s</span>
              </p>
            )}
            {turn.general?.state === "error" && turn.general.error && (
              <div className="error-box" role="alert">
                <div className="error-box-header">
                  <span className="error-code">{turn.general.error.code}</span>
                </div>
                <p className="error-message">{turn.general.error.message}</p>
                <button type="button" className="answer-general-button" onClick={onAskGeneral}>
                  Try again
                </button>
              </div>
            )}
            {turn.general?.state === "done" && turn.general.answer && (
              <>
                <span className="answer-basis is-general">General knowledge · not from your files</span>
                <AnswerText text={turn.general.answer.answer} turnId={turn.id} sources={new Set()} />
                <p className="answer-note">
                  The local model answered from what it knows, without your files. Check important
                  facts.
                </p>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
