import { forwardRef, memo, type ForwardedRef, useMemo, useRef, useState } from 'react';
import { MessageSquare, Plus, RefreshCw, Search, Settings, Trash2, X } from 'lucide-react';
import type { Chat, SettingsSnapshot } from '../types';
import { relativeTime } from '../api';
import { NexusLogo, SidebarToggleIcon } from './NexusIcons';

function initials(name: string): string {
  return (
    name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0]?.toUpperCase())
      .join('') || 'U'
  );
}

const Sidebar = forwardRef<
  HTMLDivElement,
  {
    chats: Chat[];
    activeId: string | null;
    settings: SettingsSnapshot | null;
    onSelect: (id: string) => void;
    onNew: () => void;
    onDelete: (id: string) => void;
    onRefresh?: () => void;
    onSettings: () => void;
    onCollapse: () => void;
  }
>(function Sidebar(
  {
    chats,
    activeId,
    settings,
    onSelect,
    onNew,
    onDelete,
    onRefresh,
    onSettings,
    onCollapse,
  }: {
    chats: Chat[];
    activeId: string | null;
    settings: SettingsSnapshot | null;
    onSelect: (id: string) => void;
    onNew: () => void;
    onDelete: (id: string) => void;
    onRefresh?: () => void;
    onSettings: () => void;
    onCollapse: () => void;
  },
  ref: ForwardedRef<HTMLDivElement>
) {
  const [searching, setSearching] = useState(false);
  const [query, setQuery] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return chats;
    return chats.filter(
      (chat) =>
        chat.title.toLowerCase().includes(needle) ||
        (chat.preview ?? '').toLowerCase().includes(needle)
    );
  }, [chats, query]);

  return (
    <aside ref={ref} className="sidebar">
      <div className="sidebar-inner">
        <div className="sidebar-top">
          <button
            type="button"
            className="sidebar-logo"
            onClick={onNew}
            aria-label="New chat"
            title="New chat"
          >
            <NexusLogo size={28} />
          </button>
          {searching ? (
            <div className="sidebar-search">
              <Search size={16} />
              <input
                ref={inputRef}
                autoFocus
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search chats"
                aria-label="Search chats"
              />
              <button
                type="button"
                className="icon-btn tiny"
                onClick={() => {
                  setSearching(false);
                  setQuery('');
                }}
                aria-label="Close search"
              >
                <X size={15} />
              </button>
            </div>
          ) : (
            <div className="sidebar-tools">
              <button
                type="button"
                className="icon-btn"
                onClick={() => {
                  setSearching(true);
                  window.setTimeout(() => inputRef.current?.focus(), 30);
                }}
                aria-label="Search chats"
                title="Search chats"
              >
                <Search size={18} />
              </button>
              {onRefresh && (
                <button
                  type="button"
                  className="icon-btn"
                  onClick={onRefresh}
                  aria-label="Refresh chats"
                  title="Refresh chats"
                >
                  <RefreshCw size={18} />
                </button>
              )}
              <button
                type="button"
                className="icon-btn collapse-btn"
                onClick={onCollapse}
                aria-label="Collapse sidebar"
                title="Collapse sidebar"
              >
                <SidebarToggleIcon filled />
              </button>
            </div>
          )}
        </div>

        <button type="button" className="new-chat" onClick={onNew}>
          <Plus size={17} />
          <span>New chat</span>
        </button>

        <h2 className="sidebar-heading">Chats</h2>

        <div className="chat-list">
          {filtered.length === 0 && (
            <div className="chat-list-empty">
              <MessageSquare size={20} />
              <span>{query ? 'No matching chats' : 'Your conversations will appear here'}</span>
            </div>
          )}
          {filtered.map((chat) => (
            <div key={chat.id} className={`chat-item ${chat.id === activeId ? 'is-active' : ''}`}>
              <button type="button" className="chat-open" onClick={() => onSelect(chat.id)}>
                <span className="chat-title">{chat.title || 'New chat'}</span>
                <span className="chat-meta">
                  {chat.preview ? <span className="chat-preview">{chat.preview}</span> : null}
                  <span className="chat-time">{relativeTime(chat.updated_at)}</span>
                </span>
              </button>
              <button
                type="button"
                className="chat-delete"
                aria-label={`Delete ${chat.title}`}
                title="Delete chat"
                onClick={() => onDelete(chat.id)}
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}
        </div>

        <div className="sidebar-footer">
          <span className="avatar" aria-hidden="true">
            {initials(settings?.user_name ?? 'User')}
          </span>
          <div className="user-meta">
            <span className="user-name">{settings?.user_name ?? 'User'}</span>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onSettings}
            aria-label="Settings"
            title="Settings"
          >
            <Settings size={17} />
          </button>
        </div>
      </div>
    </aside>
  );
});

// Memoised for the same reason as ChatView: App re-renders per composer
// keystroke, and with stable callbacks the chat list bails out of those.
export default memo(Sidebar);
