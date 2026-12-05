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

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, FolderOpen, ListTodo, Loader2, Plus, Sparkles, X } from 'lucide-react';
import { App as NativeApp } from '@capacitor/app';
import { Browser } from '@capacitor/browser';
import { StatusBar, Style } from '@capacitor/status-bar';
import { ApiError, api, streamRequest, uploadFile, type FileTarget } from './api';
import {
  IS_NATIVE,
  forgetServerUrl,
  forgetToken,
  getServerUrl,
  isConfigured,
  rememberToken,
  saveServerUrl,
  serverHost,
} from './server';
import type {
  Attachment,
  Chat,
  FileItem,
  Message,
  SettingsSnapshot,
  StreamEvent,
  TaskItem,
  TaskStatus,
} from './types';
import Sidebar from './components/Sidebar';
import Welcome from './components/Welcome';
import Composer from './components/Composer';
import ChatView from './components/ChatView';
import TasksPanel from './components/TasksPanel';
import FilePreview from './components/FilePreview';
import SettingsDialog, { type SettingsPatch, type TestResult } from './components/SettingsDialog';
import Login from './components/Login';
import Connect from './components/Connect';
import { Brandmark } from './components/Brandmark';
import { NexusLogo, SidebarToggleIcon } from './components/NexusIcons';
import useChatHistory, { fetchChatPage } from './useChatHistory';
import { useDrag } from './useGesture';

type Boot = 'loading' | 'login' | 'ready' | 'error';

const MOBILE_QUERY = '(max-width: 900px)';

// Enter-to-send assumes a physical keyboard. Touch-first devices (phones,
// tablets, and the native app) use the send button instead so Return can
// insert a newline. A touchscreen laptop with a trackpad still reports a fine
// pointer, so it keeps the desktop behaviour.
const ENTER_SENDS =
  !IS_NATIVE &&
  !(
    window.matchMedia('(pointer: coarse)').matches &&
    !window.matchMedia('(any-pointer: fine)').matches
  );

