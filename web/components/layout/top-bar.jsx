'use client';

import { useTheme } from 'next-themes';
import { useEffect, useState } from 'react';
import * as Tooltip from '@radix-ui/react-tooltip';
import { BarChart3, CalendarDays, Fingerprint, GitBranch, History, LayoutDashboard, Library, MessageCircle, Moon, Network, Settings, Sun, Workflow } from 'lucide-react';

export const views = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'chat', label: 'Chat', icon: MessageCircle },
  { id: 'documents', label: 'Documents', icon: Library },
  { id: 'entities', label: 'Entities', icon: Fingerprint },
  { id: 'graph', label: 'Knowledge graph', icon: Network },
  { id: 'timeline', label: 'Timeline', icon: CalendarDays },
  { id: 'evaluation', label: 'Evaluation', icon: BarChart3 },
  { id: 'history', label: 'History', icon: History },
  { id: 'how-it-works', label: 'How it works', icon: Workflow },
  { id: 'settings', label: 'Settings', icon: Settings },
];

function Tip({ label, children }) {
  return <Tooltip.Root><Tooltip.Trigger asChild>{children}</Tooltip.Trigger><Tooltip.Portal><Tooltip.Content className="tooltip" sideOffset={6}>{label}<Tooltip.Arrow className="tooltip-arrow" /></Tooltip.Content></Tooltip.Portal></Tooltip.Root>;
}

export default function TopBar({ view, navigate, connection, health }) {
  const { resolvedTheme, setTheme } = useTheme();
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  const connectionLabel = connection === 'online' ? `Backend connected${health?.status ? `: ${health.status}` : ''}` : connection === 'loading' ? 'Connecting to backend' : connection === 'degraded' ? 'Backend degraded' : 'Backend unavailable';
  return <header className="atlas-topbar"><div className="atlas-nav-wrap"><Tip label="Signal home"><button className="atlas-brand" onClick={() => navigate('overview')} aria-label="Signal home"><GitBranch size={19} /><strong>signal<span>.</span></strong></button></Tip><nav className="atlas-nav" aria-label="Main navigation">{views.filter(({ id }) => id !== 'settings').map(({ id, label, icon: Icon }) => <Tip key={id} label={label}><button aria-label={label} aria-current={view === id ? 'page' : undefined} onClick={() => navigate(id)} className={`atlas-nav-button ${view === id ? 'active' : ''}`}><Icon size={19} /></button></Tip>)}</nav></div><div className="atlas-top-actions"><Tip label="Settings"><button aria-label="Settings" aria-current={view === 'settings' ? 'page' : undefined} onClick={() => navigate('settings')} className={`atlas-nav-button ${view === 'settings' ? 'active' : ''}`}><Settings size={19} /></button></Tip><Tip label="Toggle theme"><button className="atlas-nav-button" aria-label="Toggle theme" onClick={() => setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')}>{mounted && resolvedTheme === 'dark' ? <Sun size={19} /> : <Moon size={19} />}</button></Tip><Tip label={connectionLabel}><span className="connection-indicator" tabIndex={0} role="status" aria-label={connectionLabel}><span className={`service-dot ${connection}`} /></span></Tip></div></header>;
}