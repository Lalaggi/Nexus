import { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  Check,
  ChevronDown,
  ExternalLink,
  FileText,
  Globe2,
  Loader2,
} from 'lucide-react';
import type { ToolEvent } from '../../types';
import { fileTargetFromHref, hostOf, type FileTarget } from '../../api';
import { openExternal } from '../../server';
import {
  groupPreview,
  groupTitle,
  iconFor,
  totalDuration,
  type Group,
} from './grouping';

function GroupStatus({ events }: { events: ToolEvent[] }) {
  if (events.some((event) => event.status === 'running')) {
    return <Loader2 size={13} className="spin work-status" />;
  }
  if (events.some((event) => event.ok === false)) {
    return <AlertCircle size={13} className="tool-error work-status" />;
  }
  return <Check size={13} className="tool-ok work-status" />;
}

function FileLinks({
  files,
  onOpenFile,
}: {
  files?: Array<{ name: string; path: string; url: string }>;
  onOpenFile?: (file: FileTarget) => void;
}) {
  if (!files?.length) return null;
  return (
    <div className="tool-files">
      {files.map((file) => {
        const target = fileTargetFromHref(file.url);
        // A failed tool used to fabricate {name: "file", path: "", url: ""},
        // which rendered as a bogus extra chip. Ignore empty entries.
        if (!file.path && !file.url) return null;
        return (
          <button
            key={file.path || file.name}
            type="button"
            className="file-chip"
            onClick={() => target && onOpenFile?.(target)}
          >
            <FileText size={14} />
            <span>{file.name}</span>
          </button>
        );
      })}
    </div>
  );
}

function StatusDot({ status }: { status?: string }) {
  const value = status || 'pending';
  return <span className={`task-dot ${value}`} title={value} />;
}

function GoalBody({ event }: { event: ToolEvent }) {
  const goal = String(event.data?.goal ?? event.args?.goal ?? event.summary ?? '');
  if (!goal) return null;
  return <div className="work-text">{goal}</div>;
}

function TasksBody({
  events,
  taskTitles,
}: {
  events: ToolEvent[];
  taskTitles: Map<string, string>;
}) {
  const entries: Array<{ key: string; title: string; status?: string; detail?: string }> = [];
  for (const event of events) {
    if (event.name === 'task_list') {
      for (const task of event.data?.tasks ?? []) {
        entries.push({
          key: `list-${task.id}`,
          title: task.title,
          status: task.status,
          detail: task.detail,
        });
      }
      continue;
    }
    const task = event.data?.task;
    const id = String(task?.id ?? event.args?.task_id ?? '');
    const title = String(
      task?.title ??
        event.args?.title ??
        taskTitles.get(id) ??
        (id ? `Task ${id}` : (event.summary ?? 'Task'))
    );
    entries.push({
      key: event.id,
      title,
      status: String(
        task?.status ?? event.args?.status ?? (event.name === 'task_create' ? 'pending' : '')
      ),
      detail: String(task?.detail ?? event.args?.detail ?? ''),
    });
  }
  if (!entries.length)
    return <div className="work-text muted">{events.map((e) => e.summary).join(' · ')}</div>;
  return (
    <ul className="work-tasks">
      {entries.map((entry) => (
        <li key={entry.key}>
          <StatusDot status={entry.status} />
          <span className="work-task-title">{entry.title}</span>
          {entry.detail && <span className="work-task-detail">{entry.detail}</span>}
        </li>
      ))}
    </ul>
  );
}

function SearchBody({ events }: { events: ToolEvent[] }) {
  const seen = new Set<string>();
  const results = events
    .flatMap((event) => event.data?.results ?? [])
    .filter((result) => {
      if (!result.url || seen.has(result.url)) return false;
      seen.add(result.url);
      return true;
    });
  if (!results.length) {
    return (
      <div className="work-text muted">
        {events
          .map((event) => String(event.data?.query ?? event.args?.query ?? ''))
          .filter(Boolean)
          .join(' · ')}
      </div>
    );
  }
  return (
    <div className="search-results">
      {results.map((result) => (
        <a
          key={result.url}
          href={result.url}
          className="search-result"
          onClick={(event) => {
            event.preventDefault();
            void openExternal(result.url);
          }}
        >
          <span className="search-domain">{hostOf(result.url)}</span>
          <span className="search-title">{result.title}</span>
          {result.snippet && <span className="search-snippet">{result.snippet}</span>}
          <ExternalLink size={12} />
        </a>
      ))}
    </div>
  );
}

