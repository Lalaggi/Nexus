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

import { useRef, type Dispatch, type RefObject, type SetStateAction } from 'react';
import { useDrag } from './useGesture';

export default function useSidebarDrag({
  appRef,
  sidebarRef,
  sidebarOpen,
  setSidebarOpen,
}: {
  appRef: RefObject<HTMLDivElement | null>;
  sidebarRef: RefObject<HTMLDivElement | null>;
  sidebarOpen: boolean;
  setSidebarOpen: Dispatch<SetStateAction<boolean>>;
}) {
  // Drag-follow sidebar gesture: the sidebar tracks the finger 1:1 while the
  // touch is down (direct transform writes, no transition), then snaps open or
  // closed on lift with a spring/seeded animation. Vertical scrolling is never
  // intercepted — the gesture only locks in on clear horizontal movement.
  // Attached to the app root (always touchable) so it works whether the
  // sidebar is open or closed.
  const dragStartTX = useRef(0);
  const dragDeltaX = useRef(0);
  const dragStartTime = useRef(0);
  // Read the closed offset from CSS so it matches the breakpoint-specific
  // --sidebar-width (296px desktop / 300px mobile) and the border offset
  // (-2px desktop / -4px mobile). Using -4px on both keeps the sidebar fully
  // off-screen on desktop (no sliver) and matches mobile exactly.
  const sidebarWidthPx = parseFloat(
    getComputedStyle(document.documentElement).getPropertyValue('--sidebar-width') || '296'
  );
  const CLOSED_OFFSET = -(sidebarWidthPx + 4);
  const releaseHandlerRef = useRef<(() => void) | null>(null);

  useDrag({
    element: appRef.current,
    onDragStart: () => {
      dragStartTX.current = sidebarOpen ? 0 : CLOSED_OFFSET;
      dragDeltaX.current = 0;
      dragStartTime.current = Date.now();
      // Cancel any pending release-animation cleanup so a new drag can start.
      if (releaseHandlerRef.current) {
        sidebarRef.current?.removeEventListener('transitionend', releaseHandlerRef.current);
        releaseHandlerRef.current = null;
      }
      if (sidebarRef.current) {
        sidebarRef.current.style.transition = 'none';
        // When dragging from closed, restore the sidebar's layout width so it
        // stays visible while following the finger. It collapses back to zero
        // width once it settles closed again (see .sidebar-closed .sidebar).
        if (!sidebarOpen) {
          sidebarRef.current.style.width = 'var(--sidebar-width)';
        }
      }
    },
    onDrag: (deltaX) => {
      dragDeltaX.current = deltaX;
      let nextTX = dragStartTX.current + deltaX;
      nextTX = Math.min(0, Math.max(CLOSED_OFFSET, nextTX));
      if (sidebarRef.current) {
        sidebarRef.current.style.transform = `translateX(${nextTX}px)`;
      }
    },
    onDragEnd: (_deltaX, _deltaY, velocityX) => {
      const finalTX = dragStartTX.current + dragDeltaX.current;
      const dt = Date.now() - dragStartTime.current;
      const releaseVelocity = dt > 0 ? dragDeltaX.current / dt : 0;

      // A quick short flick should still open/close even if it doesn't reach
      // the halfway point. Directional so a fast left flick closes and a fast
      // right flick opens.
      const fastRight = releaseVelocity > 0.25;
      const fastLeft = releaseVelocity < -0.25;

      let shouldOpen: boolean;
      if (fastRight) {
        shouldOpen = true;
      } else if (fastLeft) {
        shouldOpen = false;
      } else {
        shouldOpen = finalTX > CLOSED_OFFSET / 2;
      }

      const targetTX = shouldOpen ? 0 : CLOSED_OFFSET;

      setSidebarOpen(shouldOpen);

      if (sidebarRef.current) {
        sidebarRef.current.style.transition =
          'width 250ms cubic-bezier(0.2, 0, 0, 1), transform 250ms cubic-bezier(0.2, 0, 0, 1)';
        // Let the open/closed class drive the target width so it animates in
        // step with the transform instead of snapping when the gesture ends.
        // Only drop the drag-time inline width when settling closed; when
        // opening, the class already matches the width we restored.
        if (!shouldOpen) sidebarRef.current.style.width = '';
        sidebarRef.current.style.transform = `translateX(${targetTX}px)`;

        const handler = () => {
          if (sidebarRef.current) {
            sidebarRef.current.style.transition = '';
            sidebarRef.current.style.transform = '';
            sidebarRef.current.style.width = '';
          }
          releaseHandlerRef.current = null;
        };
        releaseHandlerRef.current = handler;
        sidebarRef.current.addEventListener('transitionend', handler);
      }
    },
    onCancel: () => {
      // A system gesture or the browser took over the touch mid-drag. Clear
      // any leftover inline drag styles so the CSS class (driven by
      // sidebarOpen) snaps the sidebar fully open or closed instead of
      // leaving a sliver visible.
      if (sidebarRef.current) {
        sidebarRef.current.style.transition = '';
        sidebarRef.current.style.transform = '';
        sidebarRef.current.style.width = '';
      }
    },
  });
}
