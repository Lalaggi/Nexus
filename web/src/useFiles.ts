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

import { useCallback, useState } from 'react';
import { api } from './api';
import type { FileItem } from './types';

export default function useFiles({ notify }: { notify: (message: string) => void }) {
  const [files, setFiles] = useState<FileItem[]>([]);
  const [fileKind, setFileKind] = useState<'outputs' | 'uploads'>('outputs');
  const [loadingFiles, setLoadingFiles] = useState(false);

  const fetchFiles = useCallback(
    async (kind: 'outputs' | 'uploads', chatId?: string) => {
      setLoadingFiles(true);
      try {
        const url = chatId
          ? `/api/files/list?kind=${kind}&chat_id=${encodeURIComponent(chatId)}`
          : `/api/files/list?kind=${kind}`;
        const data = await api<{ files: FileItem[] }>(url);
        setFiles(data.files);
      } catch (error) {
        notify(error instanceof Error ? error.message : 'Could not list files.');
      } finally {
        setLoadingFiles(false);
      }
    },
    [notify]
  );

  const changeFileKind = (kind: 'outputs' | 'uploads') => {
    setFileKind(kind);
  };

  return { files, fileKind, loadingFiles, fetchFiles, changeFileKind, setFiles };
}
