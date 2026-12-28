import './styles.css';
import { Geist, Geist_Mono } from 'next/font/google';
import Providers from '../components/providers';

const geist = Geist({ subsets: ['latin'], variable: '--font-geist-sans' });
const geistMono = Geist_Mono({ subsets: ['latin'], variable: '--font-geist-mono' });

export const metadata = {
  title: 'Signal | Knowledge workspace',
  description: 'Document ingestion and knowledge graph workspace',
};

export default function RootLayout({ children }) {
  return <html lang="en" suppressHydrationWarning><body className={`${geist.variable} ${geistMono.variable} antialiased`}><Providers>{children}</Providers></body></html>;
}