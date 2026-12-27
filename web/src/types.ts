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

export type Role = 'user' | 'assistant';

export interface Chat {
  id: string;
  title: string;
  goal: string;
  model: string;
  provider: string;
  created_at: string;
  updated_at: string;
  message_count?: number;
  preview?: string;
  model_available?: boolean;
}

export interface Attachment {
  id: string;
  name: string;
  mime: string;
  size: number;
  url: string;
  kind?: string;
  has_text?: boolean;
}

export interface ToolEvent {
  id: string;
  name: string;
  args: Record<string, unknown>;
  ok?: boolean;
  summary?: string;
  duration?: number;
  data?: {
    results?: Array<{ title: string; url: string; snippet?: string; engine?: string }>;
    url?: string;
    title?: string;
    files?: Array<{ name: string; path: string; url: string }>;
    exit_code?: number;
    stdout?: string;
    stderr?: string;
    query?: string;
    content?: string;
    goal?: string;
    task?: {
      id?: string;
      title?: string;
      detail?: string;
      status?: string;
    };
    tasks?: Array<{ id: string; title: string; detail?: string; status: string }>;
    set_id?: string;
    questions?: ClarifyingQuestion[];
    awaiting_user?: boolean;
    session_id?: string;
    snapshot_generation?: number;
    truncated?: boolean;
  };
  status?: 'running' | 'done';
}

export type VersionSource = 'original' | 'edit' | 'regenerate' | 'draft';
export type VersionStatus = 'complete' | 'streaming' | 'error' | 'interrupted' | 'awaiting_user';

/** One choice in a clarifying question. */
export interface QuestionOption {
  id: string;
  label: string;
  description?: string;
}

/** One question in an `ask_questions` set. */
export interface ClarifyingQuestion {
  id: string;
  header?: string;
  question: string;
  options: QuestionOption[];
  allow_multiple?: boolean;
  allow_free_text?: boolean;
  required?: boolean;
}

/** Structured answer to one clarifying question (labels are a snapshot). */
export interface QuestionAnswer {
  question_id: string;
  selected_option_ids: string[];
  selected_labels?: string[];
  free_text: string;
}

export type QuestionSetStatus = 'pending' | 'answered' | 'discarded' | 'superseded';

/** A clarifying-question set stored on the assistant reply that asked it. */
export interface QuestionSet {
  id: string;
  status: QuestionSetStatus;
  questions: ClarifyingQuestion[];
  answers?: QuestionAnswer[];
}

/** The active branch's pending set, as returned by chat endpoints. */
export interface PendingQuestions {
  id: string;
  set_id?: string;
  message_id?: string;
  node_id?: string;
  status?: QuestionSetStatus;
  questions: ClarifyingQuestion[];
}

export interface MessageVersion {
  id: string;
  message_id?: string;
  version: number;
  content: string;
  reasoning: string;
  tool_events: ToolEvent[];
  attachments: Attachment[];
  duration_ms?: number;
  status?: VersionStatus;
  source?: VersionSource;
  reply_to_version_id?: string;
  created_at?: string;
  model?: string;
  provider?: string;
  model_label?: string;
  finish_reason?: string;
  truncated?: boolean;
}

/** One branch rival of a message node (same parent), preview-only payload. */
export interface SiblingEntry {
  /** Tree node id (a message_versions id). */
  id: string;
  /** 1-based position among siblings, oldest first. */
  index: number;
  version?: number;
  content: string;
  preview: string;
  source?: VersionSource;
  status?: VersionStatus;
  created_at?: string;
  model?: string;
  provider?: string;
  model_label?: string;
  parent_version_id?: string;
}

export interface Message {
  id: string;
  chat_id?: string;
  role: Role;
  content: string;
  reasoning: string;
  tool_events: ToolEvent[];
  attachments: Attachment[];
  created_at: string;
  duration_ms?: number;
  seq?: number;
  status?: VersionStatus;
  error?: string;
  retry?: RetryStatus;
  versions?: MessageVersion[];
  active_version_id?: string;
  /** Tree node id of this exact version (same value as active_version_id). */
  node_id?: string;
  parent_version_id?: string;
  sibling_index?: number;
  sibling_count?: number;
  siblings?: SiblingEntry[];
  version?: number;
  model?: string;
  provider?: string;
  model_label?: string;
  finish_reason?: string;
  truncated?: boolean;
  /** Clarifying-question set this reply asked, if any. */
  questions?: QuestionSet | null;
  /** Structured answers this user reply gave to a clarifying-question set. */
  answers?: QuestionAnswer[] | null;
}

