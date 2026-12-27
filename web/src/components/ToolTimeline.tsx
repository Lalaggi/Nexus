import { useMemo, useState } from 'react';
import { AlertCircle, Check, ChevronDown, Loader2 } from 'lucide-react';
import type { ToolEvent } from '../types';
import { formatBytes, hostOf, type FileTarget } from '../api';
import { formatDuration, groupEvents, kindOf, plural } from './toolTimeline/grouping';
import { WorkGroup } from './toolTimeline/bodies';

export default function ToolTimeline({
  events,
  reasoning,
  durationMs,
  running = false,
  onOpenFile,
}: {
  events: ToolEvent[];
  reasoning?: string;
  durationMs?: number;
  running?: boolean;
  onOpenFile?: (file: FileTarget) => void;
}) {
  const groups = useMemo(() => groupEvents(events), [events]);
  // Keep the work log collapsed by default, both while the model is working and
  // after it finishes. The summary already shows live status and activity; the
  // user can expand it at any time and it stays open until they collapse it.
  const [open, setOpen] = useState(false);

  const taskTitles = useMemo(() => {
    const titles = new Map<string, string>();
    for (const event of events) {
      const task = event.data?.task;
      if (task?.id && task.title) titles.set(String(task.id), String(task.title));
    }
    return titles;
  }, [events]);

  const counts = useMemo(() => {
    const result = {
      goals: 0,
      tasks: 0,
      searches: 0,
      fetches: 0,
      writes: 0,
      reads: 0,
      lists: 0,
      runs: 0,
      sandboxRuns: 0,
      questions: 0,
      errors: 0,
    };
    const taskIds = new Set<string>();
    let unnamedTasks = 0;
    for (const event of events) {
      if (event.ok === false) result.errors += 1;
      switch (kindOf(event)) {
        case 'goal':
          result.goals += 1;
          break;
        case 'tasks': {
          if (event.name === 'task_create' || event.name === 'task_update') {
            const id = event.data?.task?.id ?? event.args?.task_id;
            if (id) taskIds.add(String(id));
            else unnamedTasks += 1;
          }
          break;
        }
        case 'search':
          result.searches += 1;
          break;
        case 'fetch':
          result.fetches += 1;
          break;
        case 'write':
          result.writes += 1;
          break;
        case 'read':
          result.reads += 1;
          break;
        case 'list':
          result.lists += 1;
          break;
        case 'code':
          result.runs += 1;
          if (event.name === 'sandbox') result.sandboxRuns += 1;
          break;
        case 'questions':
          result.questions += 1;
          break;
        default:
          break;
      }
    }
    result.tasks = taskIds.size + unnamedTasks;
    return result;
  }, [events]);

  const parts = useMemo(() => {
    const list: string[] = [];
    if (counts.goals) list.push(plural(counts.goals, 'Goal'));
    if (counts.tasks) list.push(plural(counts.tasks, 'Task'));
    if (counts.searches) {
      list.push(
        counts.searches === 1 ? 'Searched the Web' : `Searched the Web ×${counts.searches}`
      );
    }
    if (counts.fetches) list.push(`Read ${plural(counts.fetches, 'Web Page')}`);
    if (counts.writes) list.push(`Wrote ${plural(counts.writes, 'file')}`);
    if (counts.reads) list.push(`Read ${plural(counts.reads, 'file')}`);
    if (counts.lists)
      list.push(counts.lists === 1 ? 'Listed files' : `Listed files ×${counts.lists}`);
    if (counts.runs) {
      if (counts.sandboxRuns) {
        list.push(counts.runs === 1 ? 'Ran a command' : `Ran ${counts.runs} commands`);
      } else {
        list.push(counts.runs === 1 ? 'Ran Python' : `Ran Python ×${counts.runs}`);
      }
    }
    if (counts.questions) list.push('Asked questions');
    return list;
  }, [counts]);

  const errorCount = counts.errors;
  const hasReasoning = Boolean(reasoning?.trim());
  if (!groups.length && !hasReasoning && !running) return null;

  const duration = formatDuration(durationMs);
  const title = running ? 'Thinking…' : duration ? `Thought for ${duration}` : 'Thinking complete';

  return (
    <details
      className="worklog"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        {running ? (
          <Loader2 size={15} className="spin worklog-status" />
        ) : errorCount ? (
          <AlertCircle size={15} className="tool-error worklog-status" />
        ) : (
          <Check size={15} className="tool-ok worklog-status" />
        )}
        <span className="worklog-title">{title}</span>
        {parts.length > 0 && <span className="worklog-parts">{parts.join(', ')}</span>}
        {errorCount > 0 && <span className="worklog-errors">{plural(errorCount, 'error')}</span>}
        <ChevronDown size={14} className="worklog-chevron" />
      </summary>
      <div className="worklog-body">
        {hasReasoning && (
          <details className="work-group work-reasoning">
            <summary>
              <span className="work-group-icon reasoning-icon" />
              <span className="work-group-title">Reasoning</span>
              {duration && <span className="work-group-preview">{duration}</span>}
              <ChevronDown size={13} className="work-chevron" />
            </summary>
            <div className="work-group-body">
              <div className="reasoning-body" data-gesture-ignore="true">{reasoning}</div>
            </div>
          </details>
        )}
        {groups.map((group) => (
          <WorkGroup
            key={group.key}
            group={group}
            onOpenFile={onOpenFile}
            taskTitles={taskTitles}
          />
        ))}
        {running && !groups.length && !hasReasoning && (
          <div className="work-text muted">Waiting for the model…</div>
        )}
      </div>
    </details>
  );
}

export function sourceList(events: ToolEvent[]): Array<{ title: string; url: string }> {
  const seen = new Set<string>();
  const sources: Array<{ title: string; url: string }> = [];
  for (const event of events) {
    for (const result of event.data?.results ?? []) {
      if (!result.url || seen.has(result.url)) continue;
      seen.add(result.url);
      sources.push({ title: result.title, url: result.url });
    }
    if (event.data?.url && event.name === 'web_fetch' && !seen.has(event.data.url)) {
      seen.add(event.data.url);
      sources.push({ title: event.data.title || hostOf(event.data.url), url: event.data.url });
    }
  }
  return sources.slice(0, 6);
}

export function sumFileBytes(files: Array<{ name: string }>): string {
  return formatBytes(
    files.reduce((total, file) => total + (('size' in file ? Number(file.size) : 0) || 0), 0)
  );
}
