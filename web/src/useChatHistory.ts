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

import { useCallback, useRef, useState } from 'react';
import { api } from './api';
import type { ChatPage, Message } from './types';

const PAGE_SIZE = 24;

export function fetchChatPage(chatId: string, before?: string) {
  const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
  if (before) query.set('before', before);
  return api<ChatPage>(`/api/chats/${chatId}?${query}`);
}

function visibleMessages(page: ChatPage): Message[] {
  return page.messages.filter(
    (message) =>
      message.role === 'user' ||
      message.content ||
      message.tool_events?.length ||
      message.status === 'streaming' ||
      message.status === 'interrupted' ||
      message.status === 'awaiting_user' ||
      Boolean(message.questions) ||
      message.status === 'error'
  );
}

export type HistoryStatus = 'idle' | 'loading' | 'error';

interface HistorySession {
  chatId: string;
  before: string | null;
  loading: boolean;
}

export default function useChatHistory() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [historyBefore, setHistoryBefore] = useState<string | null>(null);
  const [historyStatus, setHistoryStatus] = useState<HistoryStatus>('idle');
  const sessionRef = useRef<HistorySession | null>(null);

  const resetHistory = useCallback((page?: ChatPage) => {
    const before = page?.next_before ?? null;
    sessionRef.current = page ? { chatId: page.chat.id, before, loading: false } : null;
    setHistoryBefore(before);
    setHistoryStatus('idle');
    setMessages(page ? visibleMessages(page) : []);
  }, []);

  const loadOlder = useCallback(async () => {
    const session = sessionRef.current;
    if (!session?.before || session.loading) return;
    session.loading = true;
    setHistoryStatus('loading');
    try {
      const page = await fetchChatPage(session.chatId, session.before);
      if (sessionRef.current !== session) return;
      const older = visibleMessages(page);
      // The cursor is exclusive. Prepend to the latest state so a concurrent
      // stream or message action keeps all the changes it has made.
      if (older.length) setMessages((current) => [...older, ...current]);
      session.before = page.next_before ?? null;
      setHistoryBefore(session.before);
      setHistoryStatus('idle');
    } catch {
      if (sessionRef.current === session) setHistoryStatus('error');
    } finally {
      session.loading = false;
    }
  }, []);

  return { messages, setMessages, historyBefore, historyStatus, resetHistory, loadOlder };
}
