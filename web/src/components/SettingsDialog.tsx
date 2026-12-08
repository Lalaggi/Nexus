import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BarChart3,
  Badge,
  Check,
  ChevronRight,
  Code,
  Copy,
  Delete,
  ExternalLink,
  FileText,
  KeyRound,
  Loader2,
  Mail,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Star,
  Terminal,
  Trash2,
  User,
  X,
} from 'lucide-react';
import type {
  CatalogModel,
  CustomModel,
  OpenRouterProvider,
  ProviderAccount,
  ProviderInfo,
  SettingsSnapshot,
} from '../types';
import {
  addCatalogModel,
  addCustomModel,
  createNote,
  createProviderAccount,
  deleteCatalogModel,
  deleteCustomModel,
  deleteNote,
  deleteProviderAccount,
  listCatalogModels,
  listCustomModels,
  listNotes,
  listOpenRouterProviders,
  setCatalogModelAccount,
  setCatalogModelDefault,
  setProviderAccountDefault,
  syncCatalogModels,
  toggleCatalogModel,
  updateProviderAccount,
  type Note,
} from '../api';

export interface SettingsPatch {
  provider: 'auto' | 'nim' | 'openrouter';
  user_name: string;
  temperature: number;
  // Fine-grained PATs for public OpenSource repositories. Stored encrypted in
  // the settings table and injected into the sandbox as GITHUB_TOKEN /
  // GITLAB_TOKEN.
  github_pat?: string;
  gitlab_pat?: string;
  custom_instructions?: string;
  custom_model_id?: string;
  // OpenRouter provider routing. Empty strings clear the corresponding list.
  openrouter_provider_order?: string;
  openrouter_provider_only?: string;
  openrouter_provider_ignore?: string;
  openrouter_allow_fallbacks?: boolean;
  clear_github?: boolean;
  clear_gitlab?: boolean;
  // Email (Zurchin).
  email_api_key?: string;
  email_inbox_id?: string;
  email_reply_mode?: string;
  email_signature?: string;
  clear_email?: boolean;
}

export interface TestResult {
  ok: boolean;
  detail?: string;
  error?: string;
  label?: string;
  model_visible?: boolean;
}

type Category = 'provider' | 'personalisation' | 'stats' | 'integrations' | 'app';

const CATEGORIES: Array<{ id: Category; label: string; icon: React.ElementType }> = [
  { id: 'provider', label: 'Provider', icon: KeyRound },
  { id: 'personalisation', label: 'Personalisation', icon: User },
  { id: 'stats', label: 'Stats', icon: BarChart3 },
  { id: 'integrations', label: 'Integrations', icon: Mail },
];

