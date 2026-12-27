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

import { useCallback, useEffect, useRef, useState } from 'react';

export default function useToast() {
  const [toast, setToast] = useState<string | null>(null);
  // Keep the toast mounted long enough to play its closing animation instead
  // of unmounting the instant the message clears.
  const [toastRendered, setToastRendered] = useState(false);
  const [toastClosing, setToastClosing] = useState(false);
  const toastTimer = useRef<number | null>(null);

  const notify = useCallback((message: string) => {
    setToast(message);
    setToastRendered(true);
    setToastClosing(false);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), 4500);
  }, []);

  // Keep the toast mounted while its exit animation plays, then unmount.
  useEffect(() => {
    if (toast) return;
    if (!toastRendered) return;
    setToastClosing(true);
    const timer = window.setTimeout(() => {
      setToastRendered(false);
      setToastClosing(false);
    }, 200);
    return () => window.clearTimeout(timer);
  }, [toast, toastRendered]);

  return { toast, toastRendered, toastClosing, setToast, notify };
}
