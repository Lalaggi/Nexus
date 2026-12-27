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

import { useCallback, useEffect, useMemo, type Dispatch, type SetStateAction } from 'react';
import type { CatalogModel, Chat, SettingsSnapshot } from './types';

export interface SelectedModel {
  id: string;
  provider: string;
  model_id: string;
  name: string;
}

export default function useAvailableModels({
  settings,
  selectedModel,
  setSelectedModel,
}: {
  settings: SettingsSnapshot | null;
  selectedModel: SelectedModel | null;
  setSelectedModel: Dispatch<SetStateAction<SelectedModel | null>>;
}) {
  // A model is only offerable when its provider has an enabled key and, if it
  // is bound to a specific account, that account still exists and is enabled.
  // Otherwise the backend rejects the turn with a 400 after the user has
  // already typed a prompt.
  const modelUsable = useCallback(
    (m: CatalogModel): boolean => {
      if (!m.enabled) return false;
      const provider = settings?.providers.find((p) => p.id === m.provider);
      if (!provider?.available) return false;
      if (m.account_missing) return false;
      if (m.account_id && !provider.accounts.some((a) => a.id === m.account_id && a.enabled)) {
        return false;
      }
      return true;
    },
    [settings]
  );

  const usableModels = useMemo(
    () => (settings ? settings.models.filter((m) => modelUsable(m)) : []),
    [settings, modelUsable]
  );

  const defaultUsable = useMemo(() => {
    if (!settings) return undefined;
    const stored = settings.default_model;
    if (stored && usableModels.some((m) => m.id === stored.id)) return stored;
    return usableModels[0];
  }, [settings, usableModels]);

  const availableModels = useMemo(() => {
    // Only models that can actually run appear in the composer picker; the
    // usable default is listed first, then the rest alphabetically.
    const models: Array<{ id: string; name: string; provider: string; model_id: string }> = [];
    if (defaultUsable) {
      models.push({
        id: `${defaultUsable.provider}:${defaultUsable.model_id}`,
        name: defaultUsable.name,
        provider: defaultUsable.provider,
        model_id: defaultUsable.model_id,
      });
    }
    for (const m of [...usableModels].sort((a, b) => a.name.localeCompare(b.name))) {
      if (defaultUsable && m.id === defaultUsable.id) continue;
      models.push({
        id: `${m.provider}:${m.model_id}`,
        name: m.name,
        provider: m.provider,
        model_id: m.model_id,
      });
    }
    // Custom models are intentionally not offered in the composer picker: the
    // catalog row has no provider to route the request through, so selecting
    // one would send an unroutable provider and fail. Revisit once custom
    // models carry a provider.
    return models;
  }, [defaultUsable, usableModels]);

  const toSelectedModel = useCallback(
    (m: { provider: string; model_id: string; name: string } | undefined | null) => {
      if (!m) return null;
      return {
        id: `${m.provider}:${m.model_id}`,
        provider: m.provider,
        model_id: m.model_id,
        name: m.name,
      };
    },
    []
  );

  // True when the active chat's stored model is no longer enabled in the
  // catalog. Re-evaluated whenever settings (and thus the catalog) change so
  // the notice stays accurate mid-session instead of only at chat load.
  const evaluateStaleModelNotice = useCallback(
    (chat: Chat | null, settings: SettingsSnapshot | null): string | null => {
      if (!chat || !chat.model || !settings) return null;
      const entry = settings.models.find(
        (m) => m.model_id === chat.model && (!chat.provider || m.provider === chat.provider)
      );
      if (!entry || !entry.enabled) {
        return `The stored model (${chat.model}) is no longer enabled — replies will use the default.`;
      }
      if (!modelUsable(entry)) {
        return `The stored model (${chat.model}) has no usable API key — replies will use ${
          defaultUsable?.name ?? 'the default model'
        }.`;
      }
      return null;
    },
    [defaultUsable, modelUsable]
  );

  // Keep the composer's model selection in sync with the enabled catalog. If
  // the currently selected model is disabled or removed while a chat is open,
  // fall back to the default so the picker never shows a blank selection and
  // sends always use an enabled model.
  useEffect(() => {
    if (!settings) return;
    const stillAvailable = availableModels.some((m) => m.id === selectedModel?.id);
    if (selectedModel && !stillAvailable) {
      setSelectedModel(toSelectedModel(defaultUsable));
    }
  }, [availableModels, selectedModel, settings, toSelectedModel, defaultUsable]);

  return { defaultUsable, availableModels, toSelectedModel, evaluateStaleModelNotice };
}
