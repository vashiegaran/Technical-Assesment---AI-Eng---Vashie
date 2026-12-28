'use client';

import { ThemeProvider } from 'next-themes';
import * as Tooltip from '@radix-ui/react-tooltip';
import { Toaster } from 'sonner';

export default function Providers({ children }) {
  return <ThemeProvider attribute="class" defaultTheme="system" enableSystem><Tooltip.Provider delayDuration={200}>{children}<Toaster richColors /></Tooltip.Provider></ThemeProvider>;
}