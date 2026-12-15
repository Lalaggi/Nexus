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

import { useEffect, useRef, useState } from 'react';
import { Check, ChevronLeft, ChevronRight } from 'lucide-react';
import type { SiblingEntry } from '../types';
import { relativeTime } from '../api';

const SOURCE_LABELS: Record<string, string> = {
  original: 'Original',
  edit: 'Edited',
  regenerate: 'Regenerated',
  draft: 'Draft',
};

/**
 * Branch switcher shown under a message that has sibling branches.
 * Renders nothing for single-version messages (the consumer-app pattern):
 * arrows plus a counter, with a preview menu on the counter for choosing
 * between branches without flipping blindly.
 */
export default function BranchSwitcher({
  siblings,
  activeNodeId,
  disabled,
  align = 'left',
  onSwitch,
  requestClose,
}: {
  siblings?: SiblingEntry[];
  activeNodeId?: string;
  disabled?: boolean;
  align?: 'left' | 'right';
  /** Called with the flip direction and the sibling node id to jump to. */
  onSwitch: (direction: 'next' | 'prev', nodeId: string) => void;
  /** External request to close the branch menu (e.g. system back button). */
  requestClose?: (closeFn: () => void) => () => void;
}) {
  const [open, setOpen] = useState(false);
  // Keep the menu mounted long enough to play its closing animation instead
  // of unmounting the instant `open` flips to false.
  const [rendered, setRendered] = useState(open);
  const [closing, setClosing] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const canBrowse = (siblings?.length ?? 0) > 1;

  useEffect(() => {
    if (!open || !canBrowse) return;
    const onPointer = (event: MouseEvent) => {
      if (!wrapRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey);
    const unregister = requestClose?.(() => setOpen(false));
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('keydown', onKey);
      unregister?.();
    };
  }, [open, canBrowse, requestClose]);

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

  if (!siblings || siblings.length < 2) return null;

  const ordered = [...siblings].sort((a, b) => a.index - b.index);
  const index = ordered.findIndex((sibling) => sibling.id === activeNodeId);
  // The active node is always among its own siblings; if payloads ever
  // disagree, render nothing rather than a misleading counter.
  if (index < 0) return null;
  const canGoBack = !disabled && index > 0;
  const canGoForward = !disabled && index < ordered.length - 1;

  const go = (delta: number) => {
    const next = ordered[index + delta];
    if (next) onSwitch(delta > 0 ? 'next' : 'prev', next.id);
  };

  return (
    <div className={`version-switcher ${align === 'right' ? 'align-right' : ''}`} ref={wrapRef}>
      <button
        type="button"
        className="version-arrow"
        onClick={() => go(-1)}
        disabled={!canGoBack}
        aria-label="Previous branch"
        title="Previous branch"
      >
        <ChevronLeft size={14} />
      </button>
      <button
        type="button"
        className="version-label"
        onClick={() => setOpen((value) => !value)}
        disabled={disabled}
        aria-haspopup="menu"
        aria-expanded={open}
        title={`Branch ${index + 1} of ${ordered.length} — browse branches`}
      >
        {index + 1} / {ordered.length}
      </button>
      <button
        type="button"
        className="version-arrow"
        onClick={() => go(1)}
        disabled={!canGoForward}
        aria-label="Next branch"
        title="Next branch"
      >
        <ChevronRight size={14} />
      </button>

      {rendered && (
        <div className={`version-menu${closing ? ' is-closing' : ''}`} role="menu">
          <div className="version-menu-title">Branches of this message</div>
          {ordered.map((sibling) => {
            const isActive = sibling.id === activeNodeId;
            const label = SOURCE_LABELS[sibling.source || 'original'] || 'Branch';
            return (
              <button
                key={sibling.id}
                type="button"
                role="menuitem"
                className={`version-item ${isActive ? 'is-active' : ''}`}
                onClick={() => {
                  const targetIndex = ordered.findIndex((s) => s.id === sibling.id);
                  const direction = targetIndex > index ? 'next' : 'prev';
                  onSwitch(direction, sibling.id);
                  setOpen(false);
                }}
              >
                <span className="version-item-num">{sibling.index}</span>
                <span className="version-item-body">
                  <span className="version-item-meta">
                    <span>{label}</span>
                    {sibling.model_label && (
                      <span>
                        · {sibling.model_label}
                        {sibling.provider ? ` (${sibling.provider})` : ''}
                      </span>
                    )}
                    {sibling.created_at && <span>· {relativeTime(sibling.created_at)}</span>}
                  </span>
                  <span className="version-item-preview">{sibling.preview || 'Empty branch'}</span>
                </span>
                {isActive && <Check size={14} className="version-check" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
