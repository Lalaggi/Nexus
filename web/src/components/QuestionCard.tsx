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

import { useEffect, useId, useMemo, useState } from 'react';
import { Check, HelpCircle, X } from 'lucide-react';
import type { ClarifyingQuestion, QuestionAnswer, QuestionSetStatus } from '../types';

interface Draft {
  selections: Record<string, string[]>;
  freeTexts: Record<string, string>;
}

function storageKey(setId: string): string {
  return `nexus-questions-${setId}`;
}

function readDraft(setId: string): Draft {
  try {
    const raw = window.sessionStorage.getItem(storageKey(setId));
    if (!raw) return { selections: {}, freeTexts: {} };
    const parsed = JSON.parse(raw) as Partial<Draft>;
    return {
      selections:
        parsed.selections && typeof parsed.selections === 'object' ? parsed.selections : {},
      freeTexts:
        parsed.freeTexts && typeof parsed.freeTexts === 'object' ? parsed.freeTexts : {},
    };
  } catch {
    return { selections: {}, freeTexts: {} };
  }
}

function writeDraft(setId: string, draft: Draft): void {
  try {
    window.sessionStorage.setItem(storageKey(setId), JSON.stringify(draft));
  } catch {
    /* private mode / quota: drafts are a convenience, never required */
  }
}

function clearDraft(setId: string): void {
  try {
    window.sessionStorage.removeItem(storageKey(setId));
  } catch {
    /* ignore */
  }
}

function statusLabel(status: QuestionSetStatus): string {
  switch (status) {
    case 'answered':
      return 'Answered';
    case 'discarded':
      return 'Dismissed';
    case 'superseded':
      return 'Superseded';
    default:
      return 'Needs your answer';
  }
}

