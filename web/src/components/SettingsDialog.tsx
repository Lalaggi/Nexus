import { useCallback, useEffect, useRef, useState } from 'react';
import {
  BarChart3,
  Check,
  ChevronRight,
  Code,
  ExternalLink,
  KeyRound,
  Loader2,
  Mail,
  User,
  X,
} from 'lucide-react';
import type {
  CatalogModel,
  CustomModel,
  OpenRouterProvider,
  SettingsSnapshot,
} from '../types';
import {
  addCatalogModel,
  addCustomModel,
  createNote,
  deleteCustomModel,
  deleteNote,
  listCatalogModels,
  listCustomModels,
  listNotes,
  listOpenRouterProviders,
  setCatalogModelAccount,
  setCatalogModelDefault,
  syncCatalogModels,
  toggleCatalogModel,
  type Note,
} from '../api';
import { IntegrationsPanel } from './IntegrationsPanel';
import { ModelCatalogPanel, ProviderPanel } from './ProviderPanel';
import { PersonalisationPanel } from './PersonalisationPanel';
import { StatsPanel } from './StatsPanel';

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
  // Email (OpenEmail).
  email_api_key?: string;
  email_mailbox_id?: string;
  email_signature?: string;
  clear_email?: boolean;
}

export interface TestResult {
  ok: boolean;
  detail?: string;
  error?: string;
  label?: string;
  model_visible?: boolean;
  mailbox_id?: string;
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
  onTestEmail: (apiKey?: string, mailboxId?: string) => Promise<TestResult>;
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
  const [emailMailboxId, setEmailMailboxId] = useState('');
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
    setEmailMailboxId(settings.email.mailbox_id || '');
    setClearEmail(false);
    setEmailSignature(settings.email.signature || '');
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
  const browser = settings.browser;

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
        email_mailbox_id: emailMailboxId.trim() || undefined,
        email_signature: emailSignature.trim() || undefined,
        clear_email: clearEmail,
      });
      setGithubPat('');
      setGitlabPat('');
      setClearGitHub(false);
      setClearGitLab(false);
      setEmailKey('');
      setEmailMailboxId('');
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
      const result = await onTestEmail(
        emailKey.trim() || undefined,
        emailMailboxId.trim() || undefined,
      );
      setEmailTest(result);
      if (result.ok && result.mailbox_id) setEmailMailboxId(result.mailbox_id);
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
                  <StatsPanel settings={settings} sandbox={sandbox} browser={browser} searxngOk={searxngOk} />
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
                    emailMailboxId={emailMailboxId}
                    setEmailMailboxId={setEmailMailboxId}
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
                    <StatsPanel settings={settings} sandbox={sandbox} browser={browser} searxngOk={searxngOk} />
                  </div>
                )}
                {category === 'integrations' && (
                  <div className="segmented-panel">
                    <IntegrationsPanel
                    settings={settings}
                    emailKey={emailKey}
                    setEmailKey={setEmailKey}
                    emailMailboxId={emailMailboxId}
                    setEmailMailboxId={setEmailMailboxId}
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
