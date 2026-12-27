import { BarChart3, Globe2, ShieldAlert, ShieldCheck, Terminal } from 'lucide-react';
import type { SettingsSnapshot } from '../types';

export function StatsPanel({
  settings,
  sandbox,
  browser,
  searxngOk,
}: {
  settings: SettingsSnapshot;
  sandbox: SettingsSnapshot['sandbox'];
  browser?: SettingsSnapshot['browser'];
  searxngOk: boolean | null;
}) {
  return (
    <>
      <section className="settings-section">
        <div className="section-title">
          <Terminal size={17} />
          <h3>Code sandbox</h3>
          <span className={`status-pill ${sandbox.available ? 'good' : 'warn'}`}>
            {sandbox.available ? <ShieldCheck size={13} /> : <ShieldAlert size={13} />}
            {sandbox.available ? 'Ready' : 'Not ready'}
          </span>
        </div>
        <p className="section-note">{sandbox.detail}</p>
        {sandbox.warning && (
          <p className="section-note" style={{ color: 'var(--warn, #b45309)' }}>
            {sandbox.warning}
          </p>
        )}
        <div className="kv">
          <span>Mode</span>
          <code>{sandbox.mode}</code>
        </div>
        {sandbox.version && (
          <div className="kv">
            <span>Runtime</span>
            <code>{sandbox.version}</code>
          </div>
        )}
        <div className="kv">
          <span>Image</span>
          <code>{sandbox.image_name}</code>
        </div>
        {!sandbox.available && (
          <div className="command-box">
            <code>./scripts/build-sandbox.sh</code>
          </div>
        )}
        <p className="section-note tiny">
          Rootless Podman · all capabilities dropped · read-only root · memory and PID limits ·
          private-IP destinations blocked in commands; no host firewall is installed by default.
        </p>
      </section>

      <section className="settings-section">
        <div className="section-title">
          <Globe2 size={17} />
          <h3>Headless browser</h3>
          <span
            className={`status-pill ${browser?.enabled && browser?.available ? 'good' : 'warn'}`}
          >
            {browser?.enabled && browser?.available ? (
              <ShieldCheck size={13} />
            ) : (
              <ShieldAlert size={13} />
            )}
            {browser?.enabled ? (browser.available ? 'Ready' : 'Not ready') : 'Disabled'}
          </span>
        </div>
        <p className="section-note">{browser?.detail ?? 'Browser status unavailable.'}</p>
        {browser?.enabled && (
          <>
            <div className="kv">
              <span>Mode</span>
              <code>{browser.mode}</code>
            </div>
            <div className="kv">
              <span>Image</span>
              <code>{browser.image_name}</code>
            </div>
            <div className="kv">
              <span>State</span>
              <code>{browser.running ? 'Running' : 'Starts on first use'}</code>
            </div>
          </>
        )}
        {!browser?.available && browser?.enabled && (
          <div className="command-box">
            <code>./scripts/build-browser.sh</code>
          </div>
        )}
        <p className="section-note tiny">
          Separate long-lived Chromium container · no host mounts · CDP on loopback only ·
          private/loopback destinations blocked per-request; enables the browser_* tools only
          when ASSISTANT_BROWSER_ENABLED=true.
        </p>
      </section>

      <section className="settings-section">
        <div className="section-title">
          <BarChart3 size={17} />
          <h3>Storage & search</h3>
        </div>
        <div className="kv">
          <span>Uploads</span>
          <code>{settings.paths.uploads}</code>
        </div>
        <div className="kv">
          <span>Outputs</span>
          <code>{settings.paths.outputs}</code>
        </div>
        <div className="kv">
          <span>SearXNG</span>
          <span className={`inline-status ${searxngOk === false ? 'bad' : 'good'}`}>
            {searxngOk === null ? 'Checking…' : searxngOk ? 'Connected' : 'Unreachable'}
          </span>
        </div>
        <p className="section-note tiny">
          API keys are stored in the local SQLite database. For extra safety set
          <code> NVIDIA_API_KEY </code> or <code> OPENROUTER_API_KEY </code> in <code>.env</code>{' '}
          instead.
        </p>
      </section>
    </>
  );
}