function FetchBody({ events }: { events: ToolEvent[] }) {
  return (
    <div className="work-links">
      {events.map((event) => {
        const url = String(event.data?.url ?? event.args?.url ?? '');
        if (!url) return null;
        return (
          <a
            key={event.id}
            className="tool-link"
            href={url}
            onClick={(event) => {
              event.preventDefault();
              void openExternal(url);
            }}
          >
            <Globe2 size={14} />
            <span>{String(event.data?.title || hostOf(url))}</span>
            <ExternalLink size={12} />
          </a>
        );
      })}
    </div>
  );
}

function WriteBody({
  events,
  onOpenFile,
}: {
  events: ToolEvent[];
  onOpenFile?: (file: FileTarget) => void;
}) {
  return (
    <div className="work-writes">
      {events.map((event) => {
        const content = String(event.data?.content ?? event.args?.content ?? '');
        return (
          <div key={event.id} className="work-write">
            <FileLinks files={event.data?.files} onOpenFile={onOpenFile} />
            {content && <pre className="tool-pre">{content}</pre>}
            {!event.data?.files?.length && !content && event.summary && (
              <div className="work-text muted">{event.summary}</div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function CodeBody({
  events,
  onOpenFile,
}: {
  events: ToolEvent[];
  onOpenFile?: (file: FileTarget) => void;
}) {
  return (
    <div className="work-code">
      {events.map((event) => {
        const rawArgs = event.args as Record<string, unknown> | undefined;
        const rawData = event.data as Record<string, unknown> | undefined;
        const command =
          String(rawArgs?.command ?? rawArgs?.code ?? '').trim() ||
          (typeof rawData?.command === 'string' ? String(rawData.command).trim() : '');
        return (
          <div key={event.id} className="work-code-item">
            {event.status === 'running' ? (
              <div className="work-text muted">Running…</div>
            ) : (
              <>
                {command && (
                  <div className="tool-command">
                    <span className="tool-command-label">Command</span>
                    <pre className="tool-command-text">{command}</pre>
                  </div>
                )}
                <FileLinks files={event.data?.files} onOpenFile={onOpenFile} />
                {event.data?.stdout && (
                  <div className="tool-stream">
                    <span>stdout</span>
                    <pre>{event.data.stdout}</pre>
                  </div>
                )}
                {event.data?.stderr && (
                  <div className="tool-stream error">
                    <span>stderr</span>
                    <pre>{event.data.stderr}</pre>
                  </div>
                )}
                {typeof event.data?.exit_code === 'number' && event.data.exit_code !== 0 && (
                  <div className="work-text error">Exit code {event.data.exit_code}</div>
                )}
              </>
            )}
          </div>
        );
      })}
    </div>
  );
}

const BROWSER_LABELS: Record<string, string> = {
  browser_open: 'Opened page',
  browser_snapshot: 'Took snapshot',
  browser_read_page: 'Read rendered page',
  browser_click: 'Clicked',
  browser_fill: 'Filled field',
  browser_type: 'Typed',
  browser_fill_form: 'Filled form',
  browser_select_option: 'Selected option',
  browser_press_key: 'Pressed key',
  browser_scroll: 'Scrolled',
  browser_wait_for: 'Waited',
  browser_navigate: 'Navigated',
  browser_close: 'Closed session',
};

function BrowserBody({ events }: { events: ToolEvent[] }) {
  return (
    <div className="work-links">
      {events.map((event) => {
        const url = String(event.data?.url ?? event.args?.url ?? '');
        const label = BROWSER_LABELS[event.name] ?? event.name;
        const title = String(event.data?.title || hostOf(url) || event.summary || '');
        return (
          <div key={event.id} className="work-text">
            <span className="work-task-title">{label}</span>{' '}
            {url ? (
              <a
                className="tool-link"
                href={url}
                onClick={(clickEvent) => {
                  clickEvent.preventDefault();
                  void openExternal(url);
                }}
              >
                <Globe2 size={14} />
                <span>{title}</span>
                <ExternalLink size={12} />
              </a>
            ) : (
              title && <span className="muted">{title}</span>
            )}
            {event.data?.truncated && <span className="muted"> · snapshot truncated</span>}
          </div>
        );
      })}
    </div>
  );
}

function QuestionsBody({ events }: { events: ToolEvent[] }) {
  const lines: string[] = [];
  for (const event of events) {
    const list = (event.data?.questions ?? event.args?.questions) as
      | Array<{ question?: string }>
      | undefined;
    for (const item of list ?? []) {
      if (item?.question) lines.push(item.question);
    }
  }
  if (!lines.length) {
    return <div className="work-text muted">{events.map((e) => e.summary).join(' · ')}</div>;
  }
  return (
    <ul className="work-tasks">
      {lines.map((line, index) => (
        <li key={index}>
          <span className="work-task-title">{line}</span>
        </li>
      ))}
    </ul>
  );
}

function GroupBody({
  group,
  onOpenFile,
  taskTitles,
}: {
  group: Group;
  onOpenFile?: (file: FileTarget) => void;
  taskTitles: Map<string, string>;
}) {
  switch (group.kind) {
    case 'goal':
      return <GoalBody event={group.events[0]} />;
    case 'tasks':
      return <TasksBody events={group.events} taskTitles={taskTitles} />;
    case 'search':
      return <SearchBody events={group.events} />;
    case 'fetch':
      return <FetchBody events={group.events} />;
    case 'write':
      return <WriteBody events={group.events} onOpenFile={onOpenFile} />;
    case 'read':
      return (
        <FileLinks
          files={group.events.flatMap((event) => event.data?.files ?? [])}
          onOpenFile={onOpenFile}
        />
      );
    case 'list': {
      const files = group.events.flatMap((event) => event.data?.files ?? []);
      const listing = group.events
        .map((event) => event.data?.content ?? '')
        .filter(Boolean)
        .join('\n\n');
      return (
        <>
          <FileLinks files={files} onOpenFile={onOpenFile} />
          {!files.length && listing && <pre className="tool-pre">{listing}</pre>}
        </>
      );
    }
    case 'code':
      return <CodeBody events={group.events} onOpenFile={onOpenFile} />;
    case 'browser':
      return <BrowserBody events={group.events} />;
    case 'questions':
      return <QuestionsBody events={group.events} />;
    default:
      return (
        <div className="work-text muted">
          {group.events
            .map((event) => event.summary)
            .filter(Boolean)
            .join(' · ')}
        </div>
      );
  }
}

export function WorkGroup({
  group,
  onOpenFile,
  taskTitles,
}: {
  group: Group;
  onOpenFile?: (file: FileTarget) => void;
  taskTitles: Map<string, string>;
}) {
  const running = group.events.some((event) => event.status === 'running');
  const [open, setOpen] = useState(false);
  // Whether the user has manually opened/closed this group. Once they touch it
  // we stop auto-opening/closing, so a finished group doesn't snap shut while
  // they're reading and a running group doesn't reopen after they collapse it.
  const userInteractedRef = useRef(false);
  const wasRunningRef = useRef(running);

  useEffect(() => {
    if (running && !userInteractedRef.current) {
      setOpen(true);
    } else if (!running && wasRunningRef.current && !userInteractedRef.current) {
      // Transitioned from running to done: collapse automatically unless the
      // user opened it themselves.
      setOpen(false);
    }
    wasRunningRef.current = running;
  }, [running]);

  const preview = groupPreview(group);
  const duration = totalDuration(group.events);

  return (
    <details
      className={`work-group ${group.events.some((event) => event.ok === false) ? 'is-error' : ''}`}
      open={open}
      onToggle={(event) => {
        userInteractedRef.current = true;
        setOpen(event.currentTarget.open);
      }}
    >
      <summary>
        <span className="work-group-icon">{iconFor(group.kind)}</span>
        <span className="work-group-title">{groupTitle(group)}</span>
        {preview && <span className="work-group-preview">{preview}</span>}
        {duration > 0 && <span className="work-duration">{duration.toFixed(1)}s</span>}
        <GroupStatus events={group.events} />
        <ChevronDown size={13} className="work-chevron" />
      </summary>
      <div className="work-group-body">
        <GroupBody group={group} onOpenFile={onOpenFile} taskTitles={taskTitles} />
      </div>
    </details>
  );
}