export interface RetryStatus {
  attempt: number;
  max_attempts: number;
  delay_ms: number;
  message?: string;
  code?: string;
  provider?: string;
}

export type TaskStatus = 'pending' | 'in_progress' | 'done' | 'blocked';

export interface TaskItem {
  id: string;
  chat_id: string;
  title: string;
  detail: string;
  status: TaskStatus;
  position: number;
  created_at: string;
  updated_at: string;
}

export interface FileItem {
  name: string;
  path: string;
  size: number;
  mtime: number;
  url: string;
  kind: 'outputs' | 'uploads';
  mime: string;
}

export type ProviderId = 'nim' | 'openrouter';

export interface ProviderAccount {
  id: string;
  provider: ProviderId;
  label: string;
  set: boolean;
  key_hint: string;
  base_url: string;
  zdr: boolean | null;
  enabled: boolean;
  is_default: boolean;
  source: 'stored' | 'legacy';
  model_count: number;
}

export interface ProviderInfo {
  id: ProviderId;
  label: string;
  short_label: string;
  available: boolean;
  key_hint: string;
  docs: string;
  accounts: ProviderAccount[];
}

export interface OpenRouterRouting {
  order: string[];
  only: string[];
  ignore: string[];
  allow_fallbacks: boolean;
}

export interface OpenRouterProvider {
  slug: string;
  name: string;
  headquarters?: string | null;
}

export interface CatalogModel {
  id: string; // catalog row id
  provider: ProviderId;
  model_id: string; // id sent to the provider API
  name: string; // display name
  enabled: boolean;
  is_default: boolean;
  source: 'default' | 'discovered' | 'custom';
  account_id: string;
  account_label?: string;
  account_missing?: boolean;
  context_length?: number;
}

export interface SandboxStatus {
  available: boolean;
  podman: boolean;
  image: boolean;
  image_name: string;
  mode: string;
  isolation?: 'dedicated' | 'partial' | 'development';
  warning?: string | null;
  storage_capped?: boolean;
  version?: string;
  detail: string;
}

/** Browser container health uses the same shape as the sandbox status. */
export type BrowserStatus = SandboxStatus & {
  enabled?: boolean;
  running?: boolean;
  cdp_port?: number;
};

export interface SettingsSnapshot {
  provider: 'auto' | 'nim' | 'openrouter';
  providers: ProviderInfo[];
  provider_accounts: ProviderAccount[];
  models: CatalogModel[];
  default_model: CatalogModel | null;
  custom_models: Array<{ id: string; name: string; model_id: string }>;
  keys: {
    nim: { set: boolean; hint: string };
    openrouter: { set: boolean; hint: string };
    github: { set: boolean; hint: string };
    gitlab: { set: boolean; hint: string };
  };
  user_name: string;
  assistant_name: string;
  temperature: number;
  custom_instructions: string;
  custom_model_id: string;
  openrouter_routing: OpenRouterRouting;
  max_tool_steps: number;
  sandbox: SandboxStatus;
  browser: BrowserStatus;
  paths: { uploads: string; outputs: string; data: string };
  searxng_url: string;
  auth_required: boolean;
  email: {
    configured: boolean;
    provider: string;
    mailbox_id: string;
    address: string;
    key_hint: string;
    signature: string;
  };
}

export interface CustomModel {
  id: string;
  name: string;
  model_id: string;
}

export interface StreamEvent {
  type: string;
  seq?: number;
  [key: string]: unknown;
}

export interface ActiveRun {
  message_id: string;
  seq: number;
  status: string;
}

export interface ChatPage {
  chat: Chat;
  messages: Message[];
  tasks: TaskItem[];
  next_before?: string | null;
  active_run?: ActiveRun | null;
  leaf_node_id?: string;
  pending_questions?: PendingQuestions | null;
}
