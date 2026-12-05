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

import { memo, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Copy,
  Edit2,
  FileText,
  Globe2,
  Image as ImageIcon,
  Loader2,
  RotateCcw,
} from 'lucide-react';
import type { Attachment, Message } from '../types';
import { attachmentKind, formatBytes, hostOf, type FileTarget } from '../api';
import { copyText } from '../clipboard';
import Markdown from './Markdown';
import ToolTimeline, { sourceList } from './ToolTimeline';
import VersionSwitcher from './VersionSwitcher';
import { Brandmark } from './Brandmark';
import { openExternal } from '../server';

/** Extract [!N](url) citations from message content, deduplicated by URL, in citation order. */
function extractCitations(content: string): Array<{ number: number; url: string }> {
  const citations: Array<{ number: number; url: string }> = [];
  const seen = new Set<string>();
  const regex = /\[!(\d+)\]\(([^)]+)\)/g;
  let match: RegExpExecArray | null;
  while ((match = regex.exec(content)) !== null) {
    const url = match[2];
    if (!seen.has(url)) {
      seen.add(url);
      citations.push({ number: parseInt(match[1], 10), url });
    }
  }
  return citations.sort((a, b) => a.number - b.number);
}

function faviconFor(url: string): string {
  try {
    const host = new URL(url).hostname.replace(/^www\./, '');
    return `https://www.google.com/s2/favicons?domain=${host}&sz=128`;
  } catch {
    return '';
  }
}

