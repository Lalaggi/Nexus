import { FileText, User } from 'lucide-react';
import type { SettingsSnapshot } from '../types';
import type { Note } from '../api';
import { NotesPanel } from './NotesPanel';

export function PersonalisationPanel({
  settings,
  userName,
  setUserName,
  temperature,
  setTemperature,
  customInstructions,
  setCustomInstructions,
  notes,
  newNoteKey,
  setNewNoteKey,
  newNoteValue,
  setNewNoteValue,
  addingNote,
  addNote,
  removeNote,
}: {
  settings: SettingsSnapshot;
  userName: string;
  setUserName: (value: string) => void;
  temperature: number;
  setTemperature: (value: number) => void;
  customInstructions: string;
  setCustomInstructions: (value: string) => void;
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
    <>
      <section className="settings-section">
        <div className="section-title">
          <User size={17} />
          <h3>Nexus</h3>
        </div>
        <div className="two-col">
          <label className="field">
            <span className="field-label">Your name</span>
            <input
              type="text"
              value={userName}
              onChange={(event) => setUserName(event.target.value)}
              maxLength={60}
            />
          </label>
          <label className="field">
            <span className="field-label">
              Temperature <em>{temperature.toFixed(1)}</em>
            </span>
            <input
              type="range"
              min={0}
              max={1.5}
              step={0.1}
              value={temperature}
              onChange={(event) => setTemperature(Number(event.target.value))}
            />
          </label>
        </div>
        <p className="section-note">
          Default: {settings.default_model?.name ?? 'Nemotron 3.5 Super VL'}. Up to
          {settings.max_tool_steps} tool steps per turn.
        </p>
      </section>

      <section className="settings-section">
        <div className="section-title">
          <FileText size={17} />
          <h3>Custom instructions / About me</h3>
        </div>
        <textarea
          className="custom-instructions"
          value={customInstructions}
          onChange={(event) => setCustomInstructions(event.target.value)}
          rows={6}
          placeholder="e.g. You mainly use nvim as your code editor. Never recommend nano. Prefer concise answers."
          spellCheck={false}
        />
        <p className="section-note">
          Permanent instructions that are included in every conversation. Use these to set lasting
          preferences (for example, your preferred editor, operating system, or answer style). Keep
          it short — these are sent with every message.
        </p>
      </section>

      <NotesPanel
        notes={notes}
        newNoteKey={newNoteKey}
        setNewNoteKey={setNewNoteKey}
        newNoteValue={newNoteValue}
        setNewNoteValue={setNewNoteValue}
        addingNote={addingNote}
        addNote={addNote}
        removeNote={removeNote}
      />
    </>
  );
}
