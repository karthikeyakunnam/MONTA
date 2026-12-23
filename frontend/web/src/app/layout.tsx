import type { Metadata } from 'next';
import Link from 'next/link';
import { JetBrains_Mono, Plus_Jakarta_Sans, Space_Grotesk } from 'next/font/google';
import '@/styles/globals.css';
import { BackendStatus } from '@/components/BackendStatus';

const jakarta = Plus_Jakarta_Sans({
  subsets: ['latin'],
  variable: '--font-jakarta',
  display: 'swap',
});

const spaceGrotesk = Space_Grotesk({
  subsets: ['latin'],
  variable: '--font-display',
  display: 'swap',
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ['latin'],
  variable: '--font-mono-loaded',
  display: 'swap',
});

export const metadata: Metadata = {
  title: 'MONTA Studio — AI Video Editing Engine',
  description: 'Tell MONTA what you want. It edits for you.',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${jakarta.variable} ${spaceGrotesk.variable} ${jetbrainsMono.variable}`}>
      <body>
        <div className="ambient-backdrop" aria-hidden="true" />
        <header className="app-header">
          <Link href="/" className="brand">
            <span className="brand-mark" aria-hidden="true">
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none">
                <rect x="2" y="2" width="20" height="20" rx="6" fill="url(#montaGrad)" />
                <path d="M9.5 7.8L16.8 12L9.5 16.2V7.8Z" fill="#06070a" />
                <defs>
                  <linearGradient id="montaGrad" x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
                    <stop stopColor="#ff7a45" />
                    <stop offset="1" stopColor="#ff3d68" />
                  </linearGradient>
                </defs>
              </svg>
            </span>
            <span className="brand-name">MONTA</span>
            <span className="brand-tag">STUDIO</span>
          </Link>
          <span className="header-pill">14-Layer AI Director</span>
          <span className="spacer" />
          <BackendStatus />
        </header>
        <main className="app-main">{children}</main>
      </body>
    </html>
  );
}
