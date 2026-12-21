import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertCircle, Cpu, Lock, ShieldCheck, ArrowRight, Eye, EyeOff } from 'lucide-react';
import { useAuth } from '../lib/auth';

const DEMO_ACCOUNTS = [
  {
    label: 'Espace Entreprise',
    email: 'operateur@alpha-elec.local',
    pass: 'AlphaDemo2026!',
    note: 'Opérateur Nexus',
  },
  {
    label: 'Administrateur',
    email: 'admin@tekhnica.local',
    pass: 'AdminTekhnica2026!',
    note: 'Administration locale Nexus',
  },
];

export const LoginPage: React.FC = () => {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPass, setShowPass] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await login(email, password);
      navigate('/');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Échec de la connexion.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-6 py-12 dark:bg-slate-950">
      {/* Formulaire de connexion centré avec logo + titre Nexus uniquement */}
      <div className="w-full max-w-md space-y-6">
        <div className="flex items-center justify-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-primary text-on-primary shadow-md">
            <Cpu className="h-5 w-5" />
          </div>
          <span className="font-headline text-2xl font-bold tracking-tight text-navy dark:text-white">
            Nexus
          </span>
        </div>

        <form
          onSubmit={handleSubmit}
          className="space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-card dark:border-slate-800 dark:bg-slate-900"
        >
            {error && (
              <div className="flex items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2.5 text-xs font-medium text-rose-700 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-300">
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                Email / Identifiant professionnel
              </label>
              <input
                type="email"
                required
                autoFocus
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="operateur@alpha-elec.local"
                className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-sm outline-none transition focus:border-navy focus:bg-white dark:border-slate-700 dark:bg-slate-950 dark:focus:border-sky-400"
              />
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700 dark:text-slate-300">
                Mot de passe
              </label>
              <div className="relative">
                <input
                  type={showPass ? 'text' : 'password'}
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••••••"
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 pr-10 text-sm outline-none transition focus:border-navy focus:bg-white dark:border-slate-700 dark:bg-slate-950 dark:focus:border-sky-400"
                />
                <button
                  type="button"
                  onClick={() => setShowPass((v) => !v)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
                  aria-label="Afficher le mot de passe"
                >
                  {showPass ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </div>

            <button
              type="submit"
              disabled={loading}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-navy px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-navy-600 disabled:opacity-60 dark:bg-sky-600 dark:hover:bg-sky-500"
            >
              {loading ? 'Connexion…' : 'Se connecter à mon espace'}
              <ArrowRight className="h-4 w-4" />
            </button>
          </form>

          {/* Comptes de démonstration MVP */}
          <div className="rounded-2xl border border-dashed border-slate-300 bg-white/70 p-4 dark:border-slate-700 dark:bg-slate-900/60">
            <div className="mb-2.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              Comptes de démonstration (cliquez pour préremplir)
            </div>
            <div className="space-y-2">
              {DEMO_ACCOUNTS.map((acc) => (
                <button
                  key={acc.email}
                  type="button"
                  onClick={() => {
                    setEmail(acc.email);
                    setPassword(acc.pass);
                    setError(null);
                  }}
                  className="flex w-full items-center justify-between rounded-xl border border-slate-200 bg-white px-3 py-2 text-left transition hover:border-navy hover:bg-navy-50/40 dark:border-slate-800 dark:bg-slate-950 dark:hover:border-sky-500"
                >
                  <div>
                    <div className="text-xs font-semibold text-navy dark:text-slate-100">{acc.label}</div>
                    <div className="text-[11px] text-slate-500">{acc.note}</div>
                  </div>
                  <span className="font-mono text-[10px] text-slate-400">Remplir</span>
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>
  );
};