export default function SettingsDialog({
  open,
  settings,
  searxngOk,
  onClose,
  onSave,
  onTest,
  onTestEmail,
  onRefreshSettings,
  onNotify,
  onSignOut,
}: {
  open: boolean;
  settings: SettingsSnapshot | null;
  searxngOk: boolean | null;
  onClose: () => void;
  onSave: (patch: SettingsPatch) => Promise<void>;
  onTest: (provider: string, accountId?: string) => Promise<TestResult>;
  onTestEmail: () => Promise<TestResult>;
  onRefreshSettings: () => Promise<SettingsSnapshot>;
  onNotify: (message: string) => void;
  onSignOut?: () => void;
}) {
  const [provider, setProvider] = useState<'auto' | 'nim' | 'openrouter'>('auto');
  const [userName, setUserName] = useState('');
  const [temperature, setTemperature] = useState(0.6);
  const [customInstructions, setCustomInstructions] = useState('');
  const [openrouterOrder, setOpenrouterOrder] = useState('');
  const [openrouterOnly, setOpenrouterOnly] = useState('');
  const [openrouterIgnore, setOpenrouterIgnore] = useState('');
  const [openrouterAllowFallbacks, setOpenrouterAllowFallbacks] = useState(true);
  const [openrouterProviders, setOpenrouterProviders] = useState<OpenRouterProvider[]>([]);
  const [loadingOpenRouterProviders, setLoadingOpenRouterProviders] = useState(false);
  const [githubPat, setGithubPat] = useState('');
  const [gitlabPat, setGitlabPat] = useState('');
  const [clearGitHub, setClearGitHub] = useState(false);
  const [clearGitLab, setClearGitLab] = useState(false);
  const [emailKey, setEmailKey] = useState('');
  const [emailInboxId, setEmailInboxId] = useState('');
  const [emailReplyMode, setEmailReplyMode] = useState('approve');
  const [emailSignature, setEmailSignature] = useState('');
  const [clearEmail, setClearEmail] = useState(false);
  const [emailTest, setEmailTest] = useState<TestResult | null>(null);
  const [testingEmail, setTestingEmail] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<TestResult | null>(null);
  // Keep the dialog mounted long enough to play its closing animation instead
  // of unmounting the instant `open` flips to false.
  const [rendered, setRendered] = useState(open);
  const [closing, setClosing] = useState(false);
  // Which category panel is active on desktop (two-column layout).
  const [category, setCategory] = useState<Category>('provider');
  // Which cards are expanded on mobile (accordion behavior - only one open at a time).
  const [openCards, setOpenCards] = useState<Record<Category, boolean>>({
    provider: true,
    personalisation: false,
    stats: false,
    integrations: false,
    app: false,
  });

  // Open a card and close others (accordion behavior).
  const openCard = useCallback((id: Category) => {
    setOpenCards((prev) => {
      const next = { ...prev, [id]: true };
      // Close other cards
      (Object.keys(next) as Category[]).forEach((key) => {
        if (key !== id) next[key] = false;
      });
      return next;
    });
  }, []);
  // Narrow-screen (phone) layout: below ~901px we use a bottom sheet + cards.
  const [narrow, setNarrow] = useState(typeof window !== 'undefined' && window.innerWidth <= 900);
  // One ref per collapsible card so we can measure content height for animation.
  const cardRefs = {
    provider: useRef<HTMLDetailsElement>(null),
    personalisation: useRef<HTMLDetailsElement>(null),
    stats: useRef<HTMLDetailsElement>(null),
    integrations: useRef<HTMLDetailsElement>(null),
    app: useRef<HTMLDetailsElement>(null),
  };

  // Smoothly expand/collapse a card's body by measuring its content height.
  const animateCard = useCallback((id: Category, isOpen: boolean) => {
    const el = cardRefs[id].current;
    if (!el) return;
    const body = el.querySelector('.settings-card-body') as HTMLElement | null;
    if (!body) return;
    if (isOpen) {
      body.style.maxHeight = `${body.scrollHeight}px`;
    } else {
      body.style.maxHeight = '0';
    }
  }, []);

  useEffect(() => {
    const onResize = () => setNarrow(window.innerWidth <= 900);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  // Keep the dialog mounted while it plays its closing animation, then unmount.
  useEffect(() => {
    if (open) {
      setRendered(true);
      setClosing(false);
      return;
    }
    if (!rendered) return;
    setClosing(true);
    const timer = window.setTimeout(() => {
      setRendered(false);
      setClosing(false);
    }, 220); // matches dialogOut duration
    return () => window.clearTimeout(timer);
  }, [open, rendered]);

  const [customModelId, setCustomModelId] = useState('');

  // Model catalog
  const [catalogModels, setCatalogModels] = useState<CatalogModel[]>([]);
  const [catalogSearch, setCatalogSearch] = useState('');
  const [syncing, setSyncing] = useState(false);
  const [addModelProvider, setAddModelProvider] = useState<'nim' | 'openrouter'>('nim');
  const [addModelId, setAddModelId] = useState('');
  const [addModelName, setAddModelName] = useState('');
  const [addingCatalogModel, setAddingCatalogModel] = useState(false);

  // Custom models
  const [customModels, setCustomModels] = useState<CustomModel[]>([]);
  const [newModelName, setNewModelName] = useState('');
  const [newModelId, setNewModelId] = useState('');
  const [addingModel, setAddingModel] = useState(false);

  // Notes
  const [notes, setNotes] = useState<Note[]>([]);
  const [newNoteKey, setNewNoteKey] = useState('');
  const [newNoteValue, setNewNoteValue] = useState('');
  const [addingNote, setAddingNote] = useState(false);

  useEffect(() => {
    if (!open || !settings) return;
    setProvider(settings.provider);
    setUserName(settings.user_name);
    setTemperature(settings.temperature);
    setCustomInstructions(settings.custom_instructions);
    setCustomModelId(settings.custom_model_id);
    setOpenrouterOrder(settings.openrouter_routing.order.join(', '));
    setOpenrouterOnly(settings.openrouter_routing.only.join(', '));
    setOpenrouterIgnore(settings.openrouter_routing.ignore.join(', '));
    setOpenrouterAllowFallbacks(settings.openrouter_routing.allow_fallbacks);
    setOpenrouterProviders([]);
    setGithubPat('');
    setGitlabPat('');
    setClearGitHub(false);
    setClearGitLab(false);
    setEmailKey('');
    setEmailInboxId(settings.email.inbox_id);
    setClearEmail(false);
    setEmailReplyMode(settings.email.reply_mode || 'approve');
    setEmailSignature(settings.email.signature);
    setEmailTest(null);
    setTest(null);
    setCategory('provider');
    setCatalogModels(settings.models);
    void refreshCustomModels();
    void refreshNotes();
    // Animate any initially-open cards so they render at full height.
    Object.entries(openCards).forEach(([id, isOpen]) => {
      if (isOpen) animateCard(id as Category, true);
    });
  }, [open, settings, animateCard]);

  const refreshNotes = async () => {
    try {
      const noteList = await listNotes();
      setNotes(noteList);
    } catch {
      /* ignore */
    }
  };

  const refreshCustomModels = async () => {
    try {
      const models = await listCustomModels();
      setCustomModels(models);
    } catch {
      /* ignore */
    }
  };

  const handleSyncCatalog = async () => {
    setSyncing(true);
    try {
      const result = await syncCatalogModels();
      setCatalogModels(await listCatalogModels());
      const skipped = Object.entries(result.providers ?? {})
        .filter(([, value]) => !value.ok)
        .map(([id]) => (id === 'nim' ? 'NVIDIA NIM' : id === 'openrouter' ? 'OpenRouter' : id));
      const failedAccounts = Object.entries(result.providers ?? {}).flatMap(([, value]) =>
        Object.values(value.accounts ?? {})
          .filter((account) => !account.ok)
          .map((account) => `${account.label}: ${account.error}`)
      );
      if (skipped.length || failedAccounts.length) {
        onNotify(
          `Synced ${result.synced} models${result.removed ? `, removed ${result.removed}` : ''}. ` +
            (skipped.length ? `Skipped ${skipped.join(' and ')}. ` : '') +
            (failedAccounts.length ? `Some keys failed: ${failedAccounts.join('; ')}` : '')
        );
      } else if (result.removed > 0) {
        onNotify(
          `Synced ${result.synced} models from NVIDIA NIM and OpenRouter. Removed ${result.removed} no longer available.`
        );
      } else {
        onNotify(`Synced ${result.synced} models from NVIDIA NIM and OpenRouter.`);
      }
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Catalog sync failed.');
    } finally {
      setSyncing(false);
    }
  };

  const handleToggleCatalog = async (catalog_id: string, enabled: boolean) => {
    setCatalogModels(catalogModels.map((m) => (m.id === catalog_id ? { ...m, enabled } : m)));
    try {
      await toggleCatalogModel(catalog_id, enabled);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not update model.');
    }
  };

  const handleSetDefaultCatalog = async (catalog_id: string) => {
    setCatalogModels(catalogModels.map((m) => ({ ...m, is_default: m.id === catalog_id })));
    try {
      await setCatalogModelDefault(catalog_id);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not set default model.');
    }
  };

  const handleSetCatalogAccount = async (catalog_id: string, account_id: string) => {
    const account = settings?.provider_accounts.find((item) => item.id === account_id);
    setCatalogModels((prev) =>
      prev.map((model) =>
        model.id === catalog_id
          ? { ...model, account_id, account_label: account?.label ?? '' }
          : model
      )
    );
    try {
      await setCatalogModelAccount(catalog_id, account_id);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not bind model to account.');
    }
  };

  const handleAddCatalogModel = async () => {
    const provider = addModelProvider;
    const modelId = addModelId.trim();
    const name = addModelName.trim() || undefined;
    if (!modelId) return;
    setAddingCatalogModel(true);
    try {
      const entry = await addCatalogModel({ provider, model_id: modelId, name });
      setCatalogModels((prev) => [...prev, entry]);
      setAddModelId('');
      setAddModelName('');
      onNotify(`Added ${entry.name} to the catalog.`);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not add model.');
    } finally {
      setAddingCatalogModel(false);
    }
  };

  const loadOpenRouterProviders = async () => {
    setLoadingOpenRouterProviders(true);
    try {
      const result = await listOpenRouterProviders();
      if (!result.ok) {
        onNotify(result.error || 'Could not load OpenRouter providers.');
        return;
      }
      setOpenrouterProviders(result.providers);
      onNotify(`Loaded ${result.providers.length} OpenRouter providers.`);
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not load OpenRouter providers.');
    } finally {
      setLoadingOpenRouterProviders(false);
    }
  };

  const setProviderMode = (slug: string, mode: 'default' | 'allow' | 'block') => {
    const allow = new Set(
      openrouterOnly.split(',').map((item) => item.trim()).filter(Boolean)
    );
    const block = new Set(
      openrouterIgnore.split(',').map((item) => item.trim()).filter(Boolean)
    );
    allow.delete(slug);
    block.delete(slug);
    if (mode === 'allow') allow.add(slug);
    if (mode === 'block') block.add(slug);
    setOpenrouterOnly([...allow].join(', '));
    setOpenrouterIgnore([...block].join(', '));
  };

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!rendered || !settings) return null;

  const sandbox = settings.sandbox;

  const save = async () => {
    setSaving(true);
    try {
      await onSave({
        provider,
        user_name: userName.trim() || settings.user_name,
        temperature,
        github_pat: githubPat.trim() || undefined,
        gitlab_pat: gitlabPat.trim() || undefined,
        custom_instructions: customInstructions.trim() || undefined,
        custom_model_id: customModelId.trim() || undefined,
        openrouter_provider_order: openrouterOrder.trim(),
        openrouter_provider_only: openrouterOnly.trim(),
        openrouter_provider_ignore: openrouterIgnore.trim(),
        openrouter_allow_fallbacks: openrouterAllowFallbacks,
        clear_github: clearGitHub,
        clear_gitlab: clearGitLab,
        email_api_key: emailKey.trim() || undefined,
        email_inbox_id: emailInboxId.trim() || undefined,
        email_reply_mode: emailReplyMode,
        email_signature: emailSignature.trim() || undefined,
        clear_email: clearEmail,
      });
      setGithubPat('');
      setGitlabPat('');
      setClearGitHub(false);
      setClearGitLab(false);
      setEmailKey('');
      setEmailInboxId('');
      setClearEmail(false);
      onClose();
    } finally {
      setSaving(false);
    }
  };

  const runTest = async () => {
    setTesting(true);
    setTest(null);
    try {
      setTest(await onTest(provider));
    } catch (error) {
      setTest({ ok: false, error: String(error) });
    } finally {
      setTesting(false);
    }
  };

  const runTestEmail = async () => {
    setTestingEmail(true);
    setEmailTest(null);
    try {
      setEmailTest(await onTestEmail());
    } catch (error) {
      setEmailTest({ ok: false, error: String(error) });
    } finally {
      setTestingEmail(false);
    }
  };

  const addModel = async () => {
    const name = newModelName.trim();
    const modelId = newModelId.trim();
    if (!name || !modelId) return;
    setAddingModel(true);
    try {
      const result = await addCustomModel(name, modelId);
      if (result) {
        setNewModelName('');
        setNewModelId('');
        setCustomModels((prev) => [...prev, result]);
      }
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not add custom model.');
    } finally {
      setAddingModel(false);
    }
  };

  const removeModel = async (modelId: string) => {
    try {
      await deleteCustomModel(modelId);
      setCustomModels((prev) => prev.filter((m) => m.model_id !== modelId));
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not remove custom model.');
    }
  };

  const addNote = async () => {
    const key = newNoteKey.trim();
    const value = newNoteValue.trim();
    if (!key || !value) return;
    setAddingNote(true);
    try {
      const note = await createNote(key, value);
      setNotes((prev) => [...prev, note]);
      setNewNoteKey('');
      setNewNoteValue('');
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not add note.');
    } finally {
      setAddingNote(false);
    }
  };

  const removeNote = async (key: string) => {
    try {
      await deleteNote(key);
      setNotes((prev) => prev.filter((n) => n.key !== key));
    } catch (error) {
      onNotify(error instanceof Error ? error.message : 'Could not remove note.');
    }
  };

  return (
    <div
      className={`dialog-backdrop${closing ? ' is-closing' : ''}`}
      onClick={onClose}
    >
      <div
        className={`dialog${closing ? ' is-closing' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="dialog-head">
          <div>
            <span className="sheet-kicker">Configuration</span>
            <h2>Settings</h2>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close settings">
            <X size={19} />
          </button>
        </header>

        <div className="dialog-body settings-layout">
          {narrow ? (
            <div className="settings-cards">
              <details
                ref={cardRefs.provider}
                className="settings-card"
                open={openCards.provider}
                onToggle={(event) => {
                  const isOpen = (event.target as HTMLDetailsElement).open;
                  if (isOpen) {
                    openCard('provider');
                  } else {
                    setOpenCards((prev) => ({ ...prev, provider: false }));
                  }
                  animateCard('provider', isOpen);
                }}
              >
                <summary className="settings-card-summary">
                  <KeyRound size={16} />
                  <span>Provider</span>
                </summary>
                <div className="settings-card-body">
                  <ProviderPanel
                    settings={settings}
                    onRefreshSettings={onRefreshSettings}
                    onNotify={onNotify}
                    onTest={onTest}
                    runTest={runTest}
                    testing={testing}
                    test={test}
                    openrouterOrder={openrouterOrder}
                    setOpenrouterOrder={setOpenrouterOrder}
                    openrouterOnly={openrouterOnly}
                    setOpenrouterOnly={setOpenrouterOnly}
                    openrouterIgnore={openrouterIgnore}
                    setOpenrouterIgnore={setOpenrouterIgnore}
                    openrouterAllowFallbacks={openrouterAllowFallbacks}
                    setOpenrouterAllowFallbacks={setOpenrouterAllowFallbacks}
                    openrouterProviders={openrouterProviders}
                    loadingOpenRouterProviders={loadingOpenRouterProviders}
                    loadOpenRouterProviders={loadOpenRouterProviders}
                    setProviderMode={setProviderMode}
                  />
                  <ModelCatalogPanel
                    settings={settings}
                    catalogModels={catalogModels}
                    setCatalogModels={setCatalogModels}
                    catalogSearch={catalogSearch}
                    setCatalogSearch={setCatalogSearch}
                    syncing={syncing}
                    handleSyncCatalog={handleSyncCatalog}
                    handleToggleCatalog={handleToggleCatalog}
                    handleSetDefaultCatalog={handleSetDefaultCatalog}
                    handleSetCatalogAccount={handleSetCatalogAccount}
                    handleAddCatalogModel={handleAddCatalogModel}
                    addModelProvider={addModelProvider}
                    setAddModelProvider={setAddModelProvider}
                    addModelId={addModelId}
                    setAddModelId={setAddModelId}
                    addModelName={addModelName}
                    setAddModelName={setAddModelName}
                    addingCatalogModel={addingCatalogModel}
                  />
                </div>
              </details>

              <details
                ref={cardRefs.personalisation}
                className="settings-card"
                open={openCards.personalisation}
                onToggle={(event) => {
                  const isOpen = (event.target as HTMLDetailsElement).open;
                  if (isOpen) {
                    openCard('personalisation');
                  } else {
                    setOpenCards((prev) => ({ ...prev, personalisation: false }));
                  }
                  animateCard('personalisation', isOpen);
                }}
              >
                <summary className="settings-card-summary">
                  <User size={16} />
                  <span>Personalisation</span>
                </summary>
                <div className="settings-card-body">
                  <PersonalisationPanel
                    settings={settings}
                    userName={userName}
                    setUserName={setUserName}
                    temperature={temperature}
                    setTemperature={setTemperature}
                    customInstructions={customInstructions}
                    setCustomInstructions={setCustomInstructions}
                    notes={notes}
                    newNoteKey={newNoteKey}
                    setNewNoteKey={setNewNoteKey}
                    newNoteValue={newNoteValue}
                    setNewNoteValue={setNewNoteValue}
                    addingNote={addingNote}
                    addNote={addNote}
                    removeNote={removeNote}
                  />
                </div>
              </details>

              <details
                ref={cardRefs.stats}
                className="settings-card"
                open={openCards.stats}
                onToggle={(event) => {
                  const isOpen = (event.target as HTMLDetailsElement).open;
                  if (isOpen) {
                    openCard('stats');
                  } else {
                    setOpenCards((prev) => ({ ...prev, stats: false }));
                  }
                  animateCard('stats', isOpen);
                }}
              >
                <summary className="settings-card-summary">
                  <BarChart3 size={16} />
                  <span>Stats</span>
                </summary>
                <div className="settings-card-body">
                  <StatsPanel settings={settings} sandbox={sandbox} searxngOk={searxngOk} />
                </div>
              </details>

              {/* Integrations card (email + GitHub/GitLab) — parity with desktop. */}
              <details
                ref={cardRefs.integrations}
                className="settings-card"
                open={openCards.integrations}
                onToggle={(event) => {
                  const isOpen = (event.target as HTMLDetailsElement).open;
                  if (isOpen) {
                    openCard('integrations');
                  } else {
                    setOpenCards((prev) => ({ ...prev, integrations: false }));
                  }
                  animateCard('integrations', isOpen);
                }}
              >
                <summary className="settings-card-summary">
                  <Mail size={16} />
                  <span>Integrations</span>
                </summary>
                <div className="settings-card-body">
                  <IntegrationsPanel
                    settings={settings}
                    emailKey={emailKey}
                    setEmailKey={setEmailKey}
                    emailInboxId={emailInboxId}
                    setEmailInboxId={setEmailInboxId}
                    emailReplyMode={emailReplyMode}
                    setEmailReplyMode={setEmailReplyMode}
                    emailSignature={emailSignature}
                    setEmailSignature={setEmailSignature}
                    clearEmail={clearEmail}
                    setClearEmail={setClearEmail}
                    runTestEmail={runTestEmail}
                    testingEmail={testingEmail}
                    emailTest={emailTest}
                    githubPat={githubPat}
                    setGithubPat={setGithubPat}
                    gitlabPat={gitlabPat}
                    setGitlabPat={setGitlabPat}
                    clearGitHub={clearGitHub}
                    setClearGitHub={setClearGitHub}
                    clearGitLab={clearGitLab}
                    setClearGitLab={setClearGitLab}
                  />
                </div>
              </details>

              {/* Mobile-only: App Settings card with Change Server / sign out. */}
              <details
                ref={cardRefs.app}
                className="settings-card"
                open={openCards.app}
                onToggle={(event) => {
                  const isOpen = (event.target as HTMLDetailsElement).open;
                  if (isOpen) {
                    openCard('app');
                  } else {
                    setOpenCards((prev) => ({ ...prev, app: false }));
                  }
                  animateCard('app', isOpen);
                }}
              >
                <summary className="settings-card-summary">
                  <Code size={16} />
                  <span>App Settings</span>
                </summary>
                <div className="settings-card-body">
                  {onSignOut && (
                    <div className="settings-section">
                      <div className="section-title">
                        <ExternalLink size={16} />
                        <h3>Server</h3>
                      </div>
                      <button
                        type="button"
                        className="btn-ghost"
                        onClick={() => {
                          onClose();
                          onSignOut();
                        }}
                      >
                        Change server
                      </button>
                    </div>
                  )}
                </div>
              </details>
            </div>
          ) : (
            <>
              {/* Desktop/tablet: keep the existing two-column sidebar layout. */}
              <nav className="settings-sidebar">
                {CATEGORIES.filter((cat) => cat.id !== 'app').map((cat) => {
                  const active = category === cat.id;
                  const CatIcon = cat.icon;
                  return (
                    <button
                      key={cat.id}
                      type="button"
                      className={`settings-cat ${active ? 'is-active' : ''}`}
                      onClick={() => setCategory(cat.id)}
                    >
                      <CatIcon size={15} />
                      <span>{cat.label}</span>
                      {active && <ChevronRight size={12} />}
                    </button>
                  );
                })}
              </nav>

              <main className="settings-content">
                {category === 'provider' && (
                  <div className="segmented-panel">
                    <>
                      <ProviderPanel
                      settings={settings}
                      onRefreshSettings={onRefreshSettings}
                      onNotify={onNotify}
                      onTest={onTest}
                      runTest={runTest}
                      testing={testing}
                      test={test}
                      openrouterOrder={openrouterOrder}
                      setOpenrouterOrder={setOpenrouterOrder}
                      openrouterOnly={openrouterOnly}
                      setOpenrouterOnly={setOpenrouterOnly}
                      openrouterIgnore={openrouterIgnore}
                      setOpenrouterIgnore={setOpenrouterIgnore}
                      openrouterAllowFallbacks={openrouterAllowFallbacks}
                      setOpenrouterAllowFallbacks={setOpenrouterAllowFallbacks}
                      openrouterProviders={openrouterProviders}
                      loadingOpenRouterProviders={loadingOpenRouterProviders}
                      loadOpenRouterProviders={loadOpenRouterProviders}
                      setProviderMode={setProviderMode}
                    />
                    <ModelCatalogPanel
                      settings={settings}
                      catalogModels={catalogModels}
                      setCatalogModels={setCatalogModels}
                      catalogSearch={catalogSearch}
                      setCatalogSearch={setCatalogSearch}
                      syncing={syncing}
                      handleSyncCatalog={handleSyncCatalog}
                      handleToggleCatalog={handleToggleCatalog}
                      handleSetDefaultCatalog={handleSetDefaultCatalog}
                      handleSetCatalogAccount={handleSetCatalogAccount}
                      handleAddCatalogModel={handleAddCatalogModel}
                      addModelProvider={addModelProvider}
                      setAddModelProvider={setAddModelProvider}
                      addModelId={addModelId}
                      setAddModelId={setAddModelId}
                      addModelName={addModelName}
                      setAddModelName={setAddModelName}
                      addingCatalogModel={addingCatalogModel}
                    />
                  </>
                  </div>
                )}
                {category === 'personalisation' && (
                  <div className="segmented-panel">
                    <PersonalisationPanel
                    settings={settings}
                    userName={userName}
                    setUserName={setUserName}
                    temperature={temperature}
                    setTemperature={setTemperature}
                    customInstructions={customInstructions}
                    setCustomInstructions={setCustomInstructions}
                    notes={notes}
                    newNoteKey={newNoteKey}
                    setNewNoteKey={setNewNoteKey}
                    newNoteValue={newNoteValue}
                    setNewNoteValue={setNewNoteValue}
                    addingNote={addingNote}
                    addNote={addNote}
                    removeNote={removeNote}
                  />
                  </div>
                )}
                {category === 'stats' && (
                  <div className="segmented-panel">
                    <StatsPanel settings={settings} sandbox={sandbox} searxngOk={searxngOk} />
                  </div>
                )}
                {category === 'integrations' && (
                  <div className="segmented-panel">
                    <IntegrationsPanel
                    settings={settings}
                    emailKey={emailKey}
                    setEmailKey={setEmailKey}
                    emailInboxId={emailInboxId}
                    setEmailInboxId={setEmailInboxId}
                    emailReplyMode={emailReplyMode}
                    setEmailReplyMode={setEmailReplyMode}
                    emailSignature={emailSignature}
                    setEmailSignature={setEmailSignature}
                    clearEmail={clearEmail}
                    setClearEmail={setClearEmail}
                    runTestEmail={runTestEmail}
                    testingEmail={testingEmail}
                    emailTest={emailTest}
                    githubPat={githubPat}
                    setGithubPat={setGithubPat}
                    gitlabPat={gitlabPat}
                    setGitlabPat={setGitlabPat}
                    clearGitHub={clearGitHub}
                    setClearGitHub={setClearGitHub}
                    clearGitLab={clearGitLab}
                    setClearGitLab={setClearGitLab}
                  />
                  </div>
                )}
              </main>
            </>
          )}
        </div>

        <footer className="dialog-foot">
          <div className="dialog-actions">
            <button type="button" className="btn-primary" onClick={save} disabled={saving}>
              {saving ? <Loader2 size={16} className="spin" /> : <Check size={16} />}
              Save changes
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}

function IntegrationsPanel({
  settings,
  emailKey,
  setEmailKey,
  emailInboxId,
  setEmailInboxId,
  emailReplyMode,
  setEmailReplyMode,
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
  emailInboxId: string;
  setEmailInboxId: (value: string) => void;
  emailReplyMode: string;
  setEmailReplyMode: (value: string) => void;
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
        Nexus can read mail from its inbox and reply to existing threads. It cannot start a new
        thread or write to an arbitrary address. Replies wait for your approval in Zurchin before
        anything is sent. Credentials are stored encrypted in the database.
      </p>
      <label className="field">
        <span className="field-label">
          Zurchin API key
          {configured && !clearEmail && <em>{keyHint}</em>}
        </span>
        <input
          type="password"
          value={emailKey}
          onChange={(event) => {
            setEmailKey(event.target.value);
            if (event.target.value) setClearEmail(false);
          }}
          placeholder={configured ? 'Paste a new key to replace' : 'pgn_…'}
          autoComplete="off"
          spellCheck={false}
        />
        <span className="field-foot">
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
        <span className="field-label">Inbox ID</span>
        <input
          type="text"
          value={emailInboxId}
          onChange={(event) => setEmailInboxId(event.target.value)}
          placeholder="5a1b2c3d-…"
          autoComplete="off"
          spellCheck={false}
        />
        <span className="field-foot">
          Find the inbox ID on your Zurchin inboxes page (or after Test connection).
        </span>
      </label>
      <label className="field">
        <span className="field-label">Default reply mode</span>
        <select value={emailReplyMode} onChange={(event) => setEmailReplyMode(event.target.value)}>
          <option value="approve">Approve — drafts wait for your approval in Zurchin</option>
          <option value="send">Send — reply directly (needs a send-level key)</option>
        </select>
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
          disabled={testingEmail || !emailKey || !emailInboxId}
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
            Configured inbox: <b>{address}</b> ({settings.email.reply_mode} mode)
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

function ProviderPanel({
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

function ModelCatalogPanel({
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

function PersonalisationPanel({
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
    </>
  );
}

function StatsPanel({
  settings,
  sandbox,
  searxngOk,
}: {
  settings: SettingsSnapshot;
  sandbox: SettingsSnapshot['sandbox'];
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
          LAN/host egress blocked by nftables (when dedicated user is set up).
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
