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

import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, Sparkles, X } from 'lucide-react';
import { App as NativeApp } from '@capacitor/app';
import { ApiError, api, stopChatRun, uploadFile, type FileTarget } from './api';
import {
  IS_NATIVE,
  forgetToken,
  getServerUrl,
  isConfigured,
  rememberToken,
  saveServerUrl,
} from './server';
import type {
  Attachment,
  Chat,
  Message,
  PendingQuestions,
  QuestionAnswer,
  SettingsSnapshot,
  TaskItem,
  TaskStatus,
} from './types';
import Sidebar from './components/Sidebar';
import Welcome from './components/Welcome';
import ChatView from './components/ChatView';
import ChatHeader from './components/ChatHeader';
import ComposerDock from './components/ComposerDock';
import TasksPanel from './components/TasksPanel';
import FilePreview from './components/FilePreview';
import SettingsDialog, { type SettingsPatch, type TestResult } from './components/SettingsDialog';
import Login from './components/Login';
import Connect from './components/Connect';
import { Brandmark } from './components/Brandmark';
import useChatHistory from './useChatHistory';
import useAvailableModels, { type SelectedModel } from './useAvailableModels';
import useChats from './useChats';
import useFiles from './useFiles';
import useStream from './useStream';
import useToast from './useToast';
import useSidebarDrag from './useSidebarDrag';
import { formatOptimisticAnswers, resolvePendingQuestions, type BeginStream } from './streamHelpers';
import { PerfWrap, installNexusPerf, perfEnabled } from './perf';

type Boot = 'loading' | 'login' | 'ready' | 'error';

const MOBILE_QUERY = '(max-width: 900px)';

export default function App() {
  const [boot, setBoot] = useState<Boot>('loading');
  const [bootError, setBootError] = useState('');
  const [connected, setConnected] = useState<boolean | null>(null);
  const [settings, setSettings] = useState<SettingsSnapshot | null>(null);
  const [selectedModel, setSelectedModel] = useState<SelectedModel | null>(null);
  const [staleModelNotice, setStaleModelNotice] = useState<string | null>(null);
  const [searxngOk, setSearxngOk] = useState<boolean | null>(null);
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
  const [preview, setPreview] = useState<FileTarget | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const appRef = useRef<HTMLDivElement>(null);
  const sidebarRef = useRef<HTMLDivElement>(null);
  const beginStreamRef = useRef<BeginStream | null>(null);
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
  const { defaultUsable, availableModels, toSelectedModel, evaluateStaleModelNotice } =
    useAvailableModels({ settings, selectedModel, setSelectedModel });
  const { toast, toastRendered, toastClosing, setToast, notify } = useToast();
  const { files, fileKind, loadingFiles, fetchFiles, changeFileKind, setFiles } = useFiles({
    notify,
  });
  const {
    chats,
    activeChat,
    setChats,
    setActiveChat,
    activeIdRef,
    chatLoadRef,
    loadChatRef,
    refreshChats,
    loadChat,
    deleteChat: removeChat,
    createChat,
  } = useChats({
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
  });
  const { abortRef, streamingIdRef, streamRunRef, clearReconnectTimer, startStream, stopStream } =
    useStream({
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
    });
  useSidebarDrag({ appRef, sidebarRef, sidebarOpen, setSidebarOpen });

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

  useEffect(() => {
    const media = window.matchMedia(MOBILE_QUERY);
    const handle = () => setIsMobile(media.matches);
    media.addEventListener('change', handle);
    return () => media.removeEventListener('change', handle);
  }, []);

  const [reduceMotion, setReduceMotion] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const handle = () => setReduceMotion(mq.matches);
    mq.addEventListener('change', handle);
    handle();
    return () => mq.removeEventListener('change', handle);
  }, []);

  useEffect(() => {
    if (boot === 'ready') window.setTimeout(() => inputRef.current?.focus(), 80);
  }, [boot]);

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
        const health = await api<{
          searxng: boolean;
          sandbox: SettingsSnapshot['sandbox'];
          browser: SettingsSnapshot['browser'];
        }>('/api/health');
        setSearxngOk(health.searxng);
        setSettings((previous) =>
          previous ? { ...previous, sandbox: health.sandbox, browser: health.browser } : previous
        );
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
        chat = await createChat(
          selectedModel?.model_id ?? defaultUsable?.model_id,
          selectedModel?.provider ?? defaultUsable?.provider
        );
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

  const deleteChat = (id: string) => removeChat(id, resetToNew);

  // Files are scoped to a chat. Refresh when switching chats while the file
  // panel is open so the list never shows another conversation's files.
  useEffect(() => {
    if (panel === null || panelTab !== 'files') return;
    void fetchFiles(fileKind, activeChat?.id);
  }, [activeChat?.id, fetchFiles, fileKind, panel, panelTab]);

  const openPanel = (tab: 'tasks' | 'files') => {
    if (panel === tab) {
      setPanel(null);
      return;
    }
    setPanel(tab);
    setPanelTab(tab);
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
  const handleModelChange = (key: string) => {
    const m = availableModels.find((model) => model.id === key);
    setSelectedModel(m ?? null);
  };
  const handleSend = () => void send();
  const handleUpload = (uploaded: FileList | File[]) => void upload(uploaded);
  const handleRemoveAttachment = (id: string) =>
    setDraftAttachments((previous) => previous.filter((attachment) => attachment.id !== id));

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
        <ChatHeader
          isMobile={isMobile}
          sidebarOpen={sidebarOpen}
          title={activeChat?.title}
          panel={panel}
          taskCount={taskCount}
          onToggleSidebar={toggleSidebar}
          onNewChat={() => void resetToNew()}
          onOpenPanel={openPanel}
        />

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
            <ComposerDock
              docked
              staleModelNotice={staleModelNotice}
              value={draft}
              onChange={setDraft}
              attachments={draftAttachments}
              uploading={uploading}
              streaming={streaming}
              providerReady={providerReady}
              models={availableModels}
              selectedModel={selectedModel}
              onModelChange={handleModelChange}
              onSend={handleSend}
              onStop={stopStream}
              onUpload={handleUpload}
              onRemoveAttachment={handleRemoveAttachment}
              onOpenSettings={() => setSettingsOpen(true)}
              inputRef={inputRef}
              disabled={Boolean(pendingQuestions)}
            />
          </>
        ) : (
          <div className="landing">
            <Welcome userName={settings?.user_name || 'there'} onPick={pickSuggestion} />
            <ComposerDock
              value={draft}
              onChange={setDraft}
              attachments={draftAttachments}
              uploading={uploading}
              streaming={streaming}
              providerReady={providerReady}
              models={availableModels}
              selectedModel={selectedModel}
              onModelChange={handleModelChange}
              onSend={handleSend}
              onStop={stopStream}
              onUpload={handleUpload}
              onRemoveAttachment={handleRemoveAttachment}
              onOpenSettings={() => setSettingsOpen(true)}
              inputRef={inputRef}
              disabled={Boolean(pendingQuestions)}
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
        onRefreshFiles={() => void fetchFiles(fileKind, activeChat?.id)}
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
