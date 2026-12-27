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

import type { Message, PendingQuestions, QuestionAnswer, StreamEvent } from './types';

// Reconnect backoff for a stream that dropped while the app was frozen. The
// backend run keeps going, so this only controls how quickly the UI catches up.
export const RECONNECT_DELAYS = [800, 1600, 3000, 6000, 10000];

export interface StreamRun {
  chatId: string;
  /** Message id currently rendered in the thread (may be a local placeholder). */
  targetId: string;
  /** Server assistant message id, learned from `meta`, `snapshot`, or a reload. */
  serverId: string;
  userLocalId?: string;
  seq: number;
  finished: boolean;
  stopping: boolean;
  reconnectAttempt: number;
  /** Number of consecutive replay 404s (a pruned or restarted run). */
  replayMisses: number;
  /** The registry no longer has this run; treat the persisted tail as final. */
  replayMissing: boolean;
  controller: AbortController | null;
  pending: { text: string; reasoning: string };
  frame: number | null;
  flush: () => void;
  handleEvent: (event: StreamEvent) => void;
  finish: () => void;
  connectPost: (path: string, method: 'POST', body: Record<string, unknown> | undefined) => void;
  connectResume: (after: number) => void;
}

export interface BeginStreamOptions {
  userLocalId?: string;
  serverId?: string;
  /** Keep the existing text on `meta` (used when continuing a reply). */
  preserveOnMeta?: boolean;
}

export type BeginStream = (
  chatId: string,
  targetId: string,
  options?: BeginStreamOptions
) => StreamRun;

/** Map backend run statuses onto the status stored on a message row. */
export function messageStatus(raw: unknown, fallback: Message['status']): Message['status'] {
  const value = String(raw ?? '');
  if (value === 'running' || value === 'streaming') return 'streaming';
  if (value === 'done' || value === 'cancelled' || value === 'complete') return 'complete';
  if (value === 'error' || value === 'interrupted' || value === 'awaiting_user') return value;
  return fallback;
}

/** Pending set from a page payload, falling back to the loaded messages. */
export function resolvePendingQuestions(
  pagePending: PendingQuestions | null | undefined,
  messages: Message[]
): PendingQuestions | null {
  if (pagePending) return pagePending;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const set = messages[index].questions;
    if (set?.status === 'pending') {
      return {
        id: set.id,
        set_id: set.id,
        message_id: messages[index].id,
        node_id: messages[index].node_id || messages[index].active_version_id,
        status: 'pending',
        questions: set.questions,
      };
    }
  }
  return null;
}

/** Optimistic rendering of an answer, mirroring the backend's formatting. */
export function formatOptimisticAnswers(
  questions: PendingQuestions['questions'],
  answers: QuestionAnswer[]
): string {
  const byId = new Map(answers.map((answer) => [answer.question_id, answer]));
  return questions
    .map((question) => {
      const answer = byId.get(question.id);
      const parts = [...(answer?.selected_labels ?? [])];
      if (answer?.free_text) parts.push(answer.free_text);
      return `Q: ${question.question}\nA: ${parts.join('; ') || '(no answer)'}`;
    })
    .join('\n\n');
}

/** Merge a freshly fetched chat tail with optimistic and partially streamed rows. */
export function mergeServerTail(
  previous: Message[],
  server: Message[],
  targetId: string,
  serverId: string,
  userLocalId?: string,
  activeId?: string
): Message[] {
  const firstSeq = server.find((message) => typeof message.seq === 'number')?.seq;
  const keep =
    typeof firstSeq === 'number'
      ? previous.filter(
          (message) => typeof message.seq === 'number' && message.seq < firstSeq
        )
      : [];
  const localTarget = previous.find(
    (message) => message.id === targetId || message.id === serverId
  );
  const localUser = userLocalId
    ? previous.find((message) => message.id === userLocalId)
    : undefined;
  const fallbackId = targetId.startsWith('local-')
    ? [...server].reverse().find((message) => message.role === 'assistant')?.id
    : undefined;
  const merged = server.map((message) => {
    if (
      message.role === 'assistant' &&
      (message.id === serverId ||
        message.id === targetId ||
        message.id === activeId ||
        message.id === fallbackId)
    ) {
      if (!localTarget) return message;
      // Progress is saved every couple of seconds. Keep the richer local copy
      // when it is ahead; replayed events fill any remaining gap.
      return {
        ...message,
        content:
          localTarget.content.length >= (message.content?.length ?? 0)
            ? localTarget.content
            : message.content,
        reasoning:
          localTarget.reasoning.length >= (message.reasoning?.length ?? 0)
            ? localTarget.reasoning
            : message.reasoning,
        tool_events:
          (localTarget.tool_events?.length ?? 0) > (message.tool_events?.length ?? 0)
            ? localTarget.tool_events
            : message.tool_events,
      };
    }
    if (message.role === 'user' && localUser && message.content === localUser.content) {
      return {
        ...message,
        attachments: localUser.attachments?.length ? localUser.attachments : message.attachments,
      };
    }
    return message;
  });
  const missingUser =
    localUser &&
    !keep.some((message) => message.id === localUser.id) &&
    !server.some((message) => message.role === 'user' && message.content === localUser.content);
  return [...keep, ...merged, ...(missingUser ? [localUser] : [])];
}
