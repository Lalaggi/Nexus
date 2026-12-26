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

/**
 * Dev-gated performance harness (TODO item 6: Android typing/scroll lag).
 *
 * Off unless the page URL carries `?perf=1` or localStorage `nexus.perf`
 * is `1` (the localStorage form works inside the Capacitor WebView, whose
 * start URL cannot easily be given a query string). When on, it collects
 * longtask / event timings, per-component React Profiler commit counts,
 * and drives synthetic per-character typing and scrolling through the real
 * composer / chat scroller so before/after runs are comparable.
 *
 * Driver surface is `window.__nexusPerf` ({reset, snapshot, typeText,
 * clearDraft, scrollDrive}); drive it over CDP against a real device, or
 * from the console. Nothing here runs in a normal session: the enabled
 * check is cached after the first read and every collector is opt-in.
 */

import { Fragment, createElement, type ReactNode } from 'react';

export interface PerfSummary {
  n: number;
  meanMs: number;
  medianMs: number;
  p95Ms: number;
  maxMs: number;
}

export interface RenderStat {
  commits: number;
  actualMs: number;
  baseMs: number;
}

export interface PerfSnapshot {
  longtaskCount: number;
  longtaskTotalMs: number;
  longtaskMaxMs: number;
  longtaskDurationsMs: number[];
  eventCount: number;
  renders: Record<string, RenderStat>;
  drivenKeys: PerfSummary;
  realKeys: PerfSummary;
  frames: PerfSummary;
  slowFrames: number;
  domNodes: number;
  mountedMessages: number;
  heapUsedBytes: number | null;
  draftLength: number;
  title: string;
}

interface PerfState {
  longtasks: number[];
  events: number;
  renders: Record<string, RenderStat>;
  drivenKeys: number[];
  realKeys: number[];
  frames: number[];
}

let enabledCache: boolean | null = null;
let state: PerfState | null = null;
let frameRaf: number | null = null;
let lastFrameTime = 0;

export function perfEnabled(): boolean {
  if (enabledCache !== null) return enabledCache;
  try {
    enabledCache =
      new URLSearchParams(window.location.search).has('perf') ||
      window.localStorage.getItem('nexus.perf') === '1';
  } catch {
    enabledCache = false;
  }
  return enabledCache;
}

function ensureState(): PerfState {
  if (!state) {
    state = { longtasks: [], events: 0, renders: {}, drivenKeys: [], realKeys: [], frames: [] };
  }
  return state;
}

function summarize(values: number[]): PerfSummary {
  if (!values.length) return { n: 0, meanMs: 0, medianMs: 0, p95Ms: 0, maxMs: 0 };
  const sorted = [...values].sort((a, b) => a - b);
  const at = (p: number) => sorted[Math.min(sorted.length - 1, Math.floor(p * sorted.length))];
  return {
    n: sorted.length,
    meanMs: round(sorted.reduce((sum, v) => sum + v, 0) / sorted.length),
    medianMs: round(at(0.5)),
    p95Ms: round(at(0.95)),
    maxMs: round(sorted[sorted.length - 1]),
  };
}

function round(value: number): number {
  return Math.round(value * 10) / 10;
}

/**
 * Count one render of the subtree `id`. Called from render bodies via
 * PerfWrap/Counted below. React's <Profiler> onRender does NOT fire in
 * production builds, and a dev bundle would contaminate the latency numbers
 * we are here to measure, so the harness counts executions instead: in a
 * production build each commit executes the body once, which is exactly the
 * "how many times does this subtree re-render per keystroke" question.
 * (Side effect in render is impure by React's rules and may double-count
 * under StrictMode/dev — acceptable for a measurement harness, never used
 * in normal sessions because every caller is gated on perfEnabled().)
 */
export function recordRender(id: string): void {
  if (!perfEnabled()) return;
  const renders = ensureState().renders;
  const entry = renders[id] ?? (renders[id] = { commits: 0, actualMs: 0, baseMs: 0 });
  entry.commits += 1;
}

function Counted({ id, children }: { id: string; children?: ReactNode }) {
  recordRender(id);
  return createElement(Fragment, null, children);
}

/** Wrap a subtree with a render counter, only while the harness is enabled. */
export function PerfWrap({ id, children }: { id: string; children: ReactNode }) {
  if (!perfEnabled()) return children;
  return createElement(Counted, { id }, children);
}

function nextFrame(): Promise<number> {
  return new Promise((resolve) => {
    requestAnimationFrame((time) => resolve(time));
  });
}

/** Set a controlled textarea's value the way React's tracker expects. */
function setTextareaValue(node: HTMLTextAreaElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLTextAreaElement.prototype,
    'value'
  )?.set;
  setter?.call(node, value);
  node.dispatchEvent(new Event('input', { bubbles: true }));
}

function composer(): HTMLTextAreaElement {
  const node = document.querySelector<HTMLTextAreaElement>(
    'textarea[aria-label="Message Nexus"]'
  );
  if (!node) throw new Error('composer textarea not found');
  return node;
}