function SourcesBubble({
  cited,
  allSources,
}: {
  cited: Array<{ number: number; url: string }>;
  allSources: Array<{ title: string; url: string }>;
}) {
  const citedUrls = new Set(cited.map((c) => c.url));
  const moreSources = allSources.filter((s) => !citedUrls.has(s.url));
  const [open, setOpen] = useState(false);
  const [showMore, setShowMore] = useState(false);
  // Keep the panel mounted long enough to play its closing animation instead
  // of unmounting the instant `open` flips to false.
  const [rendered, setRendered] = useState(open);
  const [closing, setClosing] = useState(false);

  useEffect(() => {
    if (open) {
      setRendered(true);
      setClosing(false);
      return;
    }
    if (!rendered) return;
    setClosing(true);
    const timer = window.setTimeout(() => {
      setRendered(false);
      setClosing(false);
    }, 200);
    return () => window.clearTimeout(timer);
  }, [open, rendered]);

  if (!cited.length && !moreSources.length) return null;

  return (
    <div className="sources-bubble">
      <button
        type="button"
        className="sources-toggle"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-label="Show sources"
      >
        <Globe2 size={13} />
        <span className="sources-count">{cited.length}</span>
      </button>
      {rendered && (
        <div className={`sources-panel${closing ? ' is-closing' : ''}`}>
          {cited.length > 0 && (
            <>
              <div className="sources-section">
                <span className="sources-section-title">Sources</span>
                <div className="sources-chips">
                  {cited.map((c) => (
                    <SourceChip key={c.url} url={c.url} label={hostOf(c.url)} />
                  ))}
                </div>
              </div>
              {moreSources.length > 0 && (
                <>
                  <button
                    type="button"
                    className="sources-more"
                    onClick={() => setShowMore(!showMore)}
                  >
                    {showMore ? 'Show fewer' : `More sources (${moreSources.length})`}
                  </button>
                  {showMore && (
                    <div className="sources-section">
                      <span className="sources-section-title">All fetched sources</span>
                      <div className="sources-chips">
                        {moreSources.map((source) => (
                          <SourceChip
                            key={source.url}
                            url={source.url}
                            label={hostOf(source.url)}
                          />
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

function SourceChip({ url, label }: { url: string; label: string }) {
  return (
    <a
      href={url}
      className="source-chip"
      onClick={(event) => {
        event.preventDefault();
        void openExternal(url);
      }}
      title={url}
    >
      <img src={faviconFor(url)} alt="" className="source-favicon" loading="lazy" />
      <span className="source-domain">{label}</span>
    </a>
  );
}

function AttachmentGrid({
  attachments,
  onOpenFile,
}: {
  attachments: Attachment[];
  onOpenFile?: (file: FileTarget) => void;
}) {
  if (!attachments.length) return null;
  return (
    <div className="attachments">
      {attachments.map((attachment) => {
        const kind = attachmentKind(attachment.mime);
        const target: FileTarget = {
          kind: 'uploads',
          path: attachment.name,
          name: attachment.name,
          url: attachment.url,
        };
        if (kind === 'image') {
          return (
            <button
              key={attachment.id}
              type="button"
              className="attachment-image"
              onClick={() => onOpenFile?.(target)}
              title={attachment.name}
            >
              <img src={attachment.url} alt={attachment.name} loading="lazy" />
              <span>{attachment.name}</span>
            </button>
          );
        }
        return (
          <button
            key={attachment.id}
            type="button"
            className="file-chip attachment-file"
            onClick={() => onOpenFile?.(target)}
            title={attachment.name}
          >
            {kind === 'pdf' ? (
              <FileText size={15} />
            ) : kind === 'text' ? (
              <FileText size={15} />
            ) : (
              <ImageIcon size={15} />
            )}
            <span className="file-chip-name">{attachment.name}</span>
            <span className="file-chip-size">{formatBytes(attachment.size)}</span>
          </button>
        );
      })}
    </div>
  );
}

function formatRetryDelay(ms: number): string {
  const seconds = Math.max(1, Math.ceil(ms / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return rest ? `${minutes}m ${rest}s` : `${minutes}m`;
}

export default memo(function MessageView({
  message,
  streaming,
  reconnecting,
  isLast,
  isLastUser,
  onRegenerate,
  onEdit,
  onOpenFile,
  onActivateVersion,
  onContinue,
  controllingUserVersionId,
  onCloseVersionSwitchers,
}: {
  message: Message;
  streaming?: boolean;
  reconnecting?: boolean;
  isLast?: boolean;
  isLastUser?: boolean;
  onRegenerate?: () => void;
  onEdit?: (message: Message) => void;
  onOpenFile?: (file: FileTarget) => void;
  /** Called with the flip direction ('next' | 'prev') and the version id to activate. */
  onActivateVersion?: (direction: 'next' | 'prev', messageId: string, versionId: string) => void;
  onContinue?: (messageId: string) => void;
  controllingUserVersionId?: string;
  /** Registers an open version menu with the system back handler. */
  onCloseVersionSwitchers?: (close: () => void) => () => void;
}) {
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'error'>('idle');
  const copyTimer = useRef<number | null>(null);
  const isUser = message.role === 'user';
  const hasVisibleContent = Boolean(message.content?.trim());

  // Scope Nexus versions to only the responses belonging to the active user
  // timeline branch (linked via reply_to_version_id). User messages show all
  // their own edits; Nexus messages show only responses to the selected prompt.
  const nexusVersions = !isUser && controllingUserVersionId
    ? (message.versions || []).filter((v) => v.reply_to_version_id === controllingUserVersionId)
    : message.versions || [];

  useEffect(
    () => () => {
      if (copyTimer.current) window.clearTimeout(copyTimer.current);
    },
    []
  );

  const copy = async () => {
    const ok = await copyText(message.content);
    setCopyState(ok ? 'copied' : 'error');
    if (copyTimer.current) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopyState('idle'), 1500);
  };

  const copyLabel =
    copyState === 'copied' ? 'Copied' : copyState === 'error' ? 'Copy failed' : 'Copy';

  const handleEdit = () => {
    onEdit?.(message);
  };

  const handleRegenerate = () => {
    onRegenerate?.();
  };

  if (isUser) {
    return (
      <div className="message user-message">
        <div className="user-bubble">
          <AttachmentGrid attachments={message.attachments} onOpenFile={onOpenFile} />
          {message.content && <div className="user-text">{message.content}</div>}
        </div>
        {!streaming && (
          <VersionSwitcher
            versions={message.versions}
            activeVersionId={message.active_version_id}
            align="right"
            onActivate={(direction, versionId) =>
              onActivateVersion?.(direction, message.id, versionId)
            }
            requestClose={onCloseVersionSwitchers}
          />
        )}
        {!streaming && hasVisibleContent && (
          <div className="message-actions message-actions-user">
            <button
              type="button"
              onClick={copy}
              title="Copy message"
              aria-label={copyState === 'error' ? 'Copy failed' : 'Copy message'}
            >
              {copyState === 'copied' ? (
                <span className="copy-flash"><Check size={14} /></span>
              ) : (
                <Copy size={14} />
              )}
              <span>{copyLabel}</span>
            </button>
            {isLastUser && onEdit && (
              <button type="button" onClick={handleEdit} title="Edit message">
                <Edit2 size={14} />
                <span>Edit</span>
              </button>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="message nexus-message">
      <Brandmark />
      <div className="nexus-body">
        <div className="nexus-name">Nexus</div>
        {!isUser && message.model_label && (
          <div className="nexus-caption">
            {message.model_label}
            {message.provider && ` · ${message.provider}`}
          </div>
        )}

        <ToolTimeline
          events={message.tool_events || []}
          reasoning={message.reasoning}
          durationMs={message.duration_ms}
          running={streaming}
          onOpenFile={onOpenFile}
        />

        {message.retry && (
          <div className="retry-status" role="status" title={message.retry.message || undefined}>
            <Loader2 size={13} className="spin" />
            <span>
              Retrying in {formatRetryDelay(message.retry.delay_ms)} · attempt{' '}
              {message.retry.attempt} of {message.retry.max_attempts}
            </span>
          </div>
        )}

        {streaming && reconnecting && !message.retry && (
          <div className="retry-status" role="status">
            <Loader2 size={13} className="spin" />
            <span>Reconnecting… the response is still running on the server.</span>
          </div>
        )}

        {hasVisibleContent ? (
          <Markdown content={message.content} onOpenFile={onOpenFile} />
        ) : streaming && message.retry ? null : streaming ? (
          <div className="thinking" aria-label="Nexus is thinking">
            <span />
            <span />
            <span />
          </div>
        ) : message.error ? (
          <div className="message-error">{message.error}</div>
        ) : null}

        {streaming && hasVisibleContent && <span className="stream-cursor" />}

        {!streaming && hasVisibleContent && (
          <SourcesBubble
            cited={extractCitations(message.content)}
            allSources={sourceList(message.tool_events || [])}
          />
        )}

        {!streaming && (
          <VersionSwitcher
            versions={nexusVersions}
            activeVersionId={message.active_version_id}
            onActivate={(direction, versionId) =>
              onActivateVersion?.(direction, message.id, versionId)
            }
            requestClose={onCloseVersionSwitchers}
          />
        )}

        {!streaming && hasVisibleContent && message.truncated && (
          <div className="truncated-banner" role="status">
            <AlertTriangle size={13} />
            <span>
              Output limit reached — this reply was cut off{' '}
              <button
                type="button"
                onClick={() => onContinue?.(message.id)}
                aria-label="Continue response"
              >
                Continue
              </button>
            </span>
          </div>
        )}

        {!streaming && message.status === 'interrupted' && (
          <div className="truncated-banner" role="status">
            <AlertTriangle size={13} />
            <span>
              Response interrupted — the server stopped while this reply was streaming{' '}
              <button
                type="button"
                onClick={() => onContinue?.(message.id)}
                aria-label="Continue interrupted response"
              >
                Continue
              </button>
            </span>
          </div>
        )}

        {!streaming && hasVisibleContent && (
          <div className="message-actions message-actions-nexus">
            <button
              type="button"
              onClick={copy}
              title="Copy response"
              aria-label={copyState === 'error' ? 'Copy failed' : 'Copy response'}
            >
              {copyState === 'copied' ? (
                <span className="copy-flash"><Check size={14} /></span>
              ) : (
                <Copy size={14} />
              )}
              <span>{copyLabel}</span>
            </button>
            {isLast && onRegenerate && (
              <button type="button" onClick={handleRegenerate} title="Regenerate response">
                <RotateCcw size={14} />
                <span>Regenerate</span>
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
});
