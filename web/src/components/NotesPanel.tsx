import { Loader2, Plus, ShieldAlert, Trash2 } from 'lucide-react';
import type { Note } from '../api';

export function NotesPanel({
  notes,
  newNoteKey,
  setNewNoteKey,
  newNoteValue,
  setNewNoteValue,
  addingNote,
  addNote,
  removeNote,
}: {
  notes: Note[];
  newNoteKey: string;
  setNewNoteKey: (value: string) => void;
  newNoteValue: string;
  setNewNoteValue: (value: string) => void;
  addingNote: boolean;
  addNote: () => void;
  removeNote: (key: string) => void;
}) {
  return (
    <section className="settings-section" style={{ marginTop: 20 }}>
      <div className="section-title">
        <ShieldAlert size={17} />
        <h3>User notes (model memory)</h3>
      </div>
      <p className="section-note">
        These are facts the nexus remembers about you across conversations. The model may have
        written some of these itself — review and remove anything incorrect or outdated.
      </p>
      {notes.length > 0 ? (
        <div className="custom-model-list">
          {notes.map((note) => (
            <div key={note.key} className="custom-model-item">
              <span className="custom-model-name">{note.key}</span>
              <span className="custom-model-id" title={note.value}>
                {note.value}
              </span>
              <button
                type="button"
                className="icon-btn danger"
                onClick={() => removeNote(note.key)}
                aria-label={`Remove note ${note.key}`}
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}
        </div>
      ) : (
        <p className="section-note">No user notes saved yet.</p>
      )}
      <div className="two-col" style={{ marginTop: 10 }}>
        <label className="field">
          <span className="field-label">Key</span>
          <input
            type="text"
            value={newNoteKey}
            onChange={(event) => setNewNoteKey(event.target.value)}
            placeholder="e.g. editor"
            spellCheck={false}
          />
        </label>
        <label className="field">
          <span className="field-label">Value</span>
          <input
            type="text"
            value={newNoteValue}
            onChange={(event) => setNewNoteValue(event.target.value)}
            placeholder="e.g. prefers neovim"
            spellCheck={false}
          />
        </label>
      </div>
      <div className="test-row">
        <button
          type="button"
          className="btn-tonal"
          onClick={addNote}
          disabled={addingNote || !newNoteKey.trim() || !newNoteValue.trim()}
        >
          {addingNote ? <Loader2 size={15} className="spin" /> : <Plus size={15} />}
          Add note
        </button>
      </div>
    </section>
  );
}