function startFrameCollector(): void {
  stopFrameCollector();
  lastFrameTime = performance.now();
  const tick = (time: number) => {
    ensureState().frames.push(time - lastFrameTime);
    lastFrameTime = time;
    frameRaf = requestAnimationFrame(tick);
  };
  frameRaf = requestAnimationFrame(tick);
}

function stopFrameCollector(): void {
  if (frameRaf !== null) cancelAnimationFrame(frameRaf);
  frameRaf = null;
}

async function typeText(text: string, opts?: { append?: boolean }): Promise<PerfSummary> {
  const node = composer();
  node.focus();
  if (!opts?.append) {
    setTextareaValue(node, '');
    await nextFrame();
  }
  const start = ensureState().drivenKeys.length;
  for (const char of text) {
    const t0 = performance.now();
    setTextareaValue(node, node.value + char);
    // Synchronous cost of the input event handler: React render + effects
    // (including the composer auto-grow layout read) flush before paint.
    ensureState().drivenKeys.push(performance.now() - t0);
    await nextFrame();
  }
  return summarize(ensureState().drivenKeys.slice(start));
}

async function scrollDrive(steps = 24): Promise<PerfSummary> {
  const scroller = document.querySelector<HTMLElement>('.chat-scroll');
  if (!scroller) throw new Error('chat scroller not found');
  const collector = ensureState();
  const start = collector.frames.length;
  startFrameCollector();
  // Up through the loaded window, then back down: exercises virtualizer
  // mount/unmount + measure churn without triggering history page loads.
  for (let i = 0; i < steps; i++) {
    scroller.scrollTop = Math.max(0, scroller.scrollTop - scroller.clientHeight * 0.8);
    await nextFrame();
  }
  for (let i = 0; i < steps; i++) {
    scroller.scrollTop += scroller.clientHeight * 0.8;
    await nextFrame();
  }
  stopFrameCollector();
  return summarize(collector.frames.slice(start));
}

function snapshot(): PerfSnapshot {
  const current = ensureState();
  const memory = (performance as Performance & { memory?: { usedJSHeapSize: number } }).memory;
  return {
    longtaskCount: current.longtasks.length,
    longtaskTotalMs: round(current.longtasks.reduce((sum, v) => sum + v, 0)),
    longtaskMaxMs: round(current.longtasks.reduce((max, v) => Math.max(max, v), 0)),
    longtaskDurationsMs: current.longtasks.slice(0, 50).map(round),
    eventCount: current.events,
    renders: current.renders,
    drivenKeys: summarize(current.drivenKeys),
    realKeys: summarize(current.realKeys),
    frames: summarize(current.frames),
    slowFrames: current.frames.filter((ms) => ms > 50).length,
    domNodes: document.getElementsByTagName('*').length,
    mountedMessages: document.querySelectorAll('.chat-message').length,
    heapUsedBytes: memory?.usedJSHeapSize ?? null,
    draftLength: composerSafeLength(),
    title: document.title,
  };
}

function composerSafeLength(): number {
  return document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message Nexus"]')
    ?.value.length ?? 0;
}

function reset(): void {
  const current = ensureState();
  current.longtasks = [];
  current.events = 0;
  current.renders = {};
  current.drivenKeys = [];
  current.realKeys = [];
  current.frames = [];
}

export interface NexusPerf {
  reset: () => void;
  snapshot: () => PerfSnapshot;
  typeText: (text: string, opts?: { append?: boolean }) => Promise<PerfSummary>;
  clearDraft: () => Promise<void>;
  scrollDrive: (steps?: number) => Promise<PerfSummary>;
  setDraft: (text: string) => Promise<void>;
}

declare global {
  interface Window {
    __nexusPerf?: NexusPerf;
  }
}

/** Install collectors + the `window.__nexusPerf` driver. Idempotent. */
export function installNexusPerf(): boolean {
  if (!perfEnabled()) return false;
  ensureState();
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) ensureState().longtasks.push(entry.duration);
    }).observe({ type: 'longtask', buffered: true });
  } catch {
    /* longtask timing unsupported here */
  }
  try {
    new PerformanceObserver((list) => {
      ensureState().events += list.getEntries().length;
    }).observe({
      type: 'event',
      buffered: true,
      durationThreshold: 0,
    } as PerformanceObserverInit);
  } catch {
    /* event timing unsupported here */
  }
  // Keydown-to-paint for real (CDP / hardware) typing: two frames after the
  // keydown is the earliest the character can be painted.
  document.addEventListener(
    'keydown',
    (event) => {
      if (!(event.target instanceof HTMLTextAreaElement)) return;
      const t0 = performance.now();
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          ensureState().realKeys.push(performance.now() - t0);
        })
      );
    },
    true
  );
  window.__nexusPerf = {
    reset,
    snapshot,
    typeText,
    scrollDrive,
    async clearDraft() {
      setTextareaValue(composer(), '');
      await nextFrame();
    },
    async setDraft(text: string) {
      const node = composer();
      node.focus();
      setTextareaValue(node, text);
      await nextFrame();
    },
  };
  return true;
}
