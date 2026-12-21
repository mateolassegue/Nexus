import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { apiFetch } from './api';
import { Tenant, User } from '../types';

interface AuthContextValue {
  user: User | null;
  loading: boolean;
  activeTenantId: string | null;
  setActiveTenantId: (id: string | null) => void;
  availableTenants: Tenant[];
  refreshTenants: () => Promise<void>;
  login: (email: string, password: string) => Promise<User>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [activeTenantId, setActiveTenantIdState] = useState<string | null>(() =>
    localStorage.getItem('tekhnica_active_tenant'),
  );
  const [availableTenants, setAvailableTenants] = useState<Tenant[]>([]);

  const setActiveTenantId = useCallback((id: string | null) => {
    setActiveTenantIdState(id);
    if (id) {
      localStorage.setItem('tekhnica_active_tenant', id);
    } else {
      localStorage.removeItem('tekhnica_active_tenant');
    }
  }, []);

  const refreshTenants = useCallback(async () => {
    try {
      const list = await apiFetch<Tenant[]>('/api/tenants');
      setAvailableTenants(list);
    } catch {
      setAvailableTenants([]);
    }
  }, []);

  const refreshUser = useCallback(async () => {
    try {
      const me = await apiFetch<User>('/api/auth/me');
      setUser(me);
      if (me.role === 'entreprise_user') {
        setActiveTenantId(me.tenant_id);
        setAvailableTenants([]);
      } else {
        await refreshTenants();
      }
    } catch {
      setUser(null);
      setAvailableTenants([]);
    } finally {
      setLoading(false);
    }
  }, [refreshTenants, setActiveTenantId]);

  useEffect(() => {
    refreshUser();
  }, [refreshUser]);

  const login = async (email: string, password: string) => {
    const me = await apiFetch<User>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    });
    setUser(me);
    if (me.role === 'entreprise_user') {
      setActiveTenantId(me.tenant_id);
      setAvailableTenants([]);
    } else {
      setActiveTenantId(null);
      await refreshTenants();
    }
    return me;
  };

  const logout = async () => {
    try {
      await apiFetch('/api/auth/logout', { method: 'POST' });
    } catch {
      // ignore
    }
    setUser(null);
    setAvailableTenants([]);
    setActiveTenantId(null);
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        activeTenantId,
        setActiveTenantId,
        availableTenants,
        refreshTenants,
        login,
        logout,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth doit être utilisé dans AuthProvider');
  return ctx;
};
