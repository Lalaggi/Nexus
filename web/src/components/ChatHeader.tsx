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

import { FolderOpen, ListTodo, Plus } from 'lucide-react';
import { NexusLogo, SidebarToggleIcon } from './NexusIcons';

export default function ChatHeader({
  isMobile,
  sidebarOpen,
  title,
  panel,
  taskCount,
  onToggleSidebar,
  onNewChat,
  onOpenPanel,
}: {
  isMobile: boolean;
  sidebarOpen: boolean;
  title?: string;
  panel: 'tasks' | 'files' | null;
  taskCount: number;
  onToggleSidebar: () => void;
  onNewChat: () => void;
  onOpenPanel: (tab: 'tasks' | 'files') => void;
}) {
  return (
    <header className="topbar">
      <div className="topbar-left">
        {isMobile ? (
          !sidebarOpen && (
            <div className="menu-pill">
              <button
                type="button"
                className="pill-btn"
                onClick={onToggleSidebar}
                aria-label="Show sidebar"
                title="Show sidebar"
              >
                <SidebarToggleIcon />
              </button>
            </div>
          )
        ) : sidebarOpen ? (
          <button
            type="button"
            className="icon-btn menu-btn"
            onClick={onToggleSidebar}
            aria-label="Hide sidebar"
            title="Hide sidebar"
          >
            <SidebarToggleIcon filled />
          </button>
        ) : (
          <>
            <button
              type="button"
              className="topbar-logo"
              onClick={onNewChat}
              aria-label="New chat"
              title="New chat"
            >
              <NexusLogo size={26} />
            </button>
            <div className="menu-pill">
              <button
                type="button"
                className="pill-btn"
                onClick={onToggleSidebar}
                aria-label="Show sidebar"
                title="Show sidebar"
              >
                <SidebarToggleIcon />
              </button>
              <button
                type="button"
                className="pill-btn"
                onClick={onNewChat}
                aria-label="New chat"
                title="New chat"
              >
                <Plus size={18} />
              </button>
            </div>
          </>
        )}
        <div className="topbar-title">
          <h1 title={title}>{title || 'Nexus'}</h1>
        </div>
      </div>
      <div className="topbar-actions">
        <button
          type="button"
          className={`icon-btn ${panel === 'tasks' ? 'is-active' : ''}`}
          onClick={() => onOpenPanel('tasks')}
          aria-label="Tasks"
          title="Tasks"
        >
          <ListTodo size={18} />
          {taskCount > 0 && <span className="icon-badge">{taskCount}</span>}
        </button>
        <button
          type="button"
          className={`icon-btn ${panel === 'files' ? 'is-active' : ''}`}
          onClick={() => onOpenPanel('files')}
          aria-label="Files"
          title="Files"
        >
          <FolderOpen size={18} />
        </button>
        {isMobile && (
          <button
            type="button"
            className="icon-btn"
            onClick={onNewChat}
            aria-label="New chat"
            title="New chat"
          >
            <Plus size={18} />
          </button>
        )}
      </div>
    </header>
  );
}
