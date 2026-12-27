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
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from 'react';
import { App as NativeApp } from '@capacitor/app';
import { ApiError, stopChatRun, streamRequest } from './api';
import { fetchChatPage } from './useChatHistory';
import { IS_NATIVE } from './server';
import {
  RECONNECT_DELAYS,
  mergeServerTail,
  messageStatus,
  resolvePendingQuestions,
  type BeginStream,
  type StreamRun,
} from './streamHelpers';
import type {
  Chat,
  Message,
  PendingQuestions,
  QuestionSet,
  StreamEvent,
  TaskItem,
} from './types';

type Boot = 'loading' | 'login' | 'ready' | 'error';

interface UseStreamDeps {
  setMessages: Dispatch<SetStateAction<Message[]>>;
  setActiveChat: Dispatch<SetStateAction<Chat | null>>;
  setChats: Dispatch<SetStateAction<Chat[]>>;
  setTasks: Dispatch<SetStateAction<TaskItem[]>>;
  setGoal: Dispatch<SetStateAction<string>>;
  setPendingQuestions: Dispatch<SetStateAction<PendingQuestions | null>>;
  notify: (message: string) => void;
  setBoot: Dispatch<SetStateAction<Boot>>;
  refreshChats: () => Promise<void>;
  setStreaming: Dispatch<SetStateAction<boolean>>;
  setReconnecting: Dispatch<SetStateAction<boolean>>;
  chatLoadRef: RefObject<number>;
  activeIdRef: RefObject<string | null>;
  beginStreamRef: RefObject<BeginStream | null>;
}