export default function QuestionCard({
  setId,
  questions,
  status,
  answers,
  interactive = false,
  submitting = false,
  onSubmit,
  onDiscard,
}: {
  setId: string;
  questions: ClarifyingQuestion[];
  status: QuestionSetStatus;
  /** Stored answers, for the read-only rendering. */
  answers?: QuestionAnswer[] | null;
  /** True only for the active pending set; older sets render read-only. */
  interactive?: boolean;
  submitting?: boolean;
  onSubmit?: (answers: QuestionAnswer[]) => void | Promise<void>;
  onDiscard?: () => void | Promise<void>;
}) {
  const uid = useId().replace(/:/g, '');
  // Draft answers live outside the mounted row too: the virtualized thread
  // unmounts off-screen messages, and scrolling back to a half-finished
  // card (or reloading the WebView) must not lose what was tapped in.
  const [draft, setDraft] = useState<Draft>(() => readDraft(setId));
  const [discarding, setDiscarding] = useState(false);

  useEffect(() => {
    if (interactive) writeDraft(setId, draft);
  }, [draft, interactive, setId]);

  const answersById = useMemo(() => {
    const map = new Map<string, QuestionAnswer>();
    for (const answer of answers ?? []) map.set(answer.question_id, answer);
    return map;
  }, [answers]);

  const isAnswered = (question: ClarifyingQuestion): boolean => {
    const selected = draft.selections[question.id] ?? [];
    const free = (draft.freeTexts[question.id] ?? '').trim();
    return selected.length > 0 || free.length > 0;
  };

  const missing = questions.filter((question) => question.required !== false && !isAnswered(question));
  const canSubmit = interactive && !submitting && missing.length === 0;

  const choose = (question: ClarifyingQuestion, optionId: string) => {
    setDraft((previous) => {
      const current = previous.selections[question.id] ?? [];
      const next = question.allow_multiple
        ? current.includes(optionId)
          ? current.filter((id) => id !== optionId)
          : [...current, optionId]
        : [optionId];
      return { ...previous, selections: { ...previous.selections, [question.id]: next } };
    });
  };

  const setFreeText = (questionId: string, value: string) => {
    setDraft((previous) => ({
      ...previous,
      freeTexts: { ...previous.freeTexts, [questionId]: value },
    }));
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit || !onSubmit) return;
    const payload: QuestionAnswer[] = questions.map((question) => {
      const selected = draft.selections[question.id] ?? [];
      return {
        question_id: question.id,
        selected_option_ids: selected,
        selected_labels: selected.map(
          (id) => question.options.find((option) => option.id === id)?.label ?? id
        ),
        free_text: (draft.freeTexts[question.id] ?? '').trim(),
      };
    });
    await onSubmit(payload);
    clearDraft(setId);
  };

  const discard = async () => {
    if (!onDiscard || discarding) return;
    setDiscarding(true);
    try {
      await onDiscard();
      clearDraft(setId);
    } catch {
      setDiscarding(false);
    }
  };

  const title =
    status === 'pending' ? 'Nexus needs a quick answer' : 'Clarifying questions';

  return (
    <section
      className={`question-card status-${status}${interactive ? ' is-interactive' : ''}`}
      aria-label={title}
    >
      <div className="question-card-head">
        <span className="question-card-icon">
          <HelpCircle size={15} />
        </span>
        <span className="question-card-title">{title}</span>
        <span className="question-card-badge">{statusLabel(status)}</span>
      </div>

      {status === 'discarded' && (
        <p className="question-card-note">These questions were dismissed.</p>
      )}
      {status === 'superseded' && (
        <p className="question-card-note">
          You replied without answering — these questions were superseded.
        </p>
      )}

      <form onSubmit={(event) => void submit(event)} noValidate={false}>
        {questions.map((question) => {
          const stored = answersById.get(question.id);
          const storedLabels =
            stored?.selected_labels && stored.selected_labels.length
              ? stored.selected_labels
              : (stored?.selected_option_ids ?? []).map(
                  (id) => question.options.find((option) => option.id === id)?.label ?? id
                );
          return (
            <fieldset key={question.id} className="question-item">
              <legend className="question-legend">
                {question.header && <span className="question-header">{question.header}</span>}
                <span className="question-text">{question.question}</span>
                {question.allow_multiple && (
                  <span className="question-hint">Choose any that apply</span>
                )}
              </legend>

              {!interactive && (
                <div className="question-readonly">
                  {storedLabels.length > 0 &&
                    storedLabels.map((label) => (
                      <span key={label} className="question-answer-chip">
                        <Check size={12} />
                        {label}
                      </span>
                    ))}
                  {stored?.free_text && <p className="question-answer-text">{stored.free_text}</p>}
                  {!storedLabels.length && !stored?.free_text && (
                    <span className="question-answer-empty">No answer</span>
                  )}
                </div>
              )}

              {interactive && (
                <>
                  {question.options.length > 0 && (
                    <div className="question-options">
                      {question.options.map((option) => {
                        const inputId = `${uid}-${question.id}-${option.id}`;
                        const checked = (draft.selections[question.id] ?? []).includes(option.id);
                        return (
                          <label key={option.id} htmlFor={inputId} className="question-option">
                            <input
                              id={inputId}
                              type={question.allow_multiple ? 'checkbox' : 'radio'}
                              name={`${uid}-${question.id}`}
                              value={option.id}
                              checked={checked}
                              disabled={submitting}
                              onChange={() => choose(question, option.id)}
                            />
                            <span className="question-option-body">
                              <span className="question-option-label">{option.label}</span>
                              {option.description && (
                                <span className="question-option-description">
                                  {option.description}
                                </span>
                              )}
                            </span>
                          </label>
                        );
                      })}
                    </div>
                  )}
                  {question.allow_free_text !== false && (
                    <div className="question-free">
                      <label htmlFor={`${uid}-${question.id}-free`} className="question-free-label">
                        {question.options.length > 0 ? 'Other / details (optional)' : 'Your answer'}
                      </label>
                      <textarea
                        id={`${uid}-${question.id}-free`}
                        rows={2}
                        value={draft.freeTexts[question.id] ?? ''}
                        placeholder={
                          question.options.length > 0
                            ? 'Type a different answer…'
                            : 'Type your answer…'
                        }
                        disabled={submitting}
                        onChange={(event) => setFreeText(question.id, event.target.value)}
                      />
                    </div>
                  )}
                </>
              )}
            </fieldset>
          );
        })}

        {interactive && (
          <div className="question-actions">
            <button
              type="button"
              className="question-dismiss"
              onClick={() => void discard()}
              disabled={submitting || discarding}
            >
              <X size={14} />
              <span>Dismiss</span>
            </button>
            <span className="question-spacer" />
            {!canSubmit && (
              <span className="question-submit-hint" role="status">
                {missing.length === questions.length
                  ? 'Answer to continue'
                  : `${missing.length} more to answer`}
              </span>
            )}
            <button type="submit" className="question-submit" disabled={!canSubmit}>
              <Check size={15} />
              <span>{submitting ? 'Sending…' : 'Submit answers'}</span>
            </button>
          </div>
        )}
      </form>
    </section>
  );
}
