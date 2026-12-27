import {
  FilePlus2,
  FileText,
  FolderTree,
  Globe2,
  HelpCircle,
  ListTodo,
  MousePointerClick,
  Search,
  Target,
  TerminalSquare,
  Wrench,
} from 'lucide-react';
import type { ToolEvent } from '../../types';
import { hostOf } from '../../api';

export type GroupKind =
  | 'goal'
  | 'tasks'
  | 'search'
  | 'fetch'
  | 'write'
  | 'read'
  | 'list'
  | 'code'
  | 'browser'
  | 'questions'
  | 'other';

export interface Group {
  key: string;
  kind: GroupKind;
  events: ToolEvent[];
}

const KIND_ORDER: Record<string, GroupKind> = {
  set_goal: 'goal',
  task_create: 'tasks',
  task_update: 'tasks',
  task_list: 'tasks',
  web_search: 'search',
  web_fetch: 'fetch',
  write_file: 'write',
  read_file: 'read',
  list_files: 'list',
  sandbox: 'code',
  browser_open: 'browser',
  browser_snapshot: 'browser',
  browser_read_page: 'browser',
  browser_click: 'browser',
  browser_fill: 'browser',
  browser_type: 'browser',
  browser_fill_form: 'browser',
  browser_select_option: 'browser',
  browser_press_key: 'browser',
  browser_scroll: 'browser',
  browser_wait_for: 'browser',
  browser_navigate: 'browser',
  browser_close: 'browser',
  ask_questions: 'questions',
};

export function kindOf(event: ToolEvent): GroupKind {
  return KIND_ORDER[event.name] ?? 'other';
}

export function iconFor(kind: GroupKind) {
  switch (kind) {
    case 'goal':
      return <Target size={14} />;
    case 'tasks':
      return <ListTodo size={14} />;
    case 'search':
      return <Search size={14} />;
    case 'fetch':
      return <Globe2 size={14} />;
    case 'write':
      return <FilePlus2 size={14} />;
    case 'read':
      return <FileText size={14} />;
    case 'list':
      return <FolderTree size={14} />;
    case 'code':
      return <TerminalSquare size={14} />;
    case 'browser':
      return <MousePointerClick size={14} />;
    case 'questions':
      return <HelpCircle size={14} />;
    default:
      return <Wrench size={14} />;
  }
}

export function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : pluralForm}`;
}

export function formatDuration(ms?: number): string {
  if (!ms || ms < 0) return '';
  const seconds = ms / 1000;
  if (seconds < 1) return 'under a second';
  if (seconds < 60) {
    const rounded = Math.round(seconds);
    return `${rounded} second${rounded === 1 ? '' : 's'}`;
  }
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return `${minutes}m ${rest}s`;
}

export function groupEvents(events: ToolEvent[]): Group[] {
  const groups: Group[] = [];
  for (const event of events) {
    const kind = kindOf(event);
    const last = groups[groups.length - 1];
    if (last && last.kind === kind) {
      last.events.push(event);
    } else {
      groups.push({ key: `${kind}-${event.id || groups.length}`, kind, events: [event] });
    }
  }
  return groups;
}

export function totalDuration(events: ToolEvent[]): number {
  return events.reduce((total, event) => total + (event.duration || 0), 0);
}

export function groupTitle(group: Group): string {
  const { kind, events } = group;
  const count = events.length;
  switch (kind) {
    case 'goal':
      return count === 1 ? 'Set goal' : `${count} goals`;
    case 'tasks': {
      const created = events.filter((event) => event.name === 'task_create').length;
      const updated = events.filter((event) => event.name === 'task_update').length;
      if (created && updated) return `Created ${created} & updated ${updated} tasks`;
      if (created) return `Created ${plural(created, 'task')}`;
      if (updated) return `Updated ${plural(updated, 'task')}`;
      return 'Checked tasks';
    }
    case 'search':
      return count === 1 ? 'Searched the web' : `Searched the web ${count} times`;
    case 'fetch':
      return count === 1 ? 'Read 1 web page' : `Read ${count} web pages`;
    case 'write':
      return count === 1 ? 'Wrote 1 file' : `Wrote ${count} files`;
    case 'read':
      return count === 1 ? 'Read 1 file' : `Read ${count} files`;
    case 'list':
      return count === 1 ? 'Listed files' : `Listed files ${count} times`;
    case 'code':
      return count === 1 ? 'Ran a command' : `Ran ${count} commands`;
    case 'browser':
      return count === 1 ? 'Used the browser' : `Used the browser ${count} times`;
    case 'questions':
      return count === 1 ? 'Asked clarifying questions' : `Asked questions ${count} times`;
    default: {
      const name = events[0]?.name ?? 'Tool';
      return count === 1 ? name : `${name} ×${count}`;
    }
  }
}

export function groupPreview(group: Group): string {
  const first = group.events[0];
  const args = first?.args || {};
  switch (group.kind) {
    case 'goal':
      return String(args.goal ?? first?.data?.goal ?? '').slice(0, 110);
    case 'tasks':
      return String(
        first?.data?.task?.title ??
          args.title ??
          (group.events.length > 1 ? `${group.events.length} changes` : '')
      ).slice(0, 110);
    case 'search':
      return group.events
        .map((event) => String(event.data?.query ?? event.args?.query ?? ''))
        .filter(Boolean)
        .join(' · ')
        .slice(0, 110);
    case 'fetch':
      return group.events
        .map((event) => hostOf(String(event.data?.url ?? event.args?.url ?? '')))
        .filter(Boolean)
        .join(' · ')
        .slice(0, 110);
    case 'write':
      return group.events
        .map((event) => String(event.data?.files?.[0]?.name ?? event.args?.path ?? ''))
        .filter(Boolean)
        .join(', ')
        .slice(0, 110);
    case 'read':
      return group.events
        .map((event) => String(event.data?.files?.[0]?.name ?? event.args?.path ?? ''))
        .filter(Boolean)
        .join(', ')
        .slice(0, 110);
    case 'code': {
      const command = String(first?.args?.command ?? first?.args?.code ?? '').trim();
      if (!command) return '';
      const line = command.split('\n').find((part) => part.trim()) ?? command;
      return line.slice(0, 110);
    }
    case 'browser': {
      const url = String(first?.data?.url ?? first?.args?.url ?? '');
      const title = String(first?.data?.title ?? '');
      return (title || hostOf(url) || first?.summary || '').slice(0, 110);
    }
    case 'questions': {
      const list = (first?.data?.questions ?? first?.args?.questions) as
        | Array<{ question?: string }>
        | undefined;
      return String(list?.[0]?.question ?? first?.summary ?? '').slice(0, 110);
    }
    default:
      return String(first?.summary ?? '').slice(0, 110);
  }
}
