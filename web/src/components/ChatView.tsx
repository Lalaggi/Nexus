/*
 * Copyright (C) 2026 Ellie Wells <elilovescomputers@gmail.com>
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { ArrowDown } from 'lucide-react';
import type { Message, PendingQuestions, QuestionAnswer } from '../types';
import type { FileTarget } from '../api';
import type { HistoryStatus } from '../useChatHistory';
import MessageView from './MessageView';

const LOAD_OLDER_DISTANCE = 320;
const BOTTOM_THRESHOLD = 4;

function ChatView({
  messages,
  streaming,
  reconnecting,
  streamingMessageId,
  historyBefore,
  historyStatus,
  onLoadOlder,
  onRegenerate,
  onEditResend,
  onOpenFile,
  onSwitchBranch,
  onContinue,
  pendingQuestions,
  questionSubmitting,
  onAnswerQuestions,
  onDiscardQuestions,
  onCloseBranchSwitchers,
}: {
  messages: Message[];
  streaming: boolean;
  reconnecting?: boolean;
  streamingMessageId: string | null;
  historyBefore: string | null;
  historyStatus: HistoryStatus;
  onLoadOlder: () => void;
  onRegenerate: () => void;
  onEditResend: (message: Message, content: string, attachments: Message['attachments']) => void;
  onOpenFile: (file: FileTarget) => void;
  /** Called with the flip direction and the sibling node id to jump to. */
  onSwitchBranch: (direction: 'next' | 'prev', nodeId: string) => void;
  onContinue?: (messageId: string) => void;
  /** The chat's active pending question set (null when none). */
  pendingQuestions?: PendingQuestions | null;
  questionSubmitting?: boolean;
  onAnswerQuestions?: (answers: QuestionAnswer[]) => void | Promise<void>;
  onDiscardQuestions?: () => void | Promise<void>;
  onCloseBranchSwitchers?: (close: () => void) => () => void;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const followingRef = useRef(true);
  const [detached, setDetached] = useState(false);
  const [nearHistoryStart, setNearHistoryStart] = useState(false);

  const getItemKey = useCallback((index: number) => messages[index].id, [messages]);
  const virtualizer = useVirtualizer({
    count: messages.length,
    getScrollElement: () => viewportRef.current,
    getItemKey,
    estimateSize: (index) => (messages[index].role === 'user' ? 95 : 220),
    overscan: 4,
    paddingStart: 26,
    paddingEnd: 40,
    // Preserve the visible message on prepends and stay at the end when the
    // latest reply grows (streaming tokens, tool details, or late-loading media).
    anchorTo: 'end',
    followOnAppend: true,
    scrollEndThreshold: BOTTOM_THRESHOLD,
    initialOffset: (list) => Math.max(0, list.getTotalSize() - (list.scrollRect?.height ?? 0)),
    directDomUpdates: true,
    directDomUpdatesMode: 'position',
  });

  const updateScrollState = useCallback(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    followingRef.current =
      viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop <= BOTTOM_THRESHOLD;
    setDetached(!followingRef.current);
    setNearHistoryStart(viewport.scrollTop <= LOAD_OLDER_DISTANCE);
  }, []);

  // A new ChatView is mounted for each conversation. Starting at the end also
  // reconciles the initial estimate with any rows that have already measured.
  useLayoutEffect(() => {
    virtualizer.scrollToEnd();
    updateScrollState();
  }, [virtualizer, updateScrollState]);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || typeof ResizeObserver === 'undefined') return;
    let height = viewport.clientHeight;
    const observer = new ResizeObserver(() => {
      if (height !== viewport.clientHeight && followingRef.current) virtualizer.scrollToEnd();
      height = viewport.clientHeight;
      updateScrollState();
    });
    observer.observe(viewport);
    return () => observer.disconnect();
  }, [virtualizer, updateScrollState]);

  const loadOlderNearStart = useCallback(() => {
    // A prepend can move scrollTop before the browser emits a scroll event.
    // Check the live position before requesting another page.
    const viewport = viewportRef.current;
    if (
      historyBefore &&
      historyStatus === 'idle' &&
      viewport &&
      viewport.scrollTop <= LOAD_OLDER_DISTANCE
    ) {
      onLoadOlder();
    }
  }, [historyBefore, historyStatus, onLoadOlder]);

  useEffect(() => {
    if (nearHistoryStart) loadOlderNearStart();
  }, [nearHistoryStart, loadOlderNearStart]);

  // Tracks the direction of a version switch so the chat-thread can slide
  // sideways like turning a page. Cleared after the animation plays.
  const [versionFlip, setVersionFlip] = useState<'next' | 'prev' | null>(null);
  const flipTimer = useRef<number | undefined>(undefined);

  // The loaded transcript is always exactly one active branch path, so no
  // per-message filtering is needed. Track only the last user message (for
  // the scroll-to-new-turn effect).
  const lastUserId = useMemo(() => {
    let lastUserId: string | undefined;
    for (const message of messages) {
      if (message.role === 'user') lastUserId = message.id;
    }
    return lastUserId;
  }, [messages]);

  const handleSwitchBranch = useCallback(
    (direction: 'next' | 'prev', nodeId: string) => {
      setVersionFlip(direction);
      window.clearTimeout(flipTimer.current);
      flipTimer.current = window.setTimeout(() => setVersionFlip(null), 260);
      onSwitchBranch(direction, nodeId);
    },
    [onSwitchBranch]
  );
  useEffect(() => () => window.clearTimeout(flipTimer.current), []);

  useLayoutEffect(() => {
    // Reveal a newly sent turn even from older history. The server's later
    // replacement of the optimistic message should not trigger a second jump.
    if (lastUserId?.startsWith('local-u-')) virtualizer.scrollToEnd();
  }, [lastUserId, virtualizer]);

  return (
    <div className="chat-area">
      <div
        className="chat-scroll"
        ref={viewportRef}
        role="region"
        aria-label="Conversation"
        tabIndex={0}
        onScroll={() => {
          updateScrollState();
          loadOlderNearStart();
        }}
      >
        <div
          className="chat-thread"
          ref={virtualizer.containerRef}
          data-flip={versionFlip ?? undefined}
        >
          {historyBefore && (
            <div className="chat-history">
              {historyStatus === 'loading' ? (
                <span role="status">Loading older messages…</span>
              ) : (
                <button type="button" onClick={onLoadOlder} tabIndex={nearHistoryStart ? 0 : -1}>
                  {historyStatus === 'error'
                    ? 'Retry loading older messages'
                    : 'Load older messages'}
                </button>
              )}
            </div>
          )}
          {virtualizer.getVirtualItems().map(({ index, key }) => {
            const message = messages[index];
            const isLast = index === messages.length - 1;
            return (
              <div
                key={key}
                ref={virtualizer.measureElement}
                data-index={index}
                className="chat-message"
                data-new={message.id.startsWith('local-') || undefined}
              >
                <MessageView
                  message={message}
                  streaming={streaming && message.id === streamingMessageId}
                  reconnecting={reconnecting && message.id === streamingMessageId}
                  isLast={isLast}
                  busy={streaming}
                  onRegenerate={isLast ? onRegenerate : undefined}
                  onEditResend={message.role === 'user' ? onEditResend : undefined}
                  onOpenFile={onOpenFile}
                  onSwitchBranch={handleSwitchBranch}
                  onContinue={
                    message.truncated || message.status === 'interrupted'
                      ? onContinue
                      : undefined
                  }
                  pendingQuestions={pendingQuestions}
                  questionSubmitting={questionSubmitting}
                  onAnswerQuestions={onAnswerQuestions}
                  onDiscardQuestions={onDiscardQuestions}
                  onCloseBranchSwitchers={onCloseBranchSwitchers}
                />
              </div>
            );
          })}
        </div>
      </div>
      {detached && (
        <button
          type="button"
          className="scroll-down"
          onClick={() => virtualizer.scrollToEnd()}
          aria-label="Scroll to latest"
          title="Scroll to latest"
        >
          <ArrowDown size={16} />
          <span>Jump to latest</span>
        </button>
      )}
    </div>
  );
}

// Memoised: the draft lives in App, so App re-renders per keystroke. With
// stable callbacks from App (see latestActionsRef in App.tsx) and stable
// message objects, the whole thread bails out of those renders instead of
// re-rendering every mounted MessageView. Internal state (scroll following,
// virtualizer) still updates normally — memo only gates parent-driven props.
export default memo(ChatView);
