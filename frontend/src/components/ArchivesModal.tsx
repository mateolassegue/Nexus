import React, { useEffect, useState } from 'react';
import {
  BookOpen,
  FileText,
  FolderOpen,
  Plus,
  Save,
  Search,
  Trash2,
  Users,
  X,
} from 'lucide-react';
import { apiFetch, withTenantParam } from '../lib/api';
import { useAuth } from '../lib/auth';

type ArchivesTab = 'memory' | 'clients';

interface VaultNoteSummary {
  path: string;
  folder: string;
  title: string;
  size_bytes: number;
  updated_at: string;
  preview: string;
}

interface VaultListResponse {
  vault_path: string;
  folders: string[];
  notes: VaultNoteSummary[];
}

interface ClientItem {
  id: string;
  tenant_id: string;
  name: string;
  company: string;
  email: string;
  phone: string;
  status: string;
  tags: string[];
  notes: string;
  created_at: string;
  updated_at: string;
}

interface ArchivesModalProps {
  open: boolean;
  onClose: () => void;
}

export const ArchivesModal: React.FC<ArchivesModalProps> = ({ open, onClose }) => {
  const { user, activeTenantId } = useAuth();
  const isAdmin = user?.role === 'admin_plateforme';
  const tenantParam = isAdmin ? activeTenantId : null;

  const [tab, setTab] = useState<ArchivesTab>('memory');

  // --- Mémoire Obsidian ---
  const [vaultPath, setVaultPath] = useState('');
  const [folders, setFolders] = useState<string[]>([]);
  const [notes, setNotes] = useState<VaultNoteSummary[]>([]);
  const [selectedFolder, setSelectedFolder] = useState<string>('');
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [noteTitle, setNoteTitle] = useState('');
  const [noteFolder, setNoteFolder] = useState('02-Connaissances');
  const [noteContent, setNoteContent] = useState('');
  const [savingNote, setSavingNote] = useState(false);

  // --- Base Clients ---
  const [clients, setClients] = useState<ClientItem[]>([]);
  const [clientSearch, setClientSearch] = useState('');
  const [cName, setCName] = useState('');
  const [cCompany, setCCompany] = useState('');
  const [cEmail, setCEmail] = useState('');
  const [cPhone, setCPhone] = useState('');
  const [cStatus, setCStatus] = useState('actif');
  const [cNotes, setCNotes] = useState('');
  const [savingClient, setSavingClient] = useState(false);

  const loadNotes = async () => {
    try {
      const url = withTenantParam(
        `/api/memory/notes${selectedFolder ? `?folder=${encodeURIComponent(selectedFolder)}` : ''}`,
        tenantParam,
      );
      const data = await apiFetch<VaultListResponse>(url);
      setVaultPath(data.vault_path);
      setFolders(data.folders);
      setNotes(data.notes);
    } catch {
      // ignore
    }
  };

  const loadClients = async () => {
    try {
      const url = withTenantParam(
        `/api/clients${clientSearch.trim() ? `?q=${encodeURIComponent(clientSearch.trim())}` : ''}`,
        tenantParam,
      );
      const data = await apiFetch<ClientItem[]>(url);
      setClients(data);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    if (!open) return;
    loadNotes();
    loadClients();
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, activeTenantId, selectedFolder]);

  useEffect(() => {
    if (!open) return;
    const t = setTimeout(loadClients, 200);
    return () => clearTimeout(t);
  }, [clientSearch]);

  if (!open) return null;

  const openNote = async (path: string) => {
    try {
      const data = await apiFetch<{ path: string; title: string; content: string }>(
        withTenantParam(`/api/memory/note?path=${encodeURIComponent(path)}`, tenantParam),
      );
      setSelectedPath(data.path);
      setNoteTitle(data.title);
      setNoteContent(data.content);
    } catch {
      // ignore
    }
  };

  const startNewNote = () => {
    setSelectedPath(null);
    setNoteTitle('');
    setNoteFolder(selectedFolder || '02-Connaissances');
    setNoteContent('# Nouvelle note\n\n');
  };

  const handleSaveNote = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!noteTitle.trim() || savingNote) return;
    setSavingNote(true);
    try {
      const saved = await apiFetch<{ path: string; title: string; content: string }>(
        withTenantParam('/api/memory/notes', tenantParam),
        {
          method: 'POST',
          body: JSON.stringify({
            title: noteTitle.trim(),
            content: noteContent,
            folder: noteFolder,
            path: selectedPath,
          }),
        },
      );
      setSelectedPath(saved.path);
      await loadNotes();
    } catch {
      // ignore
    } finally {
      setSavingNote(false);
    }
  };

  const handleDeleteNote = async (path: string) => {
    try {
      await apiFetch(
        withTenantParam(`/api/memory/note?path=${encodeURIComponent(path)}`, tenantParam),
        { method: 'DELETE' },
      );
      if (selectedPath === path) {
        setSelectedPath(null);
        setNoteTitle('');
        setNoteContent('');
      }
      await loadNotes();
    } catch {
      // ignore
    }
  };

  const handleCreateClient = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cName.trim() || savingClient) return;
    setSavingClient(true);
    try {
      await apiFetch<ClientItem>(withTenantParam('/api/clients', tenantParam), {
        method: 'POST',
        body: JSON.stringify({
          name: cName.trim(),
          company: cCompany.trim(),
          email: cEmail.trim(),
          phone: cPhone.trim(),
          status: cStatus,
          notes: cNotes.trim(),
        }),
      });
      setCName('');
      setCCompany('');
      setCEmail('');
      setCPhone('');
      setCNotes('');
      await Promise.all([loadClients(), loadNotes()]);
    } catch {
      // ignore
    } finally {
      setSavingClient(false);
    }
  };

  const handleDeleteClient = async (id: string) => {
    try {
      await apiFetch(`/api/clients/${id}`, { method: 'DELETE' });
      await Promise.all([loadClients(), loadNotes()]);
    } catch {
      // ignore
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      onClick={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex h-[80vh] max-h-[700px] w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-outline-variant bg-surface-container-lowest text-on-surface shadow-2xl"
      >
        {/* En-tête */}
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-outline-variant bg-surface-container-low/60 px-5 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-amber-400/30 bg-amber-500/10 text-amber-300">
              <BookOpen className="h-4 w-4" />
            </div>
            <h2 className="font-headline text-sm font-bold tracking-tight">Salle d&apos;archives</h2>
            <div className="ml-2 flex items-center gap-1 rounded-lg border border-outline-variant bg-surface-container-lowest p-0.5">
              <button
                type="button"
                onClick={() => setTab('memory')}
                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                  tab === 'memory'
                    ? 'bg-primary/15 text-primary'
                    : 'text-on-surface-variant hover:text-on-surface'
                }`}
              >
                <FileText className="h-3.5 w-3.5" />
                Mémoire Obsidian ({notes.length})
              </button>
              <button
                type="button"
                onClick={() => setTab('clients')}
                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                  tab === 'clients'
                    ? 'bg-primary/15 text-primary'
                    : 'text-on-surface-variant hover:text-on-surface'
                }`}
              >
                <Users className="h-3.5 w-3.5" />
                Base Clients ({clients.length})
              </button>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Fermer"
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-on-surface-variant hover:bg-surface-container hover:text-on-surface"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* ONGLET 1 : MÉMOIRE OBSIDIAN (.md) */}
        {tab === 'memory' && (
          <div className="flex min-h-0 flex-1">
            {/* Liste des dossiers & notes */}
            <div className="flex w-72 shrink-0 flex-col border-r border-outline-variant bg-surface-container-low/30">
              <div className="space-y-2 border-b border-outline-variant/60 p-3">
                <div className="flex items-center justify-between gap-2">
                  <select
                    value={selectedFolder}
                    onChange={(e) => setSelectedFolder(e.target.value)}
                    className="flex-1 rounded-md border border-outline-variant bg-surface-container-lowest px-2 py-1 text-[11px] text-on-surface outline-none focus:border-primary"
                  >
                    <option value="">Tous les dossiers</option>
                    {folders.map((f) => (
                      <option key={f} value={f}>
                        {f}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={startNewNote}
                    title="Nouvelle note Markdown"
                    className="inline-flex h-7 items-center gap-1 rounded-md bg-primary px-2 text-[11px] font-semibold text-on-primary hover:opacity-90"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Note
                  </button>
                </div>
                {vaultPath && (
                  <div
                    className="flex items-center gap-1.5 truncate font-mono text-[10px] text-on-surface-variant"
                    title={`Coffre Obsidian : ${vaultPath}`}
                  >
                    <FolderOpen className="h-3 w-3 shrink-0 text-amber-300" />
                    <span className="truncate">{vaultPath}</span>
                  </div>
                )}
              </div>

              <div className="flex-1 overflow-y-auto divide-y divide-outline-variant/35">
                {notes.map((n) => (
                  <div
                    key={n.path}
                    onClick={() => openNote(n.path)}
                    className={`group flex cursor-pointer items-center justify-between gap-2 px-3 py-2 text-left transition ${
                      selectedPath === n.path
                        ? 'bg-primary/15 text-primary'
                        : 'hover:bg-surface-container-low'
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="truncate text-xs font-medium">{n.title}</div>
                      <div className="truncate font-mono text-[10px] text-on-surface-variant">
                        {n.folder || 'Racine'} · {(n.size_bytes / 1024).toFixed(1)} Ko
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleDeleteNote(n.path);
                      }}
                      title="Supprimer cette note"
                      className="rounded p-1 text-on-surface-variant opacity-0 transition hover:bg-error/15 hover:text-error group-hover:opacity-100"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            </div>

            {/* Éditeur Markdown */}
            <form onSubmit={handleSaveNote} className="flex flex-1 flex-col p-4 gap-3">
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={noteTitle}
                  onChange={(e) => setNoteTitle(e.target.value)}
                  placeholder="Titre de la note (ex. Procédure déploiement client)..."
                  className="flex-1 rounded-md border border-outline-variant bg-surface-container-low px-3 py-1.5 text-xs font-semibold text-on-surface outline-none focus:border-primary"
                />
                {!selectedPath && (
                  <select
                    value={noteFolder}
                    onChange={(e) => setNoteFolder(e.target.value)}
                    className="rounded-md border border-outline-variant bg-surface-container-low px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
                  >
                    {(folders.length ? folders : ['01-Procedures', '02-Connaissances', '03-Decisions-IA']).map(
                      (f) => (
                        <option key={f} value={f}>
                          {f}
                        </option>
                      ),
                    )}
                  </select>
                )}
                <button
                  type="submit"
                  disabled={!noteTitle.trim() || savingNote}
                  className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
                >
                  <Save className="h-3.5 w-3.5" />
                  {savingNote ? 'Enregistrement...' : 'Enregistrer .md'}
                </button>
              </div>
              <textarea
                value={noteContent}
                onChange={(e) => setNoteContent(e.target.value)}
                placeholder="Contenu Markdown compatible Obsidian (# Titre, [[liens]], listes...)"
                className="flex-1 resize-none rounded-lg border border-outline-variant bg-surface-container-low p-3 font-mono text-xs text-on-surface outline-none focus:border-primary"
              />
            </form>
          </div>
        )}

        {/* ONGLET 2 : BASE CLIENTS (SQLITE + MIROIR OBSIDIAN) */}
        {tab === 'clients' && (
          <div className="flex min-h-0 flex-1 flex-col gap-3 p-4 overflow-hidden">
            {/* Formulaire ajout rapide */}
            <form
              onSubmit={handleCreateClient}
              className="grid shrink-0 grid-cols-1 gap-2 rounded-lg border border-outline-variant bg-surface-container-low p-3 sm:grid-cols-6"
            >
              <input
                type="text"
                value={cName}
                onChange={(e) => setCName(e.target.value)}
                placeholder="Nom du client *"
                required
                className="rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
              />
              <input
                type="text"
                value={cCompany}
                onChange={(e) => setCCompany(e.target.value)}
                placeholder="Société"
                className="rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
              />
              <input
                type="email"
                value={cEmail}
                onChange={(e) => setCEmail(e.target.value)}
                placeholder="Email"
                className="rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
              />
              <input
                type="text"
                value={cPhone}
                onChange={(e) => setCPhone(e.target.value)}
                placeholder="Téléphone"
                className="rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
              />
              <select
                value={cStatus}
                onChange={(e) => setCStatus(e.target.value)}
                className="rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
              >
                <option value="actif">Actif</option>
                <option value="prospect">Prospect</option>
                <option value="inactif">Inactif</option>
              </select>
              <button
                type="submit"
                disabled={!cName.trim() || savingClient}
                className="inline-flex items-center justify-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary transition hover:opacity-90 disabled:opacity-40"
              >
                <Plus className="h-3.5 w-3.5" />
                Ajouter
              </button>
              <input
                type="text"
                value={cNotes}
                onChange={(e) => setCNotes(e.target.value)}
                placeholder="Notes métier (synchronisées automatiquement dans 04-Clients/ du coffre Obsidian)..."
                className="sm:col-span-6 rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs text-on-surface outline-none focus:border-primary"
              />
            </form>

            {/* Recherche */}
            <div className="relative shrink-0">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-on-surface-variant" />
              <input
                type="text"
                value={clientSearch}
                onChange={(e) => setClientSearch(e.target.value)}
                placeholder="Rechercher un client par nom, société, email ou notes..."
                className="w-full rounded-md border border-outline-variant bg-surface-container-low py-1.5 pl-8 pr-3 text-xs text-on-surface outline-none focus:border-primary"
              />
            </div>

            {/* Table clients */}
            <div className="flex-1 overflow-y-auto rounded-lg border border-outline-variant divide-y divide-outline-variant/40">
              {clients.length === 0 ? (
                <div className="py-10 text-center text-xs text-on-surface-variant">
                  Aucun client enregistré. Ajoutez une fiche ci-dessus — elle sera automatiquement synchronisée dans le coffre Obsidian.
                </div>
              ) : (
                clients.map((c) => (
                  <div
                    key={c.id}
                    className="grid grid-cols-[1.2fr_1fr_1.2fr_80px_36px] items-center gap-3 px-3.5 py-2 text-xs hover:bg-surface-container-low/70"
                  >
                    <div className="min-w-0">
                      <div className="truncate font-semibold">{c.name}</div>
                      {c.notes && (
                        <div className="truncate text-[10px] text-on-surface-variant" title={c.notes}>
                          {c.notes}
                        </div>
                      )}
                    </div>
                    <span className="truncate text-on-surface-variant">{c.company || '—'}</span>
                    <span className="truncate font-mono text-[11px] text-on-surface-variant">
                      {[c.email, c.phone].filter(Boolean).join(' · ') || '—'}
                    </span>
                    <span>
                      <span
                        className={`inline-flex rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                          c.status === 'actif'
                            ? 'border-success/30 bg-success/10 text-success'
                            : c.status === 'prospect'
                              ? 'border-primary/30 bg-primary/10 text-primary'
                              : 'border-outline-variant bg-surface-container text-on-surface-variant'
                        }`}
                      >
                        {c.status}
                      </span>
                    </span>
                    <button
                      type="button"
                      onClick={() => handleDeleteClient(c.id)}
                      title="Supprimer ce client"
                      className="rounded p-1 text-on-surface-variant hover:bg-error/15 hover:text-error"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
