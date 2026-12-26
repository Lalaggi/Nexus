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
import { ApiError, api, stopChatRun, streamRequest, uploadFile, type FileTarget } from './api';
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
  CatalogModel,
  Chat,
  FileItem,
  Message,
  PendingQuestions,
  QuestionAnswer,
  QuestionSet,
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
import { PerfWrap, installNexusPerf, perfEnabled } from './perf';

type Boot = 'loading' | 'login' | 'ready' | 'error';

const MOBILE_QUERY = '(max-width: 900px)';

// Reconnect backoff for a stream that dropped while the app was frozen. The
// backend run keeps going, so this only controls how quickly the UI catches up.
const RECONNECT_DELAYS = [800, 1600, 3000, 6000, 10000];

interface StreamRun {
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

interface BeginStreamOptions {
  userLocalId?: string;
  serverId?: string;
  /** Keep the existing text on `meta` (used when continuing a reply). */
  preserveOnMeta?: boolean;
}

type BeginStream = (
  chatId: string,
  targetId: string,
  options?: BeginStreamOptions
) => StreamRun;

/** Map backend run statuses onto the status stored on a message row. */
function messageStatus(raw: unknown, fallback: Message['status']): Message['status'] {
  const value = String(raw ?? '');
  if (value === 'running' || value === 'streaming') return 'streaming';
  if (value === 'done' || value === 'cancelled' || value === 'complete') return 'complete';
  if (value === 'error' || value === 'interrupted' || value === 'awaiting_user') return value;
  return fallback;
}

/** Pending set from a page payload, falling back to the loaded messages. */
function resolvePendingQuestions(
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
function formatOptimisticAnswers(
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
function mergeServerTail(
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
  const [uploading, setUploading] = useState(false);
  const [pendingQuestions, setPendingQuestions] = useState<PendingQuestions | null>(null);
  const [questionSubmitting, setQuestionSubmitting] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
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
  const abortRef = useRef<AbortController | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const streamingIdRef = useRef<string | null>(null);
  const streamRunRef = useRef<StreamRun | null>(null);
  const beginStreamRef = useRef<BeginStream | null>(null);
  const reconnectStreamRef = useRef<() => Promise<void>>(async () => {});
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectInFlightRef = useRef(false);
  const chatLoadRef = useRef(0);
  const branchSwitcherCloseFnsRef = useRef(new Set<() => void>());

  // Perf harness (TODO item 6): collectors stay off unless ?perf=1 /
  // localStorage nexus.perf=1; see web/src/perf.ts.
  useEffect(() => {
    if (perfEnabled()) installNexusPerf();
  }, []);

  const registerBranchSwitcherClose = useCallback((closeFn: () => void) => {
    const closeFns = branchSwitcherCloseFnsRef.current;
    closeFns.add(closeFn);
    return () => {
      closeFns.delete(closeFn);
    };
  }, []);

  // A model is only offerable when its provider has an enabled key and, if it
  // is bound to a specific account, that account still exists and is enabled.
  // Otherwise the backend rejects the turn with a 400 after the user has
  // already typed a prompt.
  const modelUsable = useCallback(
    (m: CatalogModel): boolean => {
      if (!m.enabled) return false;
      const provider = settings?.providers.find((p) => p.id === m.provider);
      if (!provider?.available) return false;
      if (m.account_missing) return false;
      if (m.account_id && !provider.accounts.some((a) => a.id === m.account_id && a.enabled)) {
        return false;
      }
      return true;
    },
    [settings]
  );

  const usableModels = useMemo(
    () => (settings ? settings.models.filter((m) => modelUsable(m)) : []),
    [settings, modelUsable]
  );

  const defaultUsable = useMemo(() => {
    if (!settings) return undefined;
    const stored = settings.default_model;
    if (stored && usableModels.some((m) => m.id === stored.id)) return stored;
    return usableModels[0];
  }, [settings, usableModels]);

  const availableModels = useMemo(() => {
    // Only models that can actually run appear in the composer picker; the
    // usable default is listed first, then the rest alphabetically.
    const models: Array<{ id: string; name: string; provider: string; model_id: string }> = [];
    if (defaultUsable) {
      models.push({
        id: `${defaultUsable.provider}:${defaultUsable.model_id}`,
        name: defaultUsable.name,
        provider: defaultUsable.provider,
        model_id: defaultUsable.model_id,
      });
    }
    for (const m of [...usableModels].sort((a, b) => a.name.localeCompare(b.name))) {
      if (defaultUsable && m.id === defaultUsable.id) continue;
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
  }, [defaultUsable, usableModels]);

  const toSelectedModel = useCallback(
    (m: { provider: string; model_id: string; name: string } | undefined | null) => {
      if (!m) return null;
      return {
        id: `${m.provider}:${m.model_id}`,
        provider: m.provider,
        model_id: m.model_id,
        name: m.name,
      };
    },
    []
  );

  // True when the active chat's stored model is no longer enabled in the
  // catalog. Re-evaluated whenever settings (and thus the catalog) change so
  // the notice stays accurate mid-session instead of only at chat load.
  const evaluateStaleModelNotice = useCallback(
    (chat: Chat | null, settings: SettingsSnapshot | null): string | null => {
      if (!chat || !chat.model || !settings) return null;
      const entry = settings.models.find(
        (m) => m.model_id === chat.model && (!chat.provider || m.provider === chat.provider)
      );
      if (!entry || !entry.enabled) {
        return `The stored model (${chat.model}) is no longer enabled — replies will use the default.`;
      }
      if (!modelUsable(entry)) {
        return `The stored model (${chat.model}) has no usable API key — replies will use ${
          defaultUsable?.name ?? 'the default model'
        }.`;
      }
      return null;
    },
    [defaultUsable, modelUsable]
  );
  // Keep the composer's model selection in sync with the enabled catalog. If
  // the currently selected model is disabled or removed while a chat is open,
  // fall back to the default so the picker never shows a blank selection and
  // sends always use an enabled model.
  useEffect(() => {
    if (!settings) return;
    const stillAvailable = availableModels.some((m) => m.id === selectedModel?.id);
    if (selectedModel && !stillAvailable) {
      setSelectedModel(toSelectedModel(defaultUsable));
    }
  }, [availableModels, selectedModel, settings, toSelectedModel, defaultUsable]);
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
    if (branchSwitcherCloseFnsRef.current.size > 0) {
      branchSwitcherCloseFnsRef.current.forEach((close) => close());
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

  const toggleSidebar = useCallback(() => {
    if (!sidebarOpen) void refreshChats();
    setSidebarOpen((value) => !value);
  }, [refreshChats, sidebarOpen]);

  const resetToNew = useCallback(() => {
    chatLoadRef.current += 1;
    clearReconnectTimer();
    const run = streamRunRef.current;
    if (run) run.finished = true;
    streamRunRef.current = null;
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    const id = activeIdRef.current;
    if (id) void stopChatRun(id).catch(() => {});
    setStreaming(false);
    setReconnecting(false);
    setPendingQuestions(null);
    setQuestionSubmitting(false);
    streamingIdRef.current = null;
    setActiveChat(null);
    activeIdRef.current = null;
    resetHistory();
    setTasks([]);
    setGoal('');
    setDraft('');
    setDraftAttachments([]);
    setSelectedModel(toSelectedModel(defaultUsable));
    setPanel(null);
    setPreview(null);
    setFiles([]);
    window.history.pushState({}, '', '/');
    window.setTimeout(() => inputRef.current?.focus(), 50);
  }, [clearReconnectTimer, defaultUsable, resetHistory, toSelectedModel]);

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

  // Every generation (send, regenerate, edit-resend) uses the model
  // currently selected in the composer. The chat's stored model only
  // re-seeds that selection when a chat is opened; sends persist the
  // selection back to the chat, regenerates/edits do not.
  const composerModelBody = () => {
    const selectedModelId = selectedModel?.id;
    const selected =
      selectedModel ||
      settings?.models.find((m) => `${m.provider}:${m.model_id}` === selectedModelId);
    return {
      model: selected?.model_id ?? selectedModel?.model_id ?? defaultUsable?.model_id ?? '',
      provider: selected?.provider ?? selectedModel?.provider ?? settings?.provider ?? 'auto',
    };
  };

  const send = async () => {
    const content = draft.trim();
    if ((!content && draftAttachments.length === 0) || streaming || uploading) return;
    let chat = activeChat;
    if (!chat) {
      try {
        chat = await api<Chat>('/api/chats', {
          method: 'POST',
          body: JSON.stringify({
            title: 'New chat',
            model: selectedModel?.model_id ?? defaultUsable?.model_id,
            provider: selectedModel?.provider ?? defaultUsable?.provider,
          }),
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
    // The composer is locked while questions are pending, so this is only a
    // safety net: the backend supersedes the pending set on a plain send.
    setPendingQuestions(null);
    setDraft('');
    setDraftAttachments([]);
    startStream(
      chat.id,
      `/api/chats/${chat.id}/messages`,
      'POST',
      {
        content,
        attachment_ids: attachments.map((attachment) => attachment.id),
        ...composerModelBody(),
      },
      localUserId
    );
  };

  const regenerate = () => {
    if (!activeChat || streaming) return;
    // Leaf only: the last message on the active path. If it is an assistant
    // reply, stream the new sibling into that row; if it is a user message
    // with no reply yet, a placeholder is appended instead.
    const last = messages[messages.length - 1];
    if (!last) return;
    // Regenerating the asking reply discards its questions (backend too).
    setPendingQuestions(null);
    setStreaming(true);
    startStream(
      activeChat.id,
      `/api/chats/${activeChat.id}/regenerate`,
      'POST',
      composerModelBody(),
      undefined,
      last.role === 'assistant' ? last.id : undefined
    );
  };

  const editResend = (message: Message, content: string, attachments: Attachment[]) => {
    if (!activeChat || streaming) return;
    const trimmed = content.trim();
    if (!trimmed && attachments.length === 0) return;
    const nodeId = message.node_id || message.active_version_id;
    if (!nodeId) {
      notify('This message has not been saved yet.');
      return;
    }
    const index = messages.findIndex((m) => m.id === message.id);
    if (index < 0) return;
    const following = messages[index + 1];
    const followingAssistant =
      following?.role === 'assistant' ? following : undefined;
    // Rewinding past the asking reply discards its questions.
    setPendingQuestions(null);
    // Optimistic rewind: replace the prompt, drop everything after it, and
    // either clear the following reply row in place (the server reuses that
    // slot for the new branch reply) or let startStream append a placeholder.
    setMessages((previous) => {
      const i = previous.findIndex((m) => m.id === message.id);
      if (i < 0) return previous;
      const editedUser: Message = { ...previous[i], content: trimmed, attachments };
      if (followingAssistant) {
        return [
          ...previous.slice(0, i),
          editedUser,
          {
            ...followingAssistant,
            content: '',
            reasoning: '',
            tool_events: [],
            status: 'streaming',
            error: undefined,
            retry: undefined,
          },
        ];
      }
      return [...previous.slice(0, i), editedUser];
    });
    startStream(
      activeChat.id,
      `/api/chats/${activeChat.id}/nodes/${nodeId}/edit-resend`,
      'POST',
      {
        content: trimmed,
        attachment_ids: attachments.map((attachment) => attachment.id),
        ...composerModelBody(),
      },
      undefined,
      followingAssistant?.id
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
      messageId,
      true
    );
  };

  const answerQuestions = (answers: QuestionAnswer[]) => {
    const pending = pendingQuestions;
    const chat = activeChat;
    if (!pending || !chat || streaming || questionSubmitting) return;
    const setId = pending.id;
    const localUserId = `local-u-${Date.now()}`;
    const optimistic: Message = {
      id: localUserId,
      role: 'user',
      content: formatOptimisticAnswers(pending.questions, answers),
      reasoning: '',
      tool_events: [],
      attachments: [],
      created_at: new Date().toISOString(),
      answers,
    };
    setMessages((previous) => [
      ...previous.map((message) =>
        message.questions?.id === setId && message.questions
          ? {
              ...message,
              questions: { ...message.questions, status: 'answered' as const, answers },
              status: message.status === 'awaiting_user' ? ('complete' as const) : message.status,
            }
          : message
      ),
      optimistic,
    ]);
    setPendingQuestions(null);
    setQuestionSubmitting(true);
    startStream(
      chat.id,
      `/api/chats/${chat.id}/questions/${encodeURIComponent(setId)}/answer`,
      'POST',
      {
        answers: answers.map((answer) => ({
          question_id: answer.question_id,
          selected_option_ids: answer.selected_option_ids,
          free_text: answer.free_text,
        })),
        ...composerModelBody(),
      },
      localUserId
    );
    setQuestionSubmitting(false);
  };

  const discardQuestions = async () => {
    const pending = pendingQuestions;
    const chat = activeChat;
    if (!pending || !chat) return;
    const setId = pending.id;
    setPendingQuestions(null);
    setMessages((previous) =>
      previous.map((message) =>
        message.questions?.id === setId && message.questions
          ? {
              ...message,
              questions: { ...message.questions, status: 'discarded' as const },
              status: message.status === 'awaiting_user' ? ('complete' as const) : message.status,
            }
          : message
      )
    );
    try {
      await api(`/api/chats/${chat.id}/questions/${encodeURIComponent(setId)}/discard`, {
        method: 'POST',
      });
    } catch (error) {
      // Put the card back exactly as it was; the draft answers are still in
      // session storage, so nothing the user tapped is lost.
      setPendingQuestions(pending);
      setMessages((previous) =>
        previous.map((message) =>
          message.questions?.id === setId && message.questions
            ? {
                ...message,
                questions: { ...message.questions, status: 'pending' as const },
                status: 'awaiting_user' as const,
              }
            : message
        )
      );
      notify(error instanceof Error ? error.message : 'Could not dismiss the questions.');
    }
  };

  const handleSwitchBranch = async (_direction: 'next' | 'prev', nodeId: string) => {
    // Branch switching is disabled while a run is active (the switcher is
    // disabled too), so the returned path can simply replace the loaded one.
    if (!activeChat || streaming) return;
    try {
      const data = await api<{
        messages: Message[];
        next_before?: string | null;
        leaf_node_id?: string;
        pending_questions?: PendingQuestions | null;
      }>(`/api/chats/${activeChat.id}/switch-branch`, {
        method: 'POST',
        body: JSON.stringify({
          node_id: nodeId,
          limit: Math.min(100, Math.max(24, messages.length)),
        }),
      });
      resetHistory({
        chat: activeChat,
        tasks,
        messages: data.messages ?? [],
        next_before: data.next_before ?? null,
      });
      setPendingQuestions(resolvePendingQuestions(data.pending_questions, data.messages ?? []));
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not switch branches.');
    }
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

  const testEmail = async (apiKey?: string, mailboxId?: string): Promise<TestResult> => {
    const body: Record<string, string> = {};
    if (apiKey) body.api_key = apiKey;
    if (mailboxId) body.mailbox_id = mailboxId;
    return api<TestResult>('/api/settings/email/test', {
      method: 'POST',
      body: JSON.stringify(body),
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

  // Stable delegates for the memoised ChatView/Sidebar subtrees. The draft
  // lives in App state, so every keystroke re-renders App; the closures
  // above are recreated each render and would defeat MessageView's memo
  // (measured: every mounted message re-rendered and re-parsed its Markdown
  // on every keystroke — see TODO item 6). These wrappers keep one identity
  // per mount and always call the latest closure, the same ref-mirror
  // pattern as loadChatRef/beginStreamRef above.
  const latestActionsRef = useRef({
    regenerate,
    editResend,
    continueMessage,
    answerQuestions,
    discardQuestions,
    handleSwitchBranch,
    deleteChat,
  });
  latestActionsRef.current = {
    regenerate,
    editResend,
    continueMessage,
    answerQuestions,
    discardQuestions,
    handleSwitchBranch,
    deleteChat,
  };
  const stableRegenerate = useCallback(() => latestActionsRef.current.regenerate(), []);
  const stableEditResend = useCallback(
    (message: Message, content: string, attachments: Attachment[]) =>
      latestActionsRef.current.editResend(message, content, attachments),
    []
  );
  const stableContinueMessage = useCallback(
    (messageId: string) => latestActionsRef.current.continueMessage(messageId),
    []
  );
  const stableAnswerQuestions = useCallback(
    (answers: QuestionAnswer[]) => latestActionsRef.current.answerQuestions(answers),
    []
  );
  const stableDiscardQuestions = useCallback(
    () => latestActionsRef.current.discardQuestions(),
    []
  );
  const stableSwitchBranch = useCallback(
    (direction: 'next' | 'prev', nodeId: string) => {
      void latestActionsRef.current.handleSwitchBranch(direction, nodeId);
    },
    []
  );
  const stableDeleteChat = useCallback(
    (id: string) => {
      void latestActionsRef.current.deleteChat(id);
    },
    []
  );
  const stableLoadChat = useCallback(
    (id: string) => {
      void loadChat(id);
    },
    [loadChat]
  );
  const stableRefreshChats = useCallback(() => {
    void refreshChats();
  }, [refreshChats]);
  const stableOpenSettings = useCallback(() => setSettingsOpen(true), []);
  const stableCloseSidebar = useCallback(() => setSidebarOpen(false), []);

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
      <PerfWrap id="Sidebar">
        <Sidebar
          ref={sidebarRef}
          chats={chats}
          activeId={activeChat?.id ?? null}
          settings={settings}
          onSelect={stableLoadChat}
          onNew={resetToNew}
          onDelete={stableDeleteChat}
          onRefresh={stableRefreshChats}
          onSettings={stableOpenSettings}
          onCollapse={stableCloseSidebar}
        />
      </PerfWrap>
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
            <PerfWrap id="ChatView">
              <ChatView
                key={activeChat?.id}
                messages={messages}
                streaming={streaming}
                reconnecting={reconnecting}
                streamingMessageId={streamingIdRef.current}
                historyBefore={historyBefore}
                historyStatus={historyStatus}
                onLoadOlder={loadOlder}
                onRegenerate={stableRegenerate}
                onEditResend={stableEditResend}
                onOpenFile={setPreview}
                onSwitchBranch={stableSwitchBranch}
                onContinue={stableContinueMessage}
                pendingQuestions={pendingQuestions}
                questionSubmitting={questionSubmitting}
                onAnswerQuestions={stableAnswerQuestions}
                onDiscardQuestions={stableDiscardQuestions}
                onCloseBranchSwitchers={registerBranchSwitcherClose}
              />
            </PerfWrap>
            <div className="composer-dock">
              {staleModelNotice && (
                <div className="composer-warning" role="status">
                  <AlertCircle size={14} />
                  <span>{staleModelNotice}</span>
                </div>
              )}
              <PerfWrap id="Composer">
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
                  disabled={Boolean(pendingQuestions)}
                />
              </PerfWrap>
            </div>
          </>
        ) : (
          <div className="landing">
            <Welcome userName={settings?.user_name || 'there'} onPick={pickSuggestion} />
            <PerfWrap id="Composer">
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
                disabled={Boolean(pendingQuestions)}
              />
            </PerfWrap>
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