export default function App() {
  const [boot, setBoot] = useState<Boot>('loading');
  const [bootError, setBootError] = useState('');
  const [connected, setConnected] = useState<boolean | null>(null);
  const [settings, setSettings] = useState<SettingsSnapshot | null>(null);
  const [selectedModel, setSelectedModel] = useState<{
    id: string;
    provider: string;
    model_id: string;
    name: string;
  } | null>(null);
  const [staleModelNotice, setStaleModelNotice] = useState<string | null>(null);
  const [searxngOk, setSearxngOk] = useState<boolean | null>(null);
  const [chats, setChats] = useState<Chat[]>([]);
  const [activeChat, setActiveChat] = useState<Chat | null>(null);
  const { messages, setMessages, historyBefore, historyStatus, resetHistory, loadOlder } =
    useChatHistory();
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [goal, setGoal] = useState('');
  const [draft, setDraft] = useState('');
  const [draftAttachments, setDraftAttachments] = useState<Attachment[]>([]);
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [isMobile, setIsMobile] = useState(() => window.matchMedia(MOBILE_QUERY).matches);
  const [sidebarOpen, setSidebarOpen] = useState(() => !window.matchMedia(MOBILE_QUERY).matches);
  const [panel, setPanel] = useState<'tasks' | 'files' | null>(null);
  const [panelTab, setPanelTab] = useState<'tasks' | 'files'>('tasks');
  const [files, setFiles] = useState<FileItem[]>([]);
  const [fileKind, setFileKind] = useState<'outputs' | 'uploads'>('outputs');
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [preview, setPreview] = useState<FileTarget | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  // Keep the toast mounted long enough to play its closing animation instead
  // of unmounting the instant the message clears.
  const [toastRendered, setToastRendered] = useState(false);
  const [toastClosing, setToastClosing] = useState(false);
  const [versionEdit, setVersionEdit] = useState<{
    messageId: string;
    versionId: string;
  } | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const streamingIdRef = useRef<string | null>(null);
  const chatLoadRef = useRef(0);
  const versionSwitcherCloseFnsRef = useRef(new Set<() => void>());

  const registerVersionSwitcherClose = useCallback((closeFn: () => void) => {
    const closeFns = versionSwitcherCloseFnsRef.current;
    closeFns.add(closeFn);
    return () => {
      closeFns.delete(closeFn);
    };
  }, []);

  const availableModels = useMemo(() => {
    if (!settings) return [];
    // Only enabled models appear in the composer picker; the default model is
    // listed first, then the rest alphabetically by pretty name.
    const enabled = settings.models.filter((m) => m.enabled);
    const defaultModel = settings.default_model;
    const ids = new Set(enabled.map((m) => m.model_id));
    const models: Array<{ id: string; name: string; provider: string; model_id: string }> = [];
    if (defaultModel && enabled.some((m) => m.model_id === defaultModel.model_id)) {
      models.push({
        id: `${defaultModel.provider}:${defaultModel.model_id}`,
        name: defaultModel.name,
        provider: defaultModel.provider,
        model_id: defaultModel.model_id,
      });
    }
    for (const m of enabled.sort((a, b) => a.name.localeCompare(b.name))) {
      if (m.model_id === defaultModel?.model_id) continue;
      models.push({
        id: `${m.provider}:${m.model_id}`,
        name: m.name,
        provider: m.provider,
        model_id: m.model_id,
      });
    }
    // Custom models are intentionally not offered in the composer picker: the
    // catalog row has no provider to route the request through, so selecting
    // one would send an unroutable provider and fail. Revisit once custom
    // models carry a provider.
    return models;
  }, [settings]);

  const toSelectedModel = (
    m: { provider: string; model_id: string; name: string } | undefined | null
  ) => {
    if (!m) return null;
    return {
      id: `${m.provider}:${m.model_id}`,
      provider: m.provider,
      model_id: m.model_id,
      name: m.name,
    };
  };

  // True when the active chat's stored model is no longer enabled in the
  // catalog. Re-evaluated whenever settings (and thus the catalog) change so
  // the notice stays accurate mid-session instead of only at chat load.
  const evaluateStaleModelNotice = useCallback(
    (chat: Chat | null, settings: SettingsSnapshot | null): string | null => {
      if (!chat || !chat.model || !settings) return null;
      const enabled = settings.models.some((m) => m.enabled && m.model_id === chat.model);
      if (!enabled) {
        return `The stored model (${chat.model}) is no longer enabled — replies will use the default.`;
      }
      return null;
    },
    []
  );
  // Keep the composer's model selection in sync with the enabled catalog. If
  // the currently selected model is disabled or removed while a chat is open,
  // fall back to the default so the picker never shows a blank selection and
  // sends always use an enabled model.
  useEffect(() => {
    if (!settings) return;
    const stillAvailable = availableModels.some((m) => m.id === selectedModel?.id);
    if (selectedModel && !stillAvailable) {
      setSelectedModel(toSelectedModel(settings.default_model));
    }
  }, [availableModels, selectedModel, settings, toSelectedModel]);
  const toastTimer = useRef<number | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const appRef = useRef<HTMLDivElement>(null);
  const sidebarRef = useRef<HTMLDivElement>(null);
  const loadChatRef = useRef<(id: string) => Promise<void>>(async () => {});

  useEffect(() => {
    if (IS_NATIVE) setConnected(isConfigured());
  }, []);

  useEffect(() => {
    if (IS_NATIVE && connected) {
      const handleStatusChange = async (state: { isExitApp: boolean }) => {
        if (state.isExitApp) {
          // App is being backgrounded/exited; drop the remembered session so a
          // relaunch re-prompts for the server when the token is no longer valid.
          forgetToken();
          setConnected(false);
        }
      };
      (NativeApp as any).addListener('appStatusChange', handleStatusChange);
      return () => (NativeApp as any).removeListener('appStatusChange', handleStatusChange);
    }
    return undefined;
  }, [IS_NATIVE, connected]);

  // Android system back button: the topmost open layer consumes the back
  // action first (preview → settings → panel → version switcher → sidebar),
  // falling back to app-level navigation (landing / new chat).
  const backHandlerRef = useRef<() => void>(() => {});
  backHandlerRef.current = () => {
    if (preview) {
      setPreview(null);
      return;
    }
    if (settingsOpen) {
      setSettingsOpen(false);
      return;
    }
    if (panel !== null) {
      setPanel(null);
      return;
    }
    if (versionSwitcherCloseFnsRef.current.size > 0) {
      versionSwitcherCloseFnsRef.current.forEach((close) => close());
      return;
    }
    if (isMobile && sidebarOpen) {
      setSidebarOpen(false);
      return;
    }
    if (hasMessages) {
      resetToNew();
      return;
    }
    // Nothing open: let the app handle it (exit to home).
  };

  useEffect(() => {
    if (!IS_NATIVE) return undefined;
    const subscription = (NativeApp as any).addListener('backButton', () => {
      backHandlerRef.current();
    });
    return () => subscription.remove();
  }, [IS_NATIVE]);

  const handleConnect = async (url: string) => {
    saveServerUrl(url);
    setConnected(true);
    void bootApp();
  };

  const handleSignOut = async () => {
    try {
      await api('/api/logout', { method: 'POST' });
    } catch {
      /* ignore */
    }
    forgetToken();
    setConnected(false);
    setBoot('loading');
    setConnected(false);
  };

  const notify = useCallback((message: string) => {
    setToast(message);
    setToastRendered(true);
    setToastClosing(false);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), 4500);
  }, []);

  // Keep the toast mounted while its exit animation plays, then unmount.
  useEffect(() => {
    if (toast) return;
    if (!toastRendered) return;
    setToastClosing(true);
    const timer = window.setTimeout(() => {
      setToastRendered(false);
      setToastClosing(false);
    }, 200);
    return () => window.clearTimeout(timer);
  }, [toast, toastRendered]);

  useEffect(() => {
    const media = window.matchMedia(MOBILE_QUERY);
    const handle = () => setIsMobile(media.matches);
    media.addEventListener('change', handle);
    return () => media.removeEventListener('change', handle);
  }, []);

  useEffect(() => {
    const onPop = () => {
      const id = new URLSearchParams(window.location.search).get('c');
      if (id) void loadChatRef.current(id);
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  const [reduceMotion, setReduceMotion] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const handle = () => setReduceMotion(mq.matches);
    mq.addEventListener('change', handle);
    handle();
    return () => mq.removeEventListener('change', handle);
  }, []);

  // Drag-follow sidebar gesture: the sidebar tracks the finger 1:1 while the
  // touch is down (direct transform writes, no transition), then snaps open or
  // closed on lift with a spring/seeded animation. Vertical scrolling is never
  // intercepted — the gesture only locks in on clear horizontal movement.
  // Attached to the app root (always touchable) so it works whether the
  // sidebar is open or closed.
  const dragStartTX = useRef(0);
  const dragDeltaX = useRef(0);
  const dragStartTime = useRef(0);
  // Read the closed offset from CSS so it matches the breakpoint-specific
  // --sidebar-width (296px desktop / 300px mobile) and the border offset
  // (-2px desktop / -4px mobile). Using -4px on both keeps the sidebar fully
  // off-screen on desktop (no sliver) and matches mobile exactly.
  const sidebarWidthPx = parseFloat(
    getComputedStyle(document.documentElement).getPropertyValue('--sidebar-width') || '296'
  );
  const CLOSED_OFFSET = -(sidebarWidthPx + 4);
  const releaseHandlerRef = useRef<(() => void) | null>(null);

  useDrag({
    element: appRef.current,
    onDragStart: () => {
      dragStartTX.current = sidebarOpen ? 0 : CLOSED_OFFSET;
      dragDeltaX.current = 0;
      dragStartTime.current = Date.now();
      // Cancel any pending release-animation cleanup so a new drag can start.
      if (releaseHandlerRef.current) {
        sidebarRef.current?.removeEventListener('transitionend', releaseHandlerRef.current);
        releaseHandlerRef.current = null;
      }
      if (sidebarRef.current) {
        sidebarRef.current.style.transition = 'none';
        // When dragging from closed, restore the sidebar's layout width so it
        // stays visible while following the finger. It collapses back to zero
        // width once it settles closed again (see .sidebar-closed .sidebar).
        if (!sidebarOpen) {
          sidebarRef.current.style.width = 'var(--sidebar-width)';
        }
      }
    },
    onDrag: (deltaX) => {
      dragDeltaX.current = deltaX;
      let nextTX = dragStartTX.current + deltaX;
      nextTX = Math.min(0, Math.max(CLOSED_OFFSET, nextTX));
      if (sidebarRef.current) {
        sidebarRef.current.style.transform = `translateX(${nextTX}px)`;
      }
    },
    onDragEnd: (_deltaX, _deltaY, velocityX) => {
      const finalTX = dragStartTX.current + dragDeltaX.current;
      const dt = Date.now() - dragStartTime.current;
      const releaseVelocity = dt > 0 ? dragDeltaX.current / dt : 0;

      // A quick short flick should still open/close even if it doesn't reach
      // the halfway point. Directional so a fast left flick closes and a fast
      // right flick opens.
      const fastRight = releaseVelocity > 0.25;
      const fastLeft = releaseVelocity < -0.25;

      let shouldOpen: boolean;
      if (fastRight) {
        shouldOpen = true;
      } else if (fastLeft) {
        shouldOpen = false;
      } else {
        shouldOpen = finalTX > CLOSED_OFFSET / 2;
      }

      const targetTX = shouldOpen ? 0 : CLOSED_OFFSET;

      setSidebarOpen(shouldOpen);

      if (sidebarRef.current) {
        sidebarRef.current.style.transition =
          'width 250ms cubic-bezier(0.2, 0, 0, 1), transform 250ms cubic-bezier(0.2, 0, 0, 1)';
        // Let the open/closed class drive the target width so it animates in
        // step with the transform instead of snapping when the gesture ends.
        // Only drop the drag-time inline width when settling closed; when
        // opening, the class already matches the width we restored.
        if (!shouldOpen) sidebarRef.current.style.width = '';
        sidebarRef.current.style.transform = `translateX(${targetTX}px)`;

        const handler = () => {
          if (sidebarRef.current) {
            sidebarRef.current.style.transition = '';
            sidebarRef.current.style.transform = '';
            sidebarRef.current.style.width = '';
          }
          releaseHandlerRef.current = null;
        };
        releaseHandlerRef.current = handler;
        sidebarRef.current.addEventListener('transitionend', handler);
      }
    },
    onCancel: () => {
      // A system gesture or the browser took over the touch mid-drag. Clear
      // any leftover inline drag styles so the CSS class (driven by
      // sidebarOpen) snaps the sidebar fully open or closed instead of
      // leaving a sliver visible.
      if (sidebarRef.current) {
        sidebarRef.current.style.transition = '';
        sidebarRef.current.style.transform = '';
        sidebarRef.current.style.width = '';
      }
    },
  });

  useEffect(() => {
    if (boot === 'ready') window.setTimeout(() => inputRef.current?.focus(), 80);
  }, [boot]);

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

  const toggleSidebar = useCallback(() => {
    if (!sidebarOpen) void refreshChats();
    setSidebarOpen((value) => !value);
  }, [refreshChats, sidebarOpen]);

  const resetToNew = useCallback(() => {
    chatLoadRef.current += 1;
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    const id = activeIdRef.current;
    if (id) void fetch(`/api/chats/${id}/stop`, { method: 'POST' }).catch(() => {});
    setStreaming(false);
    streamingIdRef.current = null;
    setActiveChat(null);
    activeIdRef.current = null;
    resetHistory();
    setTasks([]);
    setGoal('');
    setDraft('');
    setDraftAttachments([]);
    setEditingMessageId(null);
    setSelectedModel(settings?.default_model ?? null);
    setPanel(null);
    setPreview(null);
    setFiles([]);
    window.history.pushState({}, '', '/');
    window.setTimeout(() => inputRef.current?.focus(), 50);
  }, [resetHistory]);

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
        setSelectedModel(
          data.chat.model
            ? (availableModels.find((m) => m.model_id === data.chat.model) ??
                toSelectedModel(settings?.default_model))
            : toSelectedModel(settings?.default_model)
        );
        setStaleModelNotice(evaluateStaleModelNotice(data.chat, settings));
        setPreview(null);
        setFiles([]);
        setEditingMessageId(null);
        window.history.pushState({}, '', `?c=${data.chat.id}`);
        if (window.innerWidth < 900) setSidebarOpen(false);
      } catch (error) {
        if (request === chatLoadRef.current) {
          notify(error instanceof Error ? error.message : 'Could not open that chat.');
        }
      }
    },
    [notify, resetHistory, streaming]
  );
  loadChatRef.current = loadChat;

  // Re-evaluate the stale-model notice whenever the catalog (settings) or the
  // active chat changes, so a model disabled mid-session updates the notice.
  useEffect(() => {
    setStaleModelNotice(evaluateStaleModelNotice(activeChat, settings));
  }, [activeChat, settings, evaluateStaleModelNotice]);

  const bootApp = useCallback(async () => {
    setBoot('loading');
    setBootError('');
    try {
      const auth = await api<{ required: boolean; authenticated: boolean }>('/api/auth');
      if (auth.required && !auth.authenticated) {
        setBoot('login');
        return;
      }
      const [snapshot, list] = await Promise.all([
        api<SettingsSnapshot>('/api/settings'),
        api<Chat[]>('/api/chats'),
      ]);
      setSettings(snapshot);
      setSelectedModel(toSelectedModel(snapshot.default_model));
      setChats(list);
      setBoot('ready');
      const id = new URLSearchParams(window.location.search).get('c');
      if (id) {
        window.setTimeout(() => void loadChatRef.current(id), 0);
      }
      try {
        const health = await api<{ searxng: boolean; sandbox: SettingsSnapshot['sandbox'] }>(
          '/api/health'
        );
        setSearxngOk(health.searxng);
        setSettings((previous) => (previous ? { ...previous, sandbox: health.sandbox } : previous));
      } catch {
        setSearxngOk(false);
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setBoot('login');
        return;
      }
      setBootError(error instanceof Error ? error.message : 'Could not reach the server.');
      setBoot('error');
    }
  }, []);

  useEffect(() => {
    // On native, only boot once a server URL has been saved (or built in);
    // otherwise the Connect screen is shown and bootApp is triggered by
    // handleConnect after the user provides one.
    if (IS_NATIVE && !isConfigured()) return;
    void bootApp();
  }, [bootApp]);

  const login = async (password: string) => {
    const data = await api<{ ok: boolean; token?: string }>('/api/login', {
      method: 'POST',
      body: JSON.stringify({ password }),
    });
    if (data.token) rememberToken(data.token);
    await bootApp();
  };

  const startStream = (
    chatId: string,
    path: string,
    method: 'POST',
    body: Record<string, unknown> | undefined,
    userLocalId?: string,
    targetAssistantId?: string
  ) => {
    chatLoadRef.current += 1;
    // When targetAssistantId is given we stream a new version into an existing
    // assistant message (edit/regenerate on a timeline) instead of creating a
    // placeholder, so previous versions stay available as alternate timelines.
    const localAssistantId = `local-a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const targetId = targetAssistantId ?? localAssistantId;
    streamingIdRef.current = targetId;
    let serverAssistantId = targetAssistantId ?? localAssistantId;

    if (!targetAssistantId) {
      const placeholder: Message = {
        id: localAssistantId,
        role: 'assistant',
        content: '',
        reasoning: '',
        tool_events: [],
        attachments: [],
        created_at: new Date().toISOString(),
      };
      setMessages((previous) => [...previous, placeholder]);
    } else {
      // Regenerating into an existing assistant message: keep the previous
      // content visible until the server confirms the new run (the meta
      // event). Destroying a good answer before the replacement is guaranteed
      // feels like data loss if the stream then fails.
    }
    setStreaming(true);

    const pending = { text: '', reasoning: '' };
    let frame: number | null = null;

    const flush = () => {
      frame = null;
      if (!pending.text && !pending.reasoning) return;
      const text = pending.text;
      const reasoning = pending.reasoning;
      pending.text = '';
      pending.reasoning = '';
      setMessages((previous) =>
        previous.map((message) =>
          message.id === targetId
            ? {
                ...message,
                content: message.content + text,
                reasoning: message.reasoning + reasoning,
                retry: undefined,
              }
            : message
        )
      );
    };

    const schedule = () => {
      if (frame === null) frame = window.requestAnimationFrame(flush);
    };

    const handleEvent = (event: StreamEvent) => {
      switch (event.type) {
        case 'user_message': {
          const message = event.message as Message;
          if (userLocalId) {
            setMessages((previous) =>
              previous.map((item) => (item.id === userLocalId ? message : item))
            );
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
        case 'meta': {
          serverAssistantId = String(event.message_id ?? localAssistantId);
          // When streaming into an existing assistant message, switch it to the
          // new (empty, streaming) version so previous versions stay switchable.
          if (targetAssistantId && String(event.message_id) === targetAssistantId) {
            setMessages((previous) =>
              previous.map((message) =>
                message.id === targetAssistantId
                  ? {
                      ...message,
                      content: '',
                      active_version_id: String(
                        event.version_id ?? message.active_version_id ?? ''
                      ),
                      versions: (event.versions as Message['versions']) ?? message.versions,
                    }
                  : message
              )
            );
          }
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
          pending.text += String(event.text ?? '');
          schedule();
          break;
        }
        case 'reasoning': {
          pending.reasoning += String(event.text ?? '');
          schedule();
          break;
        }
        case 'retry': {
          flush();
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
          flush();
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    tool_events: [
                      ...message.tool_events,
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
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    tool_events: message.tool_events.map((tool) =>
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
        case 'tasks': {
          setTasks((event.tasks as TaskItem[]) ?? []);
          setGoal(String(event.goal ?? ''));
          break;
        }
        case 'error': {
          const text = String(event.message ?? 'Something went wrong.');
          notify(text);
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId ? { ...message, error: text, retry: undefined } : message
            )
          );
          break;
        }
        case 'done': {
          if (frame !== null) {
            window.cancelAnimationFrame(frame);
            frame = null;
          }
          pending.text = '';
          pending.reasoning = '';
          const finalContent = String(event.content ?? '');
          const finalReasoning = String(event.reasoning ?? '');
          const finalTools = (event.tool_events as Message['tool_events']) ?? [];
          const cancelled = Boolean(event.cancelled);
          setMessages((previous) =>
            previous.map((message) =>
              message.id === targetId
                ? {
                    ...message,
                    id: serverAssistantId,
                    content:
                      finalContent ||
                      (cancelled || message.content ? message.content : '_Stopped._'),
                    reasoning: finalReasoning || message.reasoning,
                    tool_events: finalTools.length ? finalTools : message.tool_events,
                    duration_ms: Number(event.duration_ms ?? message.duration_ms ?? 0) || undefined,
                    retry: undefined,
                  }
                : message
            )
          );
          setStreaming(false);
          streamingIdRef.current = null;
          void refreshChats();
          break;
        }
        default:
          break;
      }
    };

    const controller = new AbortController();
    abortRef.current = controller;

    void streamRequest(
      path,
      {
        method,
        body: body ? JSON.stringify(body) : undefined,
      },
      handleEvent,
      controller.signal
    )
      .catch((error) => {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        if (error instanceof ApiError && error.status === 401) {
          setBoot('login');
          return;
        }
        notify(error instanceof Error ? error.message : 'The response stream failed.');
      })
      .finally(() => {
        if (abortRef.current === controller) abortRef.current = null;
        setStreaming(false);
        streamingIdRef.current = null;
        setMessages((previous) =>
          previous.map((message) =>
            message.id === targetId && !message.content && !message.tool_events.length
              ? { ...message, content: '_No response._', retry: undefined }
              : message.id === targetId
                ? { ...message, retry: undefined }
                : message
          )
        );
        void refreshChats();
      });
  };

  const send = async () => {
    const content = draft.trim();
    if ((!content && draftAttachments.length === 0) || streaming || uploading) return;

    if (editingMessageId && activeChat) {
      const editId = editingMessageId;
      let updated: { ok?: boolean; message?: Message } | undefined;
      try {
        updated = await api<{ ok?: boolean; message?: Message }>(`/api/messages/${editId}`, {
          method: 'PATCH',
          body: JSON.stringify({ content }),
        });
      } catch {
        notify('Failed to save edited message.');
        return;
      }
      setEditingMessageId(null);
      setDraft('');
      setDraftAttachments([]);
      const message = updated?.message;
      if (message) {
        setMessages((previous) =>
          previous.map((m) =>
            m.id === editId
              ? {
                  ...m,
                  ...message,
                  versions: message.versions ?? m.versions,
                  active_version_id: message.active_version_id ?? m.active_version_id,
                }
              : m
          )
        );
      }
      // Start a new response on the edited (alternate) timeline.
      void regenerate();
      return;
    }
    let chat = activeChat;
    if (!chat) {
      try {
        chat = await api<Chat>('/api/chats', {
          method: 'POST',
          body: JSON.stringify({ title: 'New chat' }),
        });
        setActiveChat(chat);
        activeIdRef.current = chat.id;
        setChats((previous) => [chat!, ...previous]);
        window.history.pushState({}, '', `?c=${chat.id}`);
      } catch (error) {
        notify(error instanceof Error ? error.message : 'Could not create a chat.');
        return;
      }
    }

    const localUserId = `local-u-${Date.now()}`;
    const attachments = draftAttachments;
    const optimistic: Message = {
      id: localUserId,
      role: 'user',
      content,
      reasoning: '',
      tool_events: [],
      attachments,
      created_at: new Date().toISOString(),
    };
    setMessages((previous) => [...previous, optimistic]);
    setDraft('');
    setDraftAttachments([]);
    const selectedModelId = selectedModel?.id;
    const selected =
      selectedModel ||
      settings?.models.find((m) => `${m.provider}:${m.model_id}` === selectedModelId);
    startStream(
      chat.id,
      `/api/chats/${chat.id}/messages`,
      'POST',
      {
        content,
        attachment_ids: attachments.map((attachment) => attachment.id),
        model: selected?.model_id ?? selectedModel?.model_id ?? '',
        provider: selected?.provider ?? selectedModel?.provider ?? settings?.provider ?? 'auto',
      },
      localUserId
    );
  };

  const regenerate = () => {
    if (!activeChat || streaming) return;
    // Find the assistant message after the last user message so we can append a
    // new version to it (preserving previous versions as alternate timelines).
    let targetId: string | undefined;
    let lastUser = messages.length - 1;
    while (lastUser >= 0 && messages[lastUser].role !== 'user') lastUser -= 1;
    if (lastUser < 0) return;
    for (let i = messages.length - 1; i > lastUser; i -= 1) {
      if (messages[i].role === 'assistant') {
        targetId = messages[i].id;
        break;
      }
    }
    setStreaming(true);
    // Honor the model the user picked in the composer, falling back to the
    // chat's stored model / default like a fresh send would.
    const selectedModelId = selectedModel?.id;
    const selected =
      selectedModel ||
      settings?.models.find((m) => `${m.provider}:${m.model_id}` === selectedModelId);
    startStream(
      activeChat.id,
      `/api/chats/${activeChat.id}/regenerate`,
      'POST',
      {
        model: selected?.model_id ?? selectedModel?.model_id ?? '',
        provider: selected?.provider ?? selectedModel?.provider ?? settings?.provider ?? 'auto',
      },
      undefined,
      targetId
    );
  };

  const continueMessage = (messageId: string) => {
    if (!activeChat || streaming) return;
    const message = messages.find((m) => m.id === messageId);
    if (!message || message.role !== 'assistant') return;
    // Start a continuation run that appends to the existing assistant message.
    setStreaming(true);
    startStream(
      activeChat.id,
      `/api/chats/${activeChat.id}/messages/${messageId}/continue`,
      'POST',
      { model_id: selectedModel?.model_id ?? '' },
      undefined,
      messageId
    );
  };

  const handleActivateVersion = useCallback(
    async (_direction: 'next' | 'prev', messageId: string, versionId: string) => {
      // Abort any in-flight stream so its `done` event can't race with the
      // version switch and write to a stale target message.
      const id = activeIdRef.current;
      if (id) void fetch(`/api/chats/${id}/stop`, { method: 'POST' }).catch(() => {});
      abortRef.current?.abort();
      abortRef.current = null;
      setStreaming(false);
      try {
        const data = await api<{ messages: Message[] }>(
          `/api/messages/${messageId}/versions/${versionId}/activate`,
          { method: 'POST' }
        );
        // Keep unchanged rows' references stable across a version switch.
        const updated = (data.messages ?? []).find((m) => m.id === messageId);
        if (!updated) return;
        setMessages((previous) => {
          const current = previous.find((m) => m.id === messageId);
          if (current && current.active_version_id === updated.active_version_id) return previous;
          return previous.map((m) =>
            m.id === messageId
              ? {
                  ...updated,
                  versions: updated.versions ?? current?.versions ?? [],
                  active_version_id: updated.active_version_id ?? undefined,
                }
              : m
          );
        });
        console.log('[version] switched', { messageId, versionId });
      } catch (error) {
        notify(error instanceof Error ? error.message : 'Could not switch versions.');
      }
    },
    [notify, setMessages]
  );

  const editMessage = useCallback((message: Message) => {
    setDraft(message.content || '');
    setDraftAttachments(message.attachments || []);
    setEditingMessageId(message.id);
    window.setTimeout(() => inputRef.current?.focus(), 50);
  }, []);

  const stopStream = () => {
    const id = activeIdRef.current;
    if (id) void fetch(`/api/chats/${id}/stop`, { method: 'POST' }).catch(() => {});
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    const streamingId = streamingIdRef.current;
    setMessages((previous) =>
      previous.map((message) =>
        message.id === streamingId
          ? { ...message, content: message.content || '_Stopped._', retry: undefined }
          : message
      )
    );
    streamingIdRef.current = null;
  };

  const upload = async (incoming: FileList | File[]) => {
    const list = Array.from(incoming).slice(0, 10);
    if (!list.length) return;
    setUploading(true);
    for (const file of list) {
      try {
        const attachment = await uploadFile(file);
        setDraftAttachments((previous) => [...previous, attachment]);
      } catch (error) {
        notify(`${file.name}: ${error instanceof Error ? error.message : 'upload failed'}`);
      }
    }
    setUploading(false);
    window.setTimeout(() => inputRef.current?.focus(), 40);
  };

  const deleteChat = async (id: string) => {
    const chat = chats.find((item) => item.id === id);
    if (!window.confirm(`Delete "${chat?.title || 'this chat'}"?`)) return;
    try {
      await api(`/api/chats/${id}`, { method: 'DELETE' });
      setChats((previous) => previous.filter((item) => item.id !== id));
      if (activeIdRef.current === id) resetToNew();
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not delete that chat.');
    }
  };

  const fetchFiles = useCallback(
    async (kind: 'outputs' | 'uploads') => {
      setLoadingFiles(true);
      try {
        const url = activeChat?.id
          ? `/api/files/list?kind=${kind}&chat_id=${encodeURIComponent(activeChat.id)}`
          : `/api/files/list?kind=${kind}`;
        const data = await api<{ files: FileItem[] }>(url);
        setFiles(data.files);
      } catch (error) {
        notify(error instanceof Error ? error.message : 'Could not list files.');
      } finally {
        setLoadingFiles(false);
      }
    },
    [notify, activeChat?.id]
  );

  // Files are scoped to a chat. Refresh when switching chats while the file
  // panel is open so the list never shows another conversation's files.
  useEffect(() => {
    if (panel === null || panelTab !== 'files') return;
    void fetchFiles(fileKind);
  }, [activeChat?.id, fetchFiles, fileKind, panel, panelTab]);

  const openPanel = (tab: 'tasks' | 'files') => {
    if (panel === tab) {
      setPanel(null);
      return;
    }
    setPanel(tab);
    setPanelTab(tab);
  };

  const changeFileKind = (kind: 'outputs' | 'uploads') => {
    setFileKind(kind);
  };

  const updateTask = async (id: string, status: TaskStatus) => {
    try {
      const data = await api<{ tasks: TaskItem[] }>(`/api/tasks/${id}`, {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      });
      setTasks(data.tasks);
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not update the task.');
    }
  };

  const saveSettings = async (patch: SettingsPatch) => {
    try {
      const snapshot = await api<SettingsSnapshot>('/api/settings', {
        method: 'PUT',
        body: JSON.stringify(patch),
      });
      setSettings(snapshot);
      notify('Settings saved.');
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not save settings.');
      throw error;
    }
  };

  const refreshSettings = async () => {
    const snapshot = await api<SettingsSnapshot>('/api/settings');
    setSettings(snapshot);
    return snapshot;
  };

  const testConnection = async (provider: string, account_id?: string): Promise<TestResult> => {
    return api<TestResult>('/api/settings/test', {
      method: 'POST',
      body: JSON.stringify(account_id ? { provider, account_id } : { provider }),
    });
  };

  const testEmail = async (): Promise<TestResult> => {
    return api<TestResult>('/api/settings/email/test', {
      method: 'POST',
    });
  };

  const pickSuggestion = (prompt: string) => {
    setDraft(prompt);
    window.setTimeout(() => {
      inputRef.current?.focus();
      const length = prompt.length;
      inputRef.current?.setSelectionRange(length, length);
    }, 40);
  };

  if (IS_NATIVE && connected === false) {
    return <Connect initialUrl={getServerUrl() || ''} onConnect={handleConnect} />;
  }

  if (boot === 'login') return <Login onLogin={login} />;

  if (boot === 'loading') {
    return (
      <div className="boot-screen">
        <Brandmark size={48} />
        <Loader2 className="spin" size={20} />
        <span>Starting Nexus…</span>
      </div>
    );
  }

  if (boot === 'error') {
    return (
      <div className="boot-screen">
        <Brandmark size={48} />
        <h1>Cannot reach Nexus</h1>
        <p>{bootError}</p>
        <button type="button" className="btn-primary" onClick={() => void bootApp()}>
          Retry
        </button>
      </div>
    );
  }

  const providerReady = Boolean(settings?.providers.some((provider) => provider.available));
  const taskCount = tasks.filter((task) => task.status === 'in_progress').length;
  const hasMessages = messages.length > 0 || historyBefore !== null;

  return (
    <div
      className={`app ${sidebarOpen ? 'sidebar-open' : 'sidebar-closed'}${
        reduceMotion ? ' reduce-motion' : ''
      }`}
      ref={appRef}
    >
      <Sidebar
        ref={sidebarRef}
        chats={chats}
        activeId={activeChat?.id ?? null}
        settings={settings}
        onSelect={(id) => void loadChat(id)}
        onNew={resetToNew}
        onDelete={(id) => void deleteChat(id)}
        onRefresh={() => void refreshChats()}
        onSettings={() => setSettingsOpen(true)}
        onCollapse={() => setSidebarOpen(false)}
      />
      <div className="sidebar-backdrop" onClick={() => setSidebarOpen(false)} />

      <main className="main">
        <header className="topbar">
          <div className="topbar-left">
            {isMobile ? (
              !sidebarOpen && (
                <div className="menu-pill">
                  <button
                    type="button"
                    className="pill-btn"
                    onClick={toggleSidebar}
                    aria-label="Show sidebar"
                    title="Show sidebar"
                  >
                    <SidebarToggleIcon />
                  </button>
                </div>
              )
            ) : sidebarOpen ? (
              <button
                type="button"
                className="icon-btn menu-btn"
                onClick={toggleSidebar}
                aria-label="Hide sidebar"
                title="Hide sidebar"
              >
                <SidebarToggleIcon filled />
              </button>
            ) : (
              <>
                <button
                  type="button"
                  className="topbar-logo"
                  onClick={() => void resetToNew()}
                  aria-label="New chat"
                  title="New chat"
                >
                  <NexusLogo size={26} />
                </button>
                <div className="menu-pill">
                  <button
                    type="button"
                    className="pill-btn"
                    onClick={toggleSidebar}
                    aria-label="Show sidebar"
                    title="Show sidebar"
                  >
                    <SidebarToggleIcon />
                  </button>
                  <button
                    type="button"
                    className="pill-btn"
                    onClick={() => void resetToNew()}
                    aria-label="New chat"
                    title="New chat"
                  >
                    <Plus size={18} />
                  </button>
                </div>
              </>
            )}
            <div className="topbar-title">
              <h1 title={activeChat?.title}>{activeChat?.title || 'Nexus'}</h1>
            </div>
          </div>
          <div className="topbar-actions">
            <button
              type="button"
              className={`icon-btn ${panel === 'tasks' ? 'is-active' : ''}`}
              onClick={() => openPanel('tasks')}
              aria-label="Tasks"
              title="Tasks"
            >
              <ListTodo size={18} />
              {taskCount > 0 && <span className="icon-badge">{taskCount}</span>}
            </button>
            <button
              type="button"
              className={`icon-btn ${panel === 'files' ? 'is-active' : ''}`}
              onClick={() => openPanel('files')}
              aria-label="Files"
              title="Files"
            >
              <FolderOpen size={18} />
            </button>
            {isMobile && (
              <button
                type="button"
                className="icon-btn"
                onClick={() => void resetToNew()}
                aria-label="New chat"
                title="New chat"
              >
                <Plus size={18} />
              </button>
            )}
          </div>
        </header>

        {hasMessages ? (
          <>
            <ChatView
              key={activeChat?.id}
              messages={messages}
              streaming={streaming}
              streamingMessageId={streamingIdRef.current}
              historyBefore={historyBefore}
              historyStatus={historyStatus}
              onLoadOlder={loadOlder}
              onRegenerate={regenerate}
              onEdit={editMessage}
              onOpenFile={setPreview}
              onActivateVersion={handleActivateVersion}
              onContinue={continueMessage}
              onCloseVersionSwitchers={registerVersionSwitcherClose}
            />
            <div className="composer-dock">
              {staleModelNotice && (
                <div className="composer-warning" role="status">
                  <AlertCircle size={14} />
                  <span>{staleModelNotice}</span>
                </div>
              )}
              <Composer
                value={draft}
                onChange={setDraft}
                attachments={draftAttachments}
                uploading={uploading}
                streaming={streaming}
                providerReady={providerReady}
                models={availableModels}
                selectedModel={selectedModel}
                onModelChange={(key) => {
                  const m = availableModels.find((m) => m.id === key);
                  setSelectedModel(m ?? null);
                }}
                onSend={() => void send()}
                onStop={stopStream}
                onUpload={(files) => void upload(files)}
                onRemoveAttachment={(id) =>
                  setDraftAttachments((previous) =>
                    previous.filter((attachment) => attachment.id !== id)
                  )
                }
                onOpenSettings={() => setSettingsOpen(true)}
                inputRef={inputRef}
                editing={editingMessageId !== null}
                onCancelEdit={() => {
                  setEditingMessageId(null);
                  setDraft('');
                  setDraftAttachments([]);
                }}
                enterSends={ENTER_SENDS}
              />
            </div>
          </>
        ) : (
          <div className="landing">
            <Welcome userName={settings?.user_name || 'there'} onPick={pickSuggestion} />
            <Composer
              value={draft}
              onChange={setDraft}
              attachments={draftAttachments}
              uploading={uploading}
              streaming={streaming}
              providerReady={providerReady}
              models={availableModels}
              selectedModel={selectedModel}
              onModelChange={(key) => {
                const m = availableModels.find((m) => m.id === key);
                setSelectedModel(m ?? null);
              }}
              onSend={() => void send()}
              onStop={stopStream}
              onUpload={(files) => void upload(files)}
              onRemoveAttachment={(id) =>
                setDraftAttachments((previous) =>
                  previous.filter((attachment) => attachment.id !== id)
                )
              }
              onOpenSettings={() => setSettingsOpen(true)}
              inputRef={inputRef}
              enterSends={ENTER_SENDS}
            />
          </div>
        )}
      </main>

      <TasksPanel
        open={panel !== null}
        tab={panelTab}
        tasks={tasks}
        goal={goal}
        files={files}
        fileKind={fileKind}
        loadingFiles={loadingFiles}
        hasActiveChat={Boolean(activeChat)}
        onTab={(tab) => {
          setPanelTab(tab);
        }}
        onClose={() => setPanel(null)}
        onOpenFile={setPreview}
        onRefreshFiles={() => void fetchFiles(fileKind)}
        onFileKind={changeFileKind}
        onTaskUpdate={(id, status) => void updateTask(id, status)}
      />

      <FilePreview file={preview} onClose={() => setPreview(null)} />

      <SettingsDialog
        open={settingsOpen}
        settings={settings}
        searxngOk={searxngOk}
        onClose={() => setSettingsOpen(false)}
        onSave={saveSettings}
        onTest={testConnection}
        onTestEmail={testEmail}
        onRefreshSettings={refreshSettings}
        onNotify={notify}
        onSignOut={handleSignOut}
      />

      {toastRendered && toast !== null && (
        <div className={`toast${toastClosing ? ' is-closing' : ''}`} role="status">
          <Sparkles size={15} />
          <span>{toast}</span>
          <button type="button" onClick={() => setToast(null)} aria-label="Dismiss">
            <X size={14} />
          </button>
        </div>
      )}
    </div>
  );
}
