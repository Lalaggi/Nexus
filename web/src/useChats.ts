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

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from 'react';
import { api, type FileTarget } from './api';
import { fetchChatPage } from './useChatHistory';
import { resolvePendingQuestions, type BeginStream } from './streamHelpers';
import type { SelectedModel } from './useAvailableModels';
import type {
  CatalogModel,
  Chat,
  ChatPage,
  FileItem,
  PendingQuestions,
  SettingsSnapshot,
  TaskItem,
} from './types';

interface UseChatsDeps {
  streaming: boolean;
  notify: (message: string) => void;
  resetHistory: (page?: ChatPage) => void;
  setTasks: Dispatch<SetStateAction<TaskItem[]>>;
  setGoal: Dispatch<SetStateAction<string>>;
  setPendingQuestions: Dispatch<SetStateAction<PendingQuestions | null>>;
  availableModels: Array<{ id: string; name: string; provider: string; model_id: string }>;
  defaultUsable: CatalogModel | undefined;
  settings: SettingsSnapshot | null;
  toSelectedModel: (
    m: { provider: string; model_id: string; name: string } | undefined | null
  ) => SelectedModel | null;
  evaluateStaleModelNotice: (chat: Chat | null, settings: SettingsSnapshot | null) => string | null;
  setSelectedModel: Dispatch<SetStateAction<SelectedModel | null>>;
  setStaleModelNotice: Dispatch<SetStateAction<string | null>>;
  setPreview: Dispatch<SetStateAction<FileTarget | null>>;
  setFiles: Dispatch<SetStateAction<FileItem[]>>;
  setSidebarOpen: Dispatch<SetStateAction<boolean>>;
  beginStreamRef: RefObject<BeginStream | null>;
}

export default function useChats(deps: UseChatsDeps) {
  const {
    streaming,
    notify,
    resetHistory,
    setTasks,
    setGoal,
    setPendingQuestions,
    availableModels,
    defaultUsable,
    settings,
    toSelectedModel,
    evaluateStaleModelNotice,
    setSelectedModel,
    setStaleModelNotice,
    setPreview,
    setFiles,
    setSidebarOpen,
    beginStreamRef,
  } = deps;
  const [chats, setChats] = useState<Chat[]>([]);
  const [activeChat, setActiveChat] = useState<Chat | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const chatLoadRef = useRef(0);
  const loadChatRef = useRef<(id: string) => Promise<void>>(async () => {});

  const refreshChats = useCallback(async () => {
    try {
      const list = await api<Chat[]>('/api/chats');
      setChats(list);
      setActiveChat((previous) =>
        previous ? (list.find((chat) => chat.id === previous.id) ?? previous) : previous
      );
    } catch {
      /* a stale list is harmless */
    }
  }, []);

  const createChat = async (
    model: string | undefined,
    provider: string | undefined
  ): Promise<Chat> => {
    const chat = await api<Chat>('/api/chats', {
      method: 'POST',
      body: JSON.stringify({ title: 'New chat', model, provider }),
    });
    setActiveChat(chat);
    activeIdRef.current = chat.id;
    setChats((previous) => [chat, ...previous]);
    window.history.pushState({}, '', `?c=${chat.id}`);
    return chat;
  };

  const deleteChat = async (id: string, resetActiveChat: () => void) => {
    const chat = chats.find((item) => item.id === id);
    if (!window.confirm(`Delete "${chat?.title || 'this chat'}"?`)) return;
    try {
      await api(`/api/chats/${id}`, { method: 'DELETE' });
      setChats((previous) => previous.filter((item) => item.id !== id));
      if (activeIdRef.current === id) resetActiveChat();
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not delete that chat.');
    }
  };

  const loadChat = useCallback(
    async (id: string) => {
      if (streaming) {
        notify('Stop the current response before switching chats.');
        return;
      }
      const request = ++chatLoadRef.current;
      try {
        const data = await fetchChatPage(id);
        if (request !== chatLoadRef.current) return;
        setActiveChat(data.chat);
        activeIdRef.current = data.chat.id;
        resetHistory(data);
        setTasks(data.tasks);
        setGoal(data.chat.goal || '');
        setPendingQuestions(resolvePendingQuestions(data.pending_questions, data.messages));
        const chatModel = data.chat.model
          ? availableModels.find(
              (m) =>
                m.model_id === data.chat.model &&
                (!data.chat.provider || m.provider === data.chat.provider)
            )
          : undefined;
        setSelectedModel(chatModel ?? toSelectedModel(defaultUsable));
        setStaleModelNotice(evaluateStaleModelNotice(data.chat, settings));
        setPreview(null);
        setFiles([]);
        window.history.pushState({}, '', `?c=${data.chat.id}`);
        if (window.innerWidth < 900) setSidebarOpen(false);
        // Reopen the stream for a turn that is still running on the backend
        // (for example after the Android WebView was frozen and recreated).
        if (data.active_run) {
          const run = beginStreamRef.current?.(id, data.active_run.message_id, {
            serverId: data.active_run.message_id,
          });
          run?.connectResume(0);
        }
      } catch (error) {
        if (request === chatLoadRef.current) {
          notify(error instanceof Error ? error.message : 'Could not open that chat.');
        }
      }
    },
    [availableModels, defaultUsable, evaluateStaleModelNotice, notify, resetHistory, settings, streaming, toSelectedModel]
  );
  loadChatRef.current = loadChat;

  useEffect(() => {
    const onPop = () => {
      const id = new URLSearchParams(window.location.search).get('c');
      if (id) void loadChatRef.current(id);
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  // Re-evaluate the stale-model notice whenever the catalog (settings) or the
  // active chat changes, so a model disabled mid-session updates the notice.
  useEffect(() => {
    setStaleModelNotice(evaluateStaleModelNotice(activeChat, settings));
  }, [activeChat, settings, evaluateStaleModelNotice]);

  return {
    chats,
    setChats,
    activeChat,
    setActiveChat,
    activeIdRef,
    chatLoadRef,
    loadChatRef,
    refreshChats,
    loadChat,
    deleteChat,
    createChat,
  };
}
