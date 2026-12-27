import { useMemo, useState } from 'react';
import {
  Check,
  ExternalLink,
  FileText,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Star,
  Trash2,
} from 'lucide-react';
import type {
  CatalogModel,
  OpenRouterProvider,
  ProviderAccount,
  ProviderInfo,
  SettingsSnapshot,
} from '../types';
import {
  createProviderAccount,
  deleteProviderAccount,
  setProviderAccountDefault,
  updateProviderAccount,
} from '../api';
import type { TestResult } from './SettingsDialog';

function ProviderAccounts({
  provider,
  accounts,
  settings,
  onRefreshSettings,
  onNotify,
  onTest,
}: {
  provider: ProviderInfo;
  accounts: ProviderAccount[];
  settings: SettingsSnapshot;
  onRefreshSettings: () => Promise<SettingsSnapshot>;
  onNotify: (message: string) => void;
  onTest: (provider: string, accountId?: string) => Promise<TestResult>;
}) {
  const [adding, setAdding] = useState(false);
  const [label, setLabel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [zdr, setZdr] = useState(false);
  const [makeDefault, setMakeDefault] = useState(accounts.length === 0);
  const [busy, setBusy] = useState('');
  const [testingId, setTestingId] = useState('');
  const [results, setResults] = useState<Record<string, TestResult>>({});
  const [editingId, setEditingId] = useState('');
  const [editLabel, setEditLabel] = useState('');
  const [editKey, setEditKey] = useState('');
  const [editBase, setEditBase] = useState('');
  const [editZdr, setEditZdr] = useState(false);
  const [deletingId, setDeletingId] = useState('');

  const refresh = async (message: string) => {
    await onRefreshSettings();
    onNotify(message);
  };

  const addAccount = async () => {
    if (!apiKey.trim()) return;
    setBusy('add');
    try {
      await createProviderAccount(provider.id, {
        label: label.trim() || undefined,
        api_key: apiKey.trim(),
        base_url: baseUrl.trim() || undefined,
        zdr: provider.id === 'openrouter' ? zdr : undefined,
        is_default: makeDefault,
      });
      setLabel('');
      setApiKey('');
      setBaseUrl('');
      setZdr(false);
      setMakeDefault(false);
      setAdding(false);
      await refresh(`Added ${provider.label} key.`);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not add provider key.');
    } finally {
      setBusy('');
    }
  };

  const patchAccount = async (
    id: string,
    body: Parameters<typeof updateProviderAccount>[1],
    message: string
  ) => {
    setBusy(id);
    try {
      await updateProviderAccount(id, body);
      await refresh(message);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not update provider key.');
    } finally {
      setBusy('');
    }
  };

  const removeAccount = async (id: string) => {
    setBusy(id);
    try {
      await deleteProviderAccount(id);
      setDeletingId('');
      await refresh(`Removed ${provider.label} key.`);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not remove provider key.');
    } finally {
      setBusy('');
    }
  };

  const makeAccountDefault = async (id: string) => {
    setBusy(id);
    try {
      await setProviderAccountDefault(id);
      await refresh(`Default ${provider.label} key updated.`);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not set default key.');
    } finally {
      setBusy('');
    }
  };

  const testAccount = async (id: string) => {
    setTestingId(id);
    try {
      const result = await onTest(provider.id, id);
      setResults((prev) => ({ ...prev, [id]: result }));
    } catch (error) {
      setResults((prev) => ({ ...prev, [id]: { ok: false, error: String(error) } }));
    } finally {
      setTestingId('');
    }
  };

  const beginEdit = (account: ProviderAccount) => {
    setEditingId(account.id);
    setEditLabel(account.label);
    setEditKey('');
    setEditBase(account.base_url);
    setEditZdr(account.zdr === true);
    setDeletingId('');
  };

  const saveEdit = async (account: ProviderAccount) => {
    const body: Parameters<typeof updateProviderAccount>[1] = {
      label: editLabel.trim() || account.label,
      base_url: editBase.trim(),
      zdr: provider.id === 'openrouter' ? editZdr : undefined,
    };
    if (editKey.trim()) body.api_key = editKey.trim();
    await patchAccount(account.id, body, `Updated ${account.label}.`);
    setEditingId('');
    setEditKey('');
  };

  const docs = settings.providers.find((item) => item.id === provider.id)?.docs;
  const isOpenRouter = provider.id === 'openrouter';

  return (
    <div className="provider-account-group">
      <div className="provider-account-head">
        <strong>{provider.label}</strong>
        <span className="field-foot">
          {accounts.length} {accounts.length === 1 ? 'key' : 'keys'}
        </span>
        {docs && (
          <a href={docs} target="_blank" rel="noreferrer">
            Get a key <ExternalLink size={11} />
          </a>
        )}
      </div>

      {accounts.length === 0 && (
        <p className="section-note">No API key yet. Add one to use this provider.</p>
      )}

      <div className="custom-model-list">
        {accounts.map((account) => {
          const result = results[account.id];
          const editing = editingId === account.id;
          return (
            <div className="provider-account" key={account.id}>
              <div className="provider-account-row">
                <div className="provider-account-main">
                  <span className="provider-account-label">
                    {account.label}
                    {account.source === 'legacy' && <em> · from environment</em>}
                  </span>
                  <span className="provider-account-hint">{account.key_hint || 'saved'}</span>
                  <div className="provider-account-badges">
                    {account.is_default && <span className="account-badge default">Default</span>}
                    {account.zdr && <span className="account-badge zdr">ZDR required</span>}
                    {!account.enabled && <span className="account-badge off">Disabled</span>}
                    {account.model_count > 0 && (
                      <span className="account-badge">
                        {account.model_count} {account.model_count === 1 ? 'model' : 'models'}
                      </span>
                    )}
                    {account.base_url && (
                      <span className="account-badge" title={account.base_url}>
                        custom URL
                      </span>
                    )}
                  </div>
                </div>
                <div className="provider-account-actions">
                  <button
                    type="button"
                    className="btn-tonal small"
                    onClick={() => void testAccount(account.id)}
                    disabled={testingId === account.id}
                  >
                    {testingId === account.id ? (
                      <Loader2 size={13} className="spin" />
                    ) : (
                      <Check size={13} />
                    )}
                    Test
                  </button>
                  {!account.is_default && account.enabled && (
                    <button
                      type="button"
                      className="btn-tonal small"
                      onClick={() => void makeAccountDefault(account.id)}
                      disabled={busy === account.id}
                    >
                      <Star size={13} />
                      Make default
                    </button>
                  )}
                  {account.source === 'stored' && (
                    <>
                      <button
                        type="button"
                        className="icon-btn"
                        title={account.enabled ? 'Disable' : 'Enable'}
                        aria-label={account.enabled ? 'Disable key' : 'Enable key'}
                        onClick={() =>
                          void patchAccount(
                            account.id,
                            { enabled: !account.enabled },
                            `${account.label} ${account.enabled ? 'disabled' : 'enabled'}.`
                          )
                        }
                        disabled={busy === account.id}
                      >
                        {account.enabled ? <ShieldAlert size={14} /> : <ShieldCheck size={14} />}
                      </button>
                      <button
                        type="button"
                        className="btn-tonal small"
                        onClick={() => (editing ? setEditingId('') : beginEdit(account))}
                      >
                        {editing ? 'Cancel' : 'Edit'}
                      </button>
                      <button
                        type="button"
                        className="icon-btn danger"
                        title="Remove key"
                        aria-label={`Remove ${account.label}`}
                        onClick={() => setDeletingId(deletingId === account.id ? '' : account.id)}
                        disabled={busy === account.id}
                      >
                        <Trash2 size={14} />
                      </button>
                    </>
                  )}
                </div>
              </div>

              {result && (
                <span className={`test-result ${result.ok ? 'ok' : 'bad'}`}>
                  {result.ok ? <Check size={13} /> : <ShieldAlert size={13} />}
                  {result.ok ? result.detail : result.error}
                </span>
              )}

              {deletingId === account.id && (
                <div className="provider-account-confirm">
                  <span>Remove this key? Models bound to it stop working until you bind them elsewhere.</span>
                  <button
                    type="button"
                    className="btn-tonal danger"
                    onClick={() => void removeAccount(account.id)}
                    disabled={busy === account.id}
                  >
                    {busy === account.id ? <Loader2 size={13} className="spin" /> : <Trash2 size={13} />}
                    Remove
                  </button>
                  <button type="button" className="btn-tonal" onClick={() => setDeletingId('')}>
                    Cancel
                  </button>
                </div>
              )}

              {editing && (
                <div className="provider-account-edit">
                  <label className="field">
                    <span className="field-label">Label</span>
                    <input value={editLabel} onChange={(event) => setEditLabel(event.target.value)} />
                  </label>
                  <label className="field">
                    <span className="field-label">Replace API key</span>
                    <input
                      type="password"
                      value={editKey}
                      onChange={(event) => setEditKey(event.target.value)}
                      placeholder="Leave blank to keep the current key"
                      autoComplete="off"
                      spellCheck={false}
                    />
                  </label>
                  <label className="field">
                    <span className="field-label">Base URL (optional)</span>
                    <input
                      value={editBase}
                      onChange={(event) => setEditBase(event.target.value)}
                      placeholder="Provider default"
                      spellCheck={false}
                    />
                  </label>
                  {isOpenRouter && (
                    <label className="routing-toggle">
                      <span className="catalog-toggle">
                        <input
                          type="checkbox"
                          checked={editZdr}
                          onChange={(event) => setEditZdr(event.target.checked)}
                        />
                        <span className="catalog-toggle-thumb" />
                      </span>
                      <span>Require zero data retention for requests on this key</span>
                    </label>
                  )}
                  <div className="test-row">
                    <button
                      type="button"
                      className="btn-tonal"
                      onClick={() => void saveEdit(account)}
                      disabled={busy === account.id}
                    >
                      {busy === account.id ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                      Save
                    </button>
                    <button type="button" className="btn-tonal" onClick={() => setEditingId('')}>
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {!adding ? (
        <button type="button" className="btn-tonal" onClick={() => setAdding(true)}>
          <Plus size={15} />
          Add {provider.label} key
        </button>
      ) : (
        <div className="provider-account-add">
          <div className="two-col">
            <label className="field">
              <span className="field-label">Label</span>
              <input
                value={label}
                onChange={(event) => setLabel(event.target.value)}
                placeholder={provider.short_label}
                maxLength={60}
              />
            </label>
            <label className="field">
              <span className="field-label">API key</span>
              <input
                type="password"
                value={apiKey}
                onChange={(event) => setApiKey(event.target.value)}
                placeholder={provider.id === 'openrouter' ? 'sk-or-…' : 'nvapi-…'}
                autoComplete="off"
                spellCheck={false}
              />
            </label>
          </div>
          <label className="field">
            <span className="field-label">Base URL (optional)</span>
            <input
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="Provider default"
              spellCheck={false}
            />
          </label>
          <div className="provider-account-flags">
            {isOpenRouter && (
              <label className="routing-toggle">
                <span className="catalog-toggle">
                  <input
                    type="checkbox"
                    checked={zdr}
                    onChange={(event) => setZdr(event.target.checked)}
                  />
                  <span className="catalog-toggle-thumb" />
                </span>
                <span>Require ZDR for requests on this key</span>
              </label>
            )}
            <label className="routing-toggle">
              <span className="catalog-toggle">
                <input
                  type="checkbox"
                  checked={makeDefault}
                  onChange={(event) => setMakeDefault(event.target.checked)}
                />
                <span className="catalog-toggle-thumb" />
              </span>
              <span>Make this the provider default</span>
            </label>
          </div>
          <div className="test-row">
            <button
              type="button"
              className="btn-tonal"
              onClick={() => void addAccount()}
              disabled={busy === 'add' || !apiKey.trim()}
            >
              {busy === 'add' ? <Loader2 size={15} className="spin" /> : <Plus size={15} />}
              Add key
            </button>
            <button type="button" className="btn-tonal" onClick={() => setAdding(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export function ProviderPanel({
  settings,
  onRefreshSettings,
  onNotify,
  onTest,
  runTest,
  testing,
  test,
  openrouterOrder,
  setOpenrouterOrder,
  openrouterOnly,
  setOpenrouterOnly,
  openrouterIgnore,
  setOpenrouterIgnore,
  openrouterAllowFallbacks,
  setOpenrouterAllowFallbacks,
  openrouterProviders,
  loadingOpenRouterProviders,
  loadOpenRouterProviders,
  setProviderMode,
}: {
  settings: SettingsSnapshot;
  onRefreshSettings: () => Promise<SettingsSnapshot>;
  onNotify: (message: string) => void;
  onTest: (provider: string, accountId?: string) => Promise<TestResult>;
  runTest: () => void;
  testing: boolean;
  test: TestResult | null;
  openrouterOrder: string;
  setOpenrouterOrder: (value: string) => void;
  openrouterOnly: string;
  setOpenrouterOnly: (value: string) => void;
  openrouterIgnore: string;
  setOpenrouterIgnore: (value: string) => void;
  openrouterAllowFallbacks: boolean;
  setOpenrouterAllowFallbacks: (value: boolean) => void;
  openrouterProviders: OpenRouterProvider[];
  loadingOpenRouterProviders: boolean;
  loadOpenRouterProviders: () => void;
  setProviderMode: (slug: string, mode: 'default' | 'allow' | 'block') => void;
}) {
  const allowSet = new Set(
    openrouterOnly.split(',').map((item) => item.trim()).filter(Boolean)
  );
  const blockSet = new Set(
    openrouterIgnore.split(',').map((item) => item.trim()).filter(Boolean)
  );
  const providerMode = (slug: string): 'default' | 'allow' | 'block' => {
    if (allowSet.has(slug)) return 'allow';
    if (blockSet.has(slug)) return 'block';
    return 'default';
  };
  return (
    <section className="settings-section provider-section">
      <div className="section-title">
        <KeyRound size={17} />
        <h3>Model provider</h3>
      </div>
      <p className="section-note">
        Each provider can hold several named API keys. Models are bound to a specific key in the
        catalog below, so a confidential ZDR key and a separate non-ZDR key never get mixed up.
      </p>
      <div className="account-providers">
        {settings.providers.map((item) => (
          <ProviderAccounts
            key={item.id}
            provider={item}
            accounts={item.accounts}
            settings={settings}
            onRefreshSettings={onRefreshSettings}
            onNotify={onNotify}
            onTest={onTest}
          />
        ))}
      </div>

      <div className="test-row">
        <button type="button" className="btn-tonal" onClick={runTest} disabled={testing}>
          {testing ? <Loader2 size={15} className="spin" /> : <KeyRound size={15} />}
          Test preferred provider
        </button>
        {test && (
          <span className={`test-result ${test.ok ? 'ok' : 'bad'}`}>
            {test.ok ? <Check size={14} /> : <ShieldAlert size={14} />}
            {test.ok ? test.detail : test.error}
          </span>
        )}
      </div>

      <div className="provider-routing">
        <div className="section-title">
          <ShieldCheck size={16} />
          <h3>OpenRouter provider routing</h3>
        </div>
        <p className="section-note">
          OpenRouter routes each request to an upstream provider. Prefer or block providers here.
          Leave both lists empty to let OpenRouter choose automatically. The allowlist and
          blocklist are mutually exclusive.
        </p>
        <div className="routing-fields">
          <label className="field">
            <span className="field-label">Allow only these providers</span>
            <input
              type="text"
              value={openrouterOnly}
              onChange={(event) => {
                const value = event.target.value;
                setOpenrouterOnly(value);
                if (value.trim()) setOpenrouterIgnore('');
              }}
              placeholder="anthropic, openai, google-ai-studio"
              spellCheck={false}
            />
            <span className="field-foot">
              Comma-separated provider slugs. Setting this clears the blocklist.
            </span>
          </label>
          <label className="field">
            <span className="field-label">Block these providers</span>
            <input
              type="text"
              value={openrouterIgnore}
              onChange={(event) => {
                const value = event.target.value;
                setOpenrouterIgnore(value);
                if (value.trim()) setOpenrouterOnly('');
              }}
              placeholder="deepinfra, together"
              spellCheck={false}
            />
            <span className="field-foot">
              Comma-separated provider slugs. Setting this clears the allowlist.
            </span>
          </label>
          <label className="field">
            <span className="field-label">Preferred order</span>
            <input
              type="text"
              value={openrouterOrder}
              onChange={(event) => setOpenrouterOrder(event.target.value)}
              placeholder="anthropic, openai"
              spellCheck={false}
            />
            <span className="field-foot">
              Optional. OpenRouter tries these providers first, in order.
            </span>
          </label>
        </div>
        <label className="routing-toggle">
          <span className="catalog-toggle">
            <input
              type="checkbox"
              checked={openrouterAllowFallbacks}
              onChange={(event) => setOpenrouterAllowFallbacks(event.target.checked)}
            />
            <span className="catalog-toggle-thumb" />
          </span>
          <span>Allow fallbacks to other providers when preferred ones are unavailable</span>
        </label>
        <div className="routing-actions">
          <button
            type="button"
            className="btn-tonal"
            onClick={loadOpenRouterProviders}
            disabled={loadingOpenRouterProviders}
          >
            {loadingOpenRouterProviders ? (
              <Loader2 size={15} className="spin" />
            ) : (
              <RefreshCw size={15} />
            )}
            Load provider list
          </button>
          {openrouterProviders.length > 0 && (
            <span className="field-foot">{openrouterProviders.length} providers loaded</span>
          )}
        </div>
        {openrouterProviders.length > 0 && (
          <div className="routing-provider-list">
            {openrouterProviders.map((item) => (
              <div className="routing-provider-row" key={item.slug}>
                <div>
                  <strong>{item.name}</strong>
                  <code>{item.slug}</code>
                </div>
                <select
                  value={providerMode(item.slug)}
                  onChange={(event) =>
                    setProviderMode(
                      item.slug,
                      event.target.value as 'default' | 'allow' | 'block'
                    )
                  }
                >
                  <option value="default">Default</option>
                  <option value="allow">Allow</option>
                  <option value="block">Block</option>
                </select>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}

export function ModelCatalogPanel({
  settings,
  catalogModels,
  setCatalogModels,
  catalogSearch,
  setCatalogSearch,
  syncing,
  handleSyncCatalog,
  handleToggleCatalog,
  handleSetDefaultCatalog,
  handleSetCatalogAccount,
  handleAddCatalogModel,
  addModelProvider,
  setAddModelProvider,
  addModelId,
  setAddModelId,
  addModelName,
  setAddModelName,
  addingCatalogModel,
}: {
  settings: SettingsSnapshot | null;
  catalogModels: CatalogModel[];
  setCatalogModels: (value: CatalogModel[]) => void;
  catalogSearch: string;
  setCatalogSearch: (value: string) => void;
  syncing: boolean;
  handleSyncCatalog: () => void;
  handleToggleCatalog: (catalog_id: string, enabled: boolean) => void;
  handleSetDefaultCatalog: (catalog_id: string) => void;
  handleSetCatalogAccount: (catalog_id: string, account_id: string) => void;
  handleAddCatalogModel: () => void;
  addModelProvider: 'nim' | 'openrouter';
  setAddModelProvider: React.Dispatch<React.SetStateAction<'nim' | 'openrouter'>>;
  addModelId: string;
  setAddModelId: React.Dispatch<React.SetStateAction<string>>;
  addModelName: string;
  setAddModelName: React.Dispatch<React.SetStateAction<string>>;
  addingCatalogModel: boolean;
}) {
  const providerById = new Map<string, ProviderInfo>(
    (settings?.providers ?? []).map((p) => [p.id, p])
  );
  const available = new Set<string>(
    (settings?.providers ?? []).filter((p) => p.available).map((p) => p.id)
  );
  const q = catalogSearch.trim().toLowerCase();

  const providerName = (id: string) => providerById.get(id)?.label ?? id;
  const accountsByProvider = new Map<string, ProviderAccount[]>();
  for (const account of settings?.provider_accounts ?? []) {
    accountsByProvider.set(account.provider, [
      ...(accountsByProvider.get(account.provider) ?? []),
      account,
    ]);
  }

  const defaultModel = catalogModels.find((m) => m.is_default);
  const enabledModels = catalogModels.filter((m) => m.enabled && !m.is_default);
  const disabledModels = catalogModels.filter((m) => !m.enabled);

  const sortByName = (a: CatalogModel, b: CatalogModel) => a.name.localeCompare(b.name);

  const [showAll, setShowAll] = useState(false);

  // When searching, show all matching models regardless of enabled state.
  // Otherwise: default first, then enabled alphabetical, then disabled
  // (only when Show all has been clicked).
  const visibleCatalog = useMemo(() => {
    const hasSearch = q.length > 0;
    let items: CatalogModel[] = [];
    if (defaultModel) items.push(defaultModel);
    items = items.concat(enabledModels.sort(sortByName));
    if (hasSearch || showAll) {
      items = items.concat(disabledModels.sort(sortByName));
    }
    if (!hasSearch) return items;
    return items.filter(
      (m) =>
        m.name.toLowerCase().includes(q) ||
        m.model_id.toLowerCase().includes(q) ||
        m.provider.toLowerCase().includes(q)
    );
  }, [catalogModels, defaultModel, enabledModels, disabledModels, showAll, q]);

  const starTitle = (model: CatalogModel) => {
    if (!model.enabled) return 'Enable this model to make it the default';
    return model.is_default ? 'Default model' : 'Set as default';
  };

  return (
    <section className="settings-section catalog-section">
      <div className="section-title">
        <FileText size={17} />
        <h3>Model catalog</h3>
      </div>
      <p className="section-note">
        Enable the models you want to use and pick a default (filled star). Only enabled models
        appear in the message composer. The model ID shown is what's sent to the provider API — it
        is never renamed.
      </p>
      <div className="catalog-toolbar">
        <button type="button" className="btn-tonal" onClick={handleSyncCatalog} disabled={syncing}>
          {syncing ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />}
          Sync models
        </button>
        <div className="catalog-search">
          <Search size={16} />
          <input
            type="text"
            value={catalogSearch}
            onChange={(event) => setCatalogSearch(event.target.value)}
            placeholder="Search for a model…"
          />
        </div>
      </div>
      {visibleCatalog.length === 0 ? (
        <p className="section-note">No models match your search.</p>
      ) : (
        <>
          {visibleCatalog.map((model) => {
            const isDefault = model.is_default;
            const isEnabled = model.enabled;
            const showStar = isEnabled && !isDefault;
            const provider = providerName(model.provider);
            return (
              <div
                key={model.id}
                className={`catalog-card ${isEnabled ? '' : 'catalog-card-disabled'}`}
              >
                <div className="catalog-card-row1">
                  <span className="catalog-card-name">{model.name}</span>
                  <button
                    type="button"
                    className={`catalog-star ${isDefault ? 'filled' : ''}`}
                    disabled={!isEnabled}
                    onClick={() => {
                      if (!isEnabled) return;
                      handleSetDefaultCatalog(model.id);
                    }}
                    aria-label={starTitle(model)}
                    title={starTitle(model)}
                  >
                    {isDefault ? (
                      <Star size={16} className="star-filled" />
                    ) : showStar ? (
                      <Star size={16} className="star-empty" />
                    ) : null}
                  </button>
                </div>
                <div className="catalog-card-row2">
                  <code className="catalog-card-id">{model.model_id}</code>
                  <label className="catalog-toggle">
                    <input
                      type="checkbox"
                      checked={isEnabled}
                      onChange={(event) => handleToggleCatalog(model.id, event.target.checked)}
                      disabled={!available.has(model.provider)}
                    />
                    <span className="catalog-toggle-thumb" />
                  </label>
                  <span className="catalog-card-provider">{provider}</span>
                  {model.account_missing ? (
                    <span className="account-badge off">Missing key</span>
                  ) : !available.has(model.provider) ? (
                    <span className="account-badge off">No key</span>
                  ) : null}
                  {accountsByProvider.get(model.provider)?.length ? (
                    <select
                      className="catalog-account-select"
                      value={model.account_id}
                      onChange={(event) =>
                        handleSetCatalogAccount(model.id, event.target.value)
                      }
                      title="API key used for this model"
                    >
                      <option value="">Default key</option>
                      {model.account_missing && (
                        <option value={model.account_id}>Missing key — rebind</option>
                      )}
                      {(accountsByProvider.get(model.provider) ?? []).map((account) => (
                        <option key={account.id} value={account.id}>
                          {account.label}
                        </option>
                      ))}
                    </select>
                  ) : null}
                </div>
              </div>
            );
          })}
          {!q && disabledModels.length > 0 && (
            <button
              type="button"
              className="btn-tonal catalog-show-all"
              onClick={() => setShowAll(!showAll)}
            >
              {showAll ? 'Hide all models' : `Show all models (${disabledModels.length} disabled)`}
            </button>
          )}
        </>
      )}

      <div className="catalog-add">
        <div className="section-title" style={{ marginTop: 24 }}>
          <Plus size={17} />
          <h3>Add model to catalog</h3>
        </div>
        <p className="section-note">
          Manually add any model ID from NVIDIA NIM or OpenRouter (useful for providers without a
          public model list). The model is added disabled.
        </p>
        <div className="two-col">
          <label className="field">
            <span className="field-label">Provider</span>
            <select
              value={addModelProvider}
              onChange={(event) => setAddModelProvider(event.target.value as 'nim' | 'openrouter')}
            >
              <option value="nim">NVIDIA NIM</option>
              <option value="openrouter">OpenRouter</option>
            </select>
          </label>
          <label className="field">
            <span className="field-label">Model ID</span>
            <input
              type="text"
              value={addModelId}
              onChange={(event) => setAddModelId(event.target.value)}
              placeholder="e.g. nvidia/nemotron-3.5-super-vl-120b-a12b"
            />
          </label>
        </div>
        <label className="field">
          <span className="field-label">Display name (optional)</span>
          <input
            type="text"
            value={addModelName}
            onChange={(event) => setAddModelName(event.target.value)}
            placeholder="e.g. Nemotron 3.5 Super VL"
          />
        </label>
        <div className="test-row">
          <button
            type="button"
            className="btn-tonal"
            onClick={handleAddCatalogModel}
            disabled={addingCatalogModel || !addModelId.trim()}
          >
            {addingCatalogModel ? <Loader2 size={15} className="spin" /> : <Plus size={15} />}
            Add model
          </button>
        </div>
      </div>
    </section>
  );
}
