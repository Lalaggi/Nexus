import {
  Check,
  ExternalLink,
  KeyRound,
  Loader2,
  Mail,
  ShieldAlert,
} from 'lucide-react';
import type { SettingsSnapshot } from '../types';
import type { TestResult } from './SettingsDialog';

export function IntegrationsPanel({
  settings,
  emailKey,
  setEmailKey,
  emailMailboxId,
  setEmailMailboxId,
  emailSignature,
  setEmailSignature,
  clearEmail,
  setClearEmail,
  runTestEmail,
  testingEmail,
  emailTest,
  githubPat,
  setGithubPat,
  gitlabPat,
  setGitlabPat,
  clearGitHub,
  setClearGitHub,
  clearGitLab,
  setClearGitLab,
}: {
  settings: SettingsSnapshot;
  emailKey: string;
  setEmailKey: (value: string) => void;
  emailMailboxId: string;
  setEmailMailboxId: (value: string) => void;
  emailSignature: string;
  setEmailSignature: (value: string) => void;
  clearEmail: boolean;
  setClearEmail: (value: boolean) => void;
  runTestEmail: () => void;
  testingEmail: boolean;
  emailTest: TestResult | null;
  githubPat: string;
  setGithubPat: (value: string) => void;
  gitlabPat: string;
  setGitlabPat: (value: string) => void;
  clearGitHub: boolean;
  setClearGitHub: (value: boolean) => void;
  clearGitLab: boolean;
  setClearGitLab: (value: boolean) => void;
}) {
  const configured = settings.email.configured;
  const address = settings.email.address || '(not set)';
  const keyHint = settings.email.key_hint ? `saved ${settings.email.key_hint}` : '';
  const githubConfigured = settings.keys.github.set;
  const gitlabConfigured = settings.keys.gitlab.set;
  return (
    <section className="settings-section integrations-section">
      <div className="section-title">
        <Mail size={17} />
        <h3>Integrations</h3>
      </div>
      <p className="section-note">
        Nexus can read mail from its OpenEmail mailbox and reply to existing threads. It cannot
        start a new thread or write to an arbitrary address. Replies send immediately. Credentials
        are stored encrypted in the database.
      </p>
      <label className="field">
        <span className="field-label">
          OpenEmail app password
          {configured && !clearEmail && <em>{keyHint}</em>}
        </span>
        <input
          type="password"
          value={emailKey}
          onChange={(event) => {
            setEmailKey(event.target.value);
            if (event.target.value) setClearEmail(false);
          }}
          placeholder={configured ? 'Paste a new app password to replace' : 'oemp_…'}
          autoComplete="off"
          spellCheck={false}
        />
        <span className="field-foot">
          Create a mailbox app password with send scope in{' '}
          <a href="https://app.open.email" target="_blank" rel="noreferrer">
            OpenEmail <ExternalLink size={11} />
          </a>
          {configured && !clearEmail && (
            <button
              type="button"
              className={clearEmail ? 'danger' : ''}
              onClick={() => setClearEmail(!clearEmail)}
            >
              {clearEmail ? 'Will be removed' : 'Remove'}
            </button>
          )}
        </span>
      </label>
      <label className="field">
        <span className="field-label">Mailbox ID</span>
        <input
          type="text"
          value={emailMailboxId}
          onChange={(event) => setEmailMailboxId(event.target.value)}
          placeholder="01M9… (auto-detected from an app password)"
          autoComplete="off"
          spellCheck={false}
        />
        <span className="field-foot">
          Optional with a mailbox app password: Test connection discovers it. Required for account
          API keys.
        </span>
      </label>
      <label className="field">
        <span className="field-label">Reply signature</span>
        <input
          type="text"
          value={emailSignature}
          onChange={(event) => setEmailSignature(event.target.value)}
          placeholder="— Nexus, an AI assistant"
          autoComplete="off"
        />
      </label>
      <div className="test-row">
        <button
          type="button"
          className="btn-tonal"
          onClick={runTestEmail}
          disabled={testingEmail || (!emailKey.trim() && !configured) || clearEmail}
        >
          {testingEmail ? <Loader2 size={15} className="spin" /> : <KeyRound size={15} />}
          Test connection
        </button>
        {emailTest && (
          <span className={`test-result ${emailTest.ok ? 'ok' : 'bad'}`}>
            {emailTest.ok ? <Check size={14} /> : <ShieldAlert size={14} />}
            {emailTest.ok ? emailTest.detail : emailTest.error}
          </span>
        )}
      </div>
      {configured && address !== '(not set)' && (
        <div className="test-row">
          <span className="field-foot">
            Configured mailbox: <b>{address}</b>
          </span>
        </div>
      )}

      <div className="settings-section" style={{ marginTop: 24 }}>
        <div className="section-title">
          <KeyRound size={17} />
          <h3>GitHub / GitLab (agent account)</h3>
        </div>
        <p className="section-note">
          Fine-grained personal access tokens for the agent&rsquo;s own OpenSource account. Stored
          encrypted in the database and injected into the code sandbox as <code>GITHUB_TOKEN</code>{' '}
          and <code>GITLAB_TOKEN</code>
          environment variables &mdash; never written to the workspace or logged. Use
          repository-scoped fine-grained PATs with read/write contents and read/write issues (+ pull
          requests on GitHub / merge requests on GitLab).
        </p>
        <label className="field">
          <span className="field-label">
            GitHub PAT
            {githubConfigured && !clearGitHub && <em>saved {settings.keys.github.hint}</em>}
          </span>
          <input
            type="password"
            value={githubPat}
            onChange={(event) => {
              setGithubPat(event.target.value);
              if (event.target.value) setClearGitHub(false);
            }}
            placeholder={githubConfigured ? 'Paste a new token to replace' : 'github_pat_…'}
            autoComplete="off"
            spellCheck={false}
          />
          <span className="field-foot">
            <a
              href="https://github.com/settings/personal-access-tokens/fine-grained"
              target="_blank"
              rel="noreferrer"
            >
              Create a fine-grained PAT <ExternalLink size={11} />
            </a>
            {githubConfigured && (
              <button
                type="button"
                className={clearGitHub ? 'danger' : ''}
                onClick={() => setClearGitHub(!clearGitHub)}
              >
                {clearGitHub ? 'Will be removed' : 'Remove'}
              </button>
            )}
          </span>
        </label>
        <label className="field">
          <span className="field-label">
            GitLab PAT
            {gitlabConfigured && !clearGitLab && <em>saved {settings.keys.gitlab.hint}</em>}
          </span>
          <input
            type="password"
            value={gitlabPat}
            onChange={(event) => {
              setGitlabPat(event.target.value);
              if (event.target.value) setClearGitLab(false);
            }}
            placeholder={gitlabConfigured ? 'Paste a new token to replace' : 'glpat-…'}
            autoComplete="off"
            spellCheck={false}
          />
          <span className="field-foot">
            <a
              href="https://gitlab.com/-/user_settings/personal_access_tokens"
              target="_blank"
              rel="noreferrer"
            >
              Create a fine-grained PAT <ExternalLink size={11} />
            </a>
            {gitlabConfigured && (
              <button
                type="button"
                className={clearGitLab ? 'danger' : ''}
                onClick={() => setClearGitLab(!clearGitLab)}
              >
                {clearGitLab ? 'Will be removed' : 'Remove'}
              </button>
            )}
          </span>
        </label>
      </div>
    </section>
  );
}
