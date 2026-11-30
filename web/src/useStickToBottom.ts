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

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type DependencyList,
} from 'react';

/** Distance from the bottom that still counts as "reading the latest". */
const NEAR_BOTTOM_PX = 4;
const SMOOTH_SCROLL_MS = 700;

export function isNearBottom(node: HTMLElement, threshold = NEAR_BOTTOM_PX): boolean {
  return node.scrollHeight - node.scrollTop - node.clientHeight <= threshold;
}

/**
 * Keep a scroll container pinned to its newest content.
 *
 * Auto-follow is active only while the user is at (or near) the bottom. Once
 * they scroll up it pauses until they return to the bottom, so streamed tokens
 * never drag the viewport away from what they are reading.
 */
export default function useStickToBottom(deps: DependencyList, resetKey?: string | null) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const smoothUntilRef = useRef(0);
  const [detached, setDetached] = useState(false);

  const setStick = useCallback((next: boolean) => {
    stickRef.current = next;
    setDetached((current) => (current === !next ? current : !next));
  }, []);

  const scrollToBottom = useCallback((smooth = false) => {
    const node = viewportRef.current;
    if (!node) return;
    stickRef.current = true;
    setDetached(false);
    if (smooth) {
      smoothUntilRef.current = Date.now() + SMOOTH_SCROLL_MS;
      node.scrollTo({ top: node.scrollHeight, behavior: 'smooth' });
    } else {
      node.scrollTop = node.scrollHeight;
    }
  }, []);

  // Follow each new token or message while the user intends to follow
  // (stickRef is true). Whether the user intends to follow is decided by the
  // scroll handler (isNearBottom), not re-checked here: once new content
  // arrives the live distance-from-bottom already reflects the fresh content,
  // so re-checking isNearBottom here would stop following as soon as a single
  // flush pushes the viewport more than a few pixels above the bottom.
  useLayoutEffect(() => {
    if (!stickRef.current || Date.now() < smoothUntilRef.current) return;
    const node = viewportRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, deps);

  // A different conversation always starts at its newest message.
  useLayoutEffect(() => {
    stickRef.current = true;
    setDetached(false);
    smoothUntilRef.current = 0;
    const node = viewportRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [resetKey]);

  // Track whether the user has left the bottom. The ref updates immediately;
  // state only changes when the boolean flips, so scrolling does not re-render
  // on every frame.
  useEffect(() => {
    const node = viewportRef.current;
    if (!node) return;

    // Read synchronously so a stream update rendered immediately after the
    // scroll event cannot see a stale "still at the bottom" flag and snap the
    // view back down.
    const onScroll = () => {
      if (Date.now() < smoothUntilRef.current) return;
      setStick(isNearBottom(node));
    };

    // A manual gesture cancels the jump-to-latest animation so it cannot keep
    // pulling against the user's scroll.
    const cancelSmooth = () => {
      if (!smoothUntilRef.current) return;
      smoothUntilRef.current = 0;
      node.scrollTo({ top: node.scrollTop, behavior: 'auto' });
    };

    // Detect the gesture itself, not just the resulting scroll event, so an
    // upward drag pauses auto-follow on the very next frame.
    const onWheel = (event: WheelEvent) => {
      if (event.deltaY < 0 && node.scrollTop > 0) setStick(false);
      cancelSmooth();
    };

    let lastTouchY: number | null = null;
    const onTouchStart = (event: TouchEvent) => {
      lastTouchY = event.touches[0]?.clientY ?? null;
      cancelSmooth();
    };
    const onTouchMove = (event: TouchEvent) => {
      const y = event.touches[0]?.clientY;
      if (y != null && lastTouchY != null && y > lastTouchY + 1 && node.scrollTop > 0) {
        setStick(false);
      }
      lastTouchY = y ?? lastTouchY;
      cancelSmooth();
    };

    node.addEventListener('scroll', onScroll, { passive: true });
    node.addEventListener('wheel', onWheel, { passive: true });
    node.addEventListener('touchstart', onTouchStart, { passive: true });
    node.addEventListener('touchmove', onTouchMove, { passive: true });
    node.addEventListener('pointerdown', cancelSmooth, { passive: true });
    return () => {
      node.removeEventListener('scroll', onScroll);
      node.removeEventListener('wheel', onWheel);
      node.removeEventListener('touchstart', onTouchStart);
      node.removeEventListener('touchmove', onTouchMove);
      node.removeEventListener('pointerdown', cancelSmooth);
    };
  }, [setStick]);

  // Images, maths, code highlighting and viewport resizes can grow the thread
  // without a React update. Stay pinned while the user is at the bottom.
  useEffect(() => {
    const node = viewportRef.current;
    const content = contentRef.current;
    if (!node || !content || typeof ResizeObserver === 'undefined') return;
    let frame = 0;

    const observer = new ResizeObserver(() => {
      if (!stickRef.current || frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        const current = viewportRef.current;
        if (current && stickRef.current) current.scrollTop = current.scrollHeight;
      });
    });

    observer.observe(content);
    observer.observe(node);
    return () => {
      observer.disconnect();
      if (frame) window.cancelAnimationFrame(frame);
    };
  }, []);

  return { viewportRef, contentRef, detached, scrollToBottom };
}