export default function useStream(deps: UseStreamDeps) {
  const {
    setMessages,
    setActiveChat,
    setChats,
    setTasks,
    setGoal,
    setPendingQuestions,
    notify,
    setBoot,
    refreshChats,
    setStreaming,
    setReconnecting,
    chatLoadRef,
    activeIdRef,
    beginStreamRef,
  } = deps;
  const abortRef = useRef<AbortController | null>(null);
  const streamingIdRef = useRef<string | null>(null);
  const streamRunRef = useRef<StreamRun | null>(null);
  const reconnectStreamRef = useRef<() => Promise<void>>(async () => {});
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectInFlightRef = useRef(false);

  const clearReconnectTimer = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const finalizeStream = useCallback(
    (run: StreamRun) => {
      run.finished = true;
      if (run.frame !== null) {
        window.cancelAnimationFrame(run.frame);
        run.frame = null;
      }
      run.pending.text = '';
      run.pending.reasoning = '';
      if (streamRunRef.current === run) streamRunRef.current = null;
      if (streamingIdRef.current === run.targetId) streamingIdRef.current = null;
      clearReconnectTimer();
      setReconnecting(false);
      setStreaming(false);
      void refreshChats();
    },
    [clearReconnectTimer, refreshChats]
  );

  const failStream = useCallback(
    (run: StreamRun, text: string) => {
      if (run.finished) return;
      if (run.frame !== null) {
        window.cancelAnimationFrame(run.frame);
        run.frame = null;
      }
      // Keep whatever streamed before the failure, then replace the spinner
      // with the server's error instead of pretending the run is still alive.
      run.flush();
      run.pending.text = '';
      run.pending.reasoning = '';
      const targetId = run.targetId;
      setMessages((previous) => {
        let found = false;
        const next = previous.map((message) => {
          if (message.id !== targetId) return message;
          found = true;
          return { ...message, error: text, status: 'error' as const, retry: undefined };
        });
        if (!found) {
          next.push({
            id: targetId,
            role: 'assistant',
            content: '',
            reasoning: '',
            tool_events: [],
            attachments: [],
            created_at: new Date().toISOString(),
            status: 'error' as const,
            error: text,
          });
        }
        return next;
      });
      notify(text);
      finalizeStream(run);
    },
    [finalizeStream, notify, setMessages]
  );

  const scheduleReconnect = useCallback(() => {
    const run = streamRunRef.current;
    if (!run || run.finished || reconnectTimerRef.current !== null) return;
    const delay = RECONNECT_DELAYS[Math.min(run.reconnectAttempt, RECONNECT_DELAYS.length - 1)];
    run.reconnectAttempt += 1;
    setReconnecting(true);
    reconnectTimerRef.current = window.setTimeout(() => {
      reconnectTimerRef.current = null;
      void reconnectStreamRef.current();
    }, delay);
  }, []);

  const beginStream: BeginStream = (chatId, targetId, options) => {
    const run: StreamRun = {
      chatId,
      targetId,
      serverId: options?.serverId ?? targetId,
      userLocalId: options?.userLocalId,
      seq: 0,
      finished: false,
      stopping: false,
      reconnectAttempt: 0,
      replayMisses: 0,
      replayMissing: false,
      controller: null,
      pending: { text: '', reasoning: '' },
      frame: null,
      flush: () => {},
      handleEvent: () => {},
      finish: () => {},
      connectPost: () => {},
      connectResume: () => {},
    };
    streamRunRef.current = run;
    streamingIdRef.current = targetId;
    setStreaming(true);
    setReconnecting(false);
    clearReconnectTimer();

    const scheduleFlush = () => {
      if (run.frame === null) {
        run.frame = window.requestAnimationFrame(() => {
          run.frame = null;
          run.flush();
        });
      }
    };

    run.flush = () => {
      if (!run.pending.text && !run.pending.reasoning) return;
      const text = run.pending.text;
      const reasoning = run.pending.reasoning;
      run.pending.text = '';
      run.pending.reasoning = '';
      // React runs functional updaters later; capture the id now so a later
      // `meta` rename cannot make this update miss the row.
      const targetId = run.targetId;
      setMessages((previous) =>
        previous.map((message) =>
          message.id === targetId
            ? {
                ...message,
                content: (message.content ?? '') + text,
                reasoning: (message.reasoning ?? '') + reasoning,
                status: 'streaming',
                retry: undefined,
              }
            : message
        )
      );
    };

    run.finish = () => finalizeStream(run);

    run.handleEvent = (event: StreamEvent) => {
      run.reconnectAttempt = 0;
      run.replayMisses = 0;
      run.replayMissing = false;
      if (typeof event.seq === 'number') run.seq = event.seq;
      switch (event.type) {
        case 'user_message': {
          const message = event.message as Message;
          if (run.userLocalId) {
            const localId = run.userLocalId;
            setMessages((previous) =>
              previous.map((item) => (item.id === localId ? message : item))
            );
            run.userLocalId = undefined;
          }
          const chat = event.chat as Chat | undefined;
          if (chat) {
            setActiveChat(chat);
            setChats((previous) =>
              previous.map((item) => (item.id === chat.id ? { ...item, ...chat } : item))
            );
          }
          break;
        }
        case 'edit_message': {
          // Server confirmation of an edit-resend: the edited user node is
          // now on the active branch. The optimistic rewrite already
          // truncated the path; merge the authoritative entry in place.
          const edited = event.message as Message | undefined;
          if (edited?.id) {
            setMessages((previous) =>
              previous.map((item) => (item.id === edited.id ? { ...item, ...edited } : item))
            );
          }
          break;
        }
        case 'meta': {
          const targetId = run.targetId;
          const messageId = String(event.message_id ?? targetId);
          const versionId = String(event.node_id ?? event.version_id ?? '');
          const siblings = (event.siblings ?? event.versions) as Message['siblings'];
          const clearContent = !options?.preserveOnMeta;
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    id: messageId,
                    status: 'streaming',
                    ...(clearContent ? { content: '', reasoning: '', tool_events: [] } : {}),
                    ...(versionId
                      ? { active_version_id: versionId, node_id: versionId }
                      : {}),
                    ...(event.parent_version_id
                      ? { parent_version_id: String(event.parent_version_id) }
                      : {}),
                    ...(siblings ? { siblings } : {}),
                  }
                : message
            )
          );
          run.targetId = messageId;
          run.serverId = messageId;
          streamingIdRef.current = messageId;
          break;
        }
        case 'snapshot': {
          const targetId = run.targetId;
          const messageId = String(event.message_id ?? run.serverId ?? targetId);
          const content = String(event.content ?? '');
          const reasoning = String(event.reasoning ?? '');
          const toolEvents = (event.tool_events as Message['tool_events']) ?? [];
          const status = messageStatus(event.status, 'streaming');
          const versionId = String(event.node_id ?? event.version_id ?? '');
          const siblings = (event.siblings ?? event.versions) as Message['siblings'];
          const questionSet = event.questions as QuestionSet | undefined;
          setMessages((previous) => {
            let found = false;
            const next = previous.map((message) => {
              if (message.id !== targetId && message.id !== messageId) return message;
              found = true;
              return {
                ...message,
                id: messageId,
                content,
                reasoning,
                tool_events: toolEvents,
                duration_ms: Number(event.duration_ms ?? message.duration_ms ?? 0) || undefined,
                status,
                ...(versionId
                  ? { active_version_id: versionId, node_id: versionId }
                  : {}),
                ...(event.parent_version_id
                  ? { parent_version_id: String(event.parent_version_id) }
                  : {}),
                ...(siblings ? { siblings } : {}),
                ...(questionSet ? { questions: questionSet } : {}),
              };
            });
            if (!found) {
              next.push({
                id: messageId,
                role: 'assistant',
                content,
                reasoning,
                tool_events: toolEvents,
                attachments: [],
                created_at: new Date().toISOString(),
                duration_ms: Number(event.duration_ms ?? 0) || undefined,
                status,
                active_version_id: versionId || undefined,
                node_id: versionId || undefined,
                parent_version_id: event.parent_version_id
                  ? String(event.parent_version_id)
                  : undefined,
                siblings,
                ...(questionSet ? { questions: questionSet } : {}),
              });
            }
            return next;
          });
          if (questionSet?.status === 'pending') {
            setPendingQuestions({
              id: questionSet.id,
              set_id: questionSet.id,
              message_id: messageId,
              node_id: versionId || undefined,
              status: 'pending',
              questions: questionSet.questions,
            });
          }
          run.targetId = messageId;
          run.serverId = messageId;
          streamingIdRef.current = messageId;
          break;
        }
        case 'title': {
          const newTitle = String(event.title ?? '');
          const id = String(event.chat_id ?? '');
          if (newTitle && id) {
            setActiveChat((previous) => (previous ? { ...previous, title: newTitle } : previous));
            setChats((previous) =>
              previous.map((item) => (item.id === id ? { ...item, title: newTitle } : item))
            );
          }
          break;
        }
        case 'delta': {
          run.pending.text += String(event.text ?? '');
          scheduleFlush();
          break;
        }
        case 'reasoning': {
          run.pending.reasoning += String(event.text ?? '');
          scheduleFlush();
          break;
        }
        case 'retry': {
          run.flush();
          const targetId = run.targetId;
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    retry: {
                      attempt: Number(event.attempt ?? 0) || 1,
                      max_attempts: Number(event.max_attempts ?? 0) || 1,
                      delay_ms: Number(event.delay_ms ?? 0) || 0,
                      message: String(event.message ?? ''),
                    },
                  }
                : message
            )
          );
          break;
        }
        case 'tool_call': {
          run.flush();
          const targetId = run.targetId;
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    tool_events: [
                      ...(message.tool_events ?? []),
                      {
                        id: String(event.id ?? ''),
                        name: String(event.name ?? 'tool'),
                        args: (event.args as Record<string, unknown>) ?? {},
                        status: 'running',
                      },
                    ],
                  }
                : message
            )
          );
          break;
        }
        case 'tool_result': {
          const targetId = run.targetId;
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    tool_events: (message.tool_events ?? []).map((tool) =>
                      tool.id === String(event.id ?? '')
                        ? {
                            ...tool,
                            status: 'done',
                            ok: Boolean(event.ok),
                            summary: String(event.summary ?? ''),
                            duration: Number(event.duration ?? 0) || undefined,
                            data: event.data as typeof tool.data,
                          }
                        : tool
                    ),
                  }
                : message
            )
          );
          break;
        }
        case 'question': {
          // An ask_questions call paused the turn: pin the set on the reply
          // being streamed and lift it to App state so the composer locks
          // until the card is answered or dismissed. The following `done`
          // (status `awaiting_user`) confirms the same set.
          run.flush();
          const setId = String(event.set_id ?? '');
          const qlist = (event.questions as PendingQuestions['questions']) ?? [];
          const targetId = run.targetId;
          setPendingQuestions({
            id: setId,
            set_id: setId,
            message_id: targetId,
            status: 'pending',
            questions: qlist,
          });
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    status: 'awaiting_user' as const,
                    questions: { id: setId, status: 'pending' as const, questions: qlist },
                  }
                : message
            )
          );
          break;
        }
        case 'tasks': {
          setTasks((event.tasks as TaskItem[]) ?? []);
          setGoal(String(event.goal ?? ''));
          break;
        }
        case 'error': {
          const text = String(event.message ?? 'Something went wrong.');
          notify(text);
          const targetId = run.targetId;
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? { ...message, error: text, status: 'error', retry: undefined }
                : message
            )
          );
          break;
        }
        case 'done': {
          if (run.frame !== null) {
            window.cancelAnimationFrame(run.frame);
            run.frame = null;
          }
          run.pending.text = '';
          run.pending.reasoning = '';
          const finalContent = String(event.content ?? '');
          const finalReasoning = String(event.reasoning ?? '');
          const finalTools = (event.tool_events as Message['tool_events']) ?? [];
          const cancelled = Boolean(event.cancelled);
          const status = messageStatus(event.status, 'complete');
          const targetId = run.targetId;
          const serverId = run.serverId;
          const versionId = String(event.node_id ?? event.version_id ?? '');
          const siblings = (event.siblings ?? event.versions) as Message['siblings'];
          const questionSet = event.questions as QuestionSet | undefined;
          const awaiting =
            Boolean(event.awaiting_user) || questionSet?.status === 'pending';
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    id: serverId || message.id,
                    content:
                      finalContent ||
                      message.content ||
                      (cancelled ? '_Stopped._' : '_No response._'),
                    reasoning: finalReasoning || message.reasoning,
                    tool_events: finalTools.length ? finalTools : message.tool_events,
                    duration_ms: Number(event.duration_ms ?? message.duration_ms ?? 0) || undefined,
                    status,
                    error: status === 'error' ? message.error : undefined,
                    retry: undefined,
                    ...(siblings ? { siblings } : {}),
                    ...(event.parent_version_id
                      ? { parent_version_id: String(event.parent_version_id) }
                      : {}),
                    ...(versionId
                      ? { active_version_id: versionId, node_id: versionId }
                      : {}),
                    ...(questionSet ? { questions: questionSet } : {}),
                  }
                : message
            )
          );
          if (awaiting && questionSet) {
            setPendingQuestions({
              id: questionSet.id,
              set_id: questionSet.id,
              message_id: serverId || targetId,
              node_id: versionId || undefined,
              status: 'pending',
              questions: questionSet.questions,
            });
          } else if (questionSet?.status === 'answered') {
            setPendingQuestions(null);
          }
          run.finish();
          break;
        }
        default:
          break;
      }
    };

    const listen = (url: string, init: RequestInit) => {
      run.controller?.abort();
      const controller = new AbortController();
      run.controller = controller;
      abortRef.current = controller;
      void streamRequest(url, init, run.handleEvent, controller.signal)
        .then(() => {
          if (!run.finished) scheduleReconnect();
        })
        .catch((error) => {
          if (error instanceof DOMException && error.name === 'AbortError') return;
          if (error instanceof ApiError && error.status === 401) {
            setBoot('login');
            return;
          }
          if (error instanceof ApiError && error.status === 404 && !run.finished) {
            // The registry pruned or lost the run (for example after a server
            // restart). Refetch the tail; a second miss finalises from the
            // persisted message instead of retrying forever.
            run.replayMisses += 1;
            if (run.replayMisses >= 2) run.replayMissing = true;
            void reconnectStreamRef.current();
            return;
          }
          if (error instanceof ApiError) {
            if (error.status === 409) {
              // Another run already owns this chat; attach to it rather than
              // reporting a connection failure.
              void reconnectStreamRef.current();
              return;
            }
            const retryable =
              error.status === 408 || error.status === 425 || error.status === 429;
            if (error.status >= 400 && error.status < 500 && !retryable) {
              // A 400/403/404 here is a hard failure (for example a missing or
              // disabled API key). Reconnecting can never fix it, so show the
              // server's message instead of spinning forever.
              failStream(run, error.message);
              return;
            }
          }
          if (!run.finished) scheduleReconnect();
        })
        .finally(() => {
          if (run.controller === controller) run.controller = null;
          if (abortRef.current === controller) abortRef.current = null;
        });
    };

    run.connectPost = (path, method, body) => {
      listen(path, {
        method,
        body: body ? JSON.stringify(body) : undefined,
      });
    };
    run.connectResume = (after) => {
      listen(`/api/chats/${chatId}/runs/${run.serverId}/stream?after=${after}`, {
        method: 'GET',
      });
    };
    return run;
  };
  beginStreamRef.current = beginStream;

  const reconnectStream = useCallback(async () => {
    const run = streamRunRef.current;
    if (!run || run.finished || reconnectInFlightRef.current) return;
    reconnectInFlightRef.current = true;
    clearReconnectTimer();
    if (run.frame !== null) {
      window.cancelAnimationFrame(run.frame);
      run.frame = null;
    }
    run.flush();
    run.controller?.abort();
    run.controller = null;
    setReconnecting(!run.stopping);
    if (run.stopping) {
      // The stop request may have been sent while the socket was frozen; send
      // it again so the server definitely cancels the turn.
      void stopChatRun(run.chatId).catch(() => {});
    }
    try {
      const page = await fetchChatPage(run.chatId);
      if (streamRunRef.current !== run || run.finished) return;
      setActiveChat((previous) =>
        previous && previous.id === page.chat.id ? page.chat : previous
      );
      setTasks(page.tasks);
      setGoal(page.chat.goal || '');
      const previousServerId = run.serverId;
      const active = run.replayMissing ? null : page.active_run ?? null;
      setMessages((previous) =>
        mergeServerTail(
          previous,
          page.messages,
          run.targetId,
          run.serverId,
          run.userLocalId,
          active?.message_id
        )
      );
      if (!active) {
        setPendingQuestions(resolvePendingQuestions(page.pending_questions, page.messages));
      }
      if (active) {
        const assistant = page.messages.find((message) => message.id === active.message_id);
        if (assistant) {
          run.targetId = assistant.id;
          run.serverId = assistant.id;
          streamingIdRef.current = assistant.id;
        }
        setStreaming(true);
        setReconnecting(false);
        const sameRun = active.message_id === previousServerId;
        run.connectResume(sameRun ? run.seq : 0);
        return;
      }
      if (run.stopping) {
        finalizeStream(run);
        return;
      }
      // No backend run and nothing persisted means the turn never started:
      // the original POST failed (bad key, server restart, lost request). Do
      // not leave an empty bubble that looks like an empty answer.
      const persisted =
        page.messages.find(
          (message) => message.id === run.serverId || message.id === run.targetId
        ) ??
        (run.targetId.startsWith('local-')
          ? [...page.messages].reverse().find((message) => message.role === 'assistant')
          : undefined);
      if (!persisted?.content && !persisted?.tool_events?.length) {
        failStream(
          run,
          'The response never started. Check that the selected model has a working API key, then try again.'
        );
        return;
      }
      // The turn finished (or the process restarted) while we were away. The
      // persisted tail above is the final state.
      finalizeStream(run);
    } catch {
      if (streamRunRef.current === run && !run.finished) {
        setReconnecting(true);
        scheduleReconnect();
      }
    } finally {
      reconnectInFlightRef.current = false;
    }
  }, [clearReconnectTimer, failStream, finalizeStream, scheduleReconnect]);
  reconnectStreamRef.current = reconnectStream;

  // Android freezes the WebView and its sockets while the app is backgrounded.
  // On return (or when the network comes back), refresh the chat tail and
  // reattach to any run that is still active on the backend.
  useEffect(() => {
    const resume = () => {
      if (streamRunRef.current) void reconnectStreamRef.current();
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') resume();
    };
    const onAppState = (state: { isActive: boolean }) => {
      if (state.isActive) resume();
    };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('online', resume);
    if (IS_NATIVE) {
      (NativeApp as any).addListener('appStateChange', onAppState);
      (NativeApp as any).addListener('resume', resume);
    }
    return () => {
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('online', resume);
      if (IS_NATIVE) {
        (NativeApp as any).removeListener('appStateChange', onAppState);
        (NativeApp as any).removeListener('resume', resume);
      }
    };
  }, []);

  const startStream = (
    chatId: string,
    path: string,
    method: 'POST',
    body: Record<string, unknown> | undefined,
    userLocalId?: string,
    targetAssistantId?: string,
    preserveContent = false
  ) => {
    chatLoadRef.current += 1;
    // When targetAssistantId is given we stream a new version into an existing
    // assistant message (edit/regenerate on a timeline) instead of creating a
    // placeholder, so previous versions stay available as alternate timelines.
    const localAssistantId = `local-a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const targetId = targetAssistantId ?? localAssistantId;
    if (!targetAssistantId) {
      const placeholder: Message = {
        id: localAssistantId,
        role: 'assistant',
        content: '',
        reasoning: '',
        tool_events: [],
        attachments: [],
        created_at: new Date().toISOString(),
        status: 'streaming',
      };
      setMessages((previous) => [...previous, placeholder]);
    }
    const run = beginStream(chatId, targetId, {
      userLocalId,
      serverId: targetAssistantId ?? localAssistantId,
      preserveOnMeta: preserveContent,
    });
    run.connectPost(path, method, body);
  };

  const stopStream = () => {
    const run = streamRunRef.current;
    const id = run?.chatId ?? activeIdRef.current;
    if (!run) {
      if (id) void stopChatRun(id).catch(() => {});
      setStreaming(false);
      return;
    }
    run.stopping = true;
    // The backend owns the run, so aborting our reader only detaches this
    // client. The stop request is what actually cancels the turn, and it must
    // go through api() so native builds reach the configured server instead of
    // the WebView's localhost origin.
    if (id) {
      void stopChatRun(id).catch((error) => {
        if (streamRunRef.current !== run || run.finished) return;
        // The run is still alive on the server. Let the reconnect below resume
        // it instead of leaving the UI pretending the turn was cancelled.
        run.stopping = false;
        notify(error instanceof Error ? error.message : 'Could not stop the response.');
      });
    }
    // Abort only our reader. The backend keeps the run long enough to finish
    // with a cancelled `done` event, which the reconnect below collects.
    run.controller?.abort();
    run.controller = null;
    clearReconnectTimer();
    reconnectTimerRef.current = window.setTimeout(() => {
      reconnectTimerRef.current = null;
      void reconnectStreamRef.current();
    }, 400);
  };

  return { abortRef, streamingIdRef, streamRunRef, clearReconnectTimer, startStream, stopStream };
}
