import { useEffect, useMemo, useState } from "react";
import type { BackendError, SearchResult } from "../backend";
import { formatScore, getLocationLabel } from "../utils";

export interface ChatTurn {
  id: number;
  query: string;
  state: "loading" | "done" | "error";
  results: SearchResult[];
  warnings: string[];
  error: BackendError | null;
}

interface ChatMessageProps {
  turn: ChatTurn;
  onStreamStep?: () => void;
}

interface StreamProgress {
  cardIndex: number;
  tokenCount: number;
}

const TOKEN_TICK_MS = 24;
const CARD_GAP_MS = 180;
const MAX_TICKS_PER_CARD = 75;

function tokenizePassage(text: string): string[] {
  if (!text) {
    return [];
  }
  return text.match(/^\s+|\S+\s*/g) ?? [text];
}

export function ChatMessage({ turn, onStreamStep }: ChatMessageProps) {
  const tokenizedResults = useMemo(
    () => turn.results.map((result) => tokenizePassage(result.chunk.text)),
    [turn.results],
  );

  const [progress, setProgress] = useState<StreamProgress>({
    cardIndex: 0,
    tokenCount: 0,
  });

  useEffect(() => {
    if (turn.state !== "done" || turn.results.length === 0) {
      setProgress({ cardIndex: 0, tokenCount: 0 });
      return;
    }

    const prefersReducedMotion =
      typeof window !== "undefined" &&
      (window.matchMedia("(prefers-reduced-motion: reduce)").matches ||
        document.body.classList.contains("motion-paused"));

    if (prefersReducedMotion) {
      setProgress({ cardIndex: turn.results.length, tokenCount: 0 });
      return;
    }

    let cancelled = false;
    let timerId: number | null = null;
    let cardIndex = 0;
    let tokenCount = 0;

    setProgress({ cardIndex: 0, tokenCount: 0 });

    const scheduleNext = (delay: number) => {
      timerId = window.setTimeout(() => {
        if (cancelled) {
          return;
        }

        const tokens = tokenizedResults[cardIndex] ?? [];
        if (tokenCount < tokens.length) {
          const step = Math.max(1, Math.ceil(tokens.length / MAX_TICKS_PER_CARD));
          tokenCount = Math.min(tokens.length, tokenCount + step);

          if (
            tokenCount >= tokens.length &&
            cardIndex === tokenizedResults.length - 1
          ) {
            cardIndex = tokenizedResults.length;
            tokenCount = 0;
            setProgress({ cardIndex, tokenCount });
            onStreamStep?.();
            return;
          }

          setProgress({ cardIndex, tokenCount });
          onStreamStep?.();
          scheduleNext(tokenCount < tokens.length ? TOKEN_TICK_MS : CARD_GAP_MS);
          return;
        }

        cardIndex += 1;
        tokenCount = 0;
        setProgress({ cardIndex, tokenCount });
        onStreamStep?.();

        if (cardIndex < tokenizedResults.length) {
          scheduleNext(TOKEN_TICK_MS);
        }
      }, delay);
    };

    scheduleNext(TOKEN_TICK_MS);

    return () => {
      cancelled = true;
      if (timerId !== null) {
        window.clearTimeout(timerId);
      }
    };
  }, [turn.state, turn.results, tokenizedResults, onStreamStep]);

  const totalResults = turn.results.length;
  const isStreaming =
    turn.state === "done" && totalResults > 0 && progress.cardIndex < totalResults;
  const visibleCount =
    turn.state === "done" && totalResults > 0
      ? Math.min(totalResults, progress.cardIndex + 1)
      : 0;

  return (
    <div className="chat-turn">
      <div className="chat-message user">{turn.query}</div>
      <div className="chat-message assistant">
        <strong className="assistant-name">Core</strong>
        {turn.state === "loading" && (
          <p className="search-loading">Searching your workspace…</p>
        )}

        {turn.state === "error" && turn.error && (
          <div className="error-box" role="alert">
            <div className="error-box-header">
              <span className="error-code">{turn.error.code}</span>
            </div>
            <p className="error-message">{turn.error.message}</p>
          </div>
        )}

        {turn.state === "done" && totalResults === 0 && (
          <div className="search-empty">
            <p className="search-empty-title">No matching files</p>
            <p className="search-empty-hint">
              Try different keywords or verify your indexed files in Virtual directories.
            </p>
          </div>
        )}

        {turn.state === "done" && totalResults > 0 && (
          <>
            <p className="search-summary">
              {isStreaming
                ? `Showing ${visibleCount} of ${totalResults} matching ${
                    totalResults === 1 ? "passage" : "passages"
                  }…`
                : `${totalResults} ${
                    totalResults === 1 ? "matching passage" : "matching passages"
                  }`}
            </p>
            <ol className="search-results">
              {turn.results.slice(0, visibleCount).map((result, index) => {
                const location = getLocationLabel(result.chunk);
                const isActiveCard = isStreaming && index === progress.cardIndex;
                const displayText = isActiveCard
                  ? (tokenizedResults[index] ?? [])
                      .slice(0, progress.tokenCount)
                      .join("")
                  : result.chunk.text;

                return (
                  <li
                    key={`${result.file_id}-${result.chunk.id}`}
                    className="result-card"
                  >
                    <div className="result-header">
                      <div className="result-source">
                        <span className="result-filename" title={result.path}>
                          {result.name}
                        </span>
                        {location && (
                          <span className="result-location">{location}</span>
                        )}
                      </div>
                      <span
                        className="result-score"
                        title={`Similarity score: ${result.score}`}
                      >
                        Score {formatScore(result.score)}
                      </span>
                    </div>
                    <p className="result-passage">
                      {displayText}
                      {isActiveCard && (
                        <span className="stream-cursor" aria-hidden="true" />
                      )}
                    </p>
                  </li>
                );
              })}
            </ol>
          </>
        )}

        {turn.state === "done" && !isStreaming && turn.warnings.length > 0 && (
          <div className="search-warnings" role="note">
            {turn.warnings.map((warning, index) => (
              <p key={index}>{warning}</p>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
