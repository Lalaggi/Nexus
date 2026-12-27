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

import type { RefObject } from 'react';
import { AlertCircle } from 'lucide-react';
import Composer from './Composer';
import { PerfWrap } from '../perf';
import { IS_NATIVE } from '../server';
import type { Attachment } from '../types';
import type { SelectedModel } from '../useAvailableModels';

// Enter-to-send assumes a physical keyboard. Touch-first devices (phones,
// tablets, and the native app) use the send button instead so Return can
// insert a newline. A touchscreen laptop with a trackpad still reports a fine
// pointer, so it keeps the desktop behaviour.
const ENTER_SENDS =
  !IS_NATIVE &&
  !(
    window.matchMedia('(pointer: coarse)').matches &&
    !window.matchMedia('(any-pointer: fine)').matches
  );

export default function ComposerDock({
  docked = false,
  staleModelNotice,
  value,
  onChange,
  attachments,
  uploading,
  streaming,
  providerReady,
  models,
  selectedModel,
  onModelChange,
  onSend,
  onStop,
  onUpload,
  onRemoveAttachment,
  onOpenSettings,
  inputRef,
  disabled = false,
}: {
  /** Render inside the ``composer-dock`` wrapper with the stale-model warning. */
  docked?: boolean;
  staleModelNotice?: string | null;
  value: string;
  onChange: (value: string) => void;
  attachments: Attachment[];
  uploading: boolean;
  streaming: boolean;
  providerReady: boolean;
  models: Array<{ id: string; name: string; provider: string; model_id: string }>;
  selectedModel: SelectedModel | null;
  onModelChange: (key: string) => void;
  onSend: () => void;
  onStop: () => void;
  onUpload: (files: FileList | File[]) => void;
  onRemoveAttachment: (id: string) => void;
  onOpenSettings: () => void;
  inputRef: RefObject<HTMLTextAreaElement | null>;
  disabled?: boolean;
}) {
  const composer = (
    <PerfWrap id="Composer">
      <Composer
        value={value}
        onChange={onChange}
        attachments={attachments}
        uploading={uploading}
        streaming={streaming}
        providerReady={providerReady}
        models={models}
        selectedModel={selectedModel}
        onModelChange={onModelChange}
        onSend={onSend}
        onStop={onStop}
        onUpload={onUpload}
        onRemoveAttachment={onRemoveAttachment}
        onOpenSettings={onOpenSettings}
        inputRef={inputRef}
        enterSends={ENTER_SENDS}
        disabled={disabled}
      />
    </PerfWrap>
  );
  if (!docked) return composer;
  return (
    <div className="composer-dock">
      {staleModelNotice && (
        <div className="composer-warning" role="status">
          <AlertCircle size={14} />
          <span>{staleModelNotice}</span>
        </div>
      )}
      {composer}
    </div>
  );
}
