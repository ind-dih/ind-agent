import type { Metadata, Viewport } from 'next'
// Self-hosted variable fonts (no runtime or build-time network fetch).
// Family names and CSS variables are defined in styles/globals.css.
import '@fontsource-variable/inter'
import '@fontsource-variable/lora'
import '@fontsource-variable/jetbrains-mono'
import { ThemeProvider } from '@/components/providers/theme-provider'
import { QueryProvider } from '@/components/providers/query-provider'
import { Toaster } from 'sonner'
import '@/styles/globals.css'

export const metadata: Metadata = {
  title: { default: 'Aribhumi', template: '%s — Aribhumi' },
  description: 'Think deeper. Build further. Aribhumi is a powerful AI assistant for problem solvers.',
  keywords: ['AI', 'assistant', 'chat', 'Aribhumi', 'artificial intelligence'],
  authors: [{ name: 'Aribhumi Team' }],
  creator: 'Aribhumi',
  openGraph: {
    type: 'website',
    locale: 'en_US',
    url: 'https://aribhumi.ai',
    siteName: 'Aribhumi',
    title: 'Aribhumi — Think deeper. Build further.',
    description: 'A powerful AI assistant for problem solvers.',
    images: [{ url: '/og-image.png', width: 1200, height: 630, alt: 'Aribhumi' }],
  },
  twitter: {
    card: 'summary_large_image',
    title: 'Aribhumi',
    description: 'Think deeper. Build further.',
    creator: '@aribhumi_ai',
  },
  icons: {
    icon: '/favicon.ico',
    shortcut: '/favicon-16x16.png',
    apple: '/apple-touch-icon.png',
  },
  manifest: '/site.webmanifest',
}

export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  maximumScale: 1,
  themeColor: [
    { media: '(prefers-color-scheme: light)', color: '#FAFAF8' },
    { media: '(prefers-color-scheme: dark)', color: '#191919' },
  ],
}

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="min-h-screen bg-background font-sans antialiased">
        <ThemeProvider attribute="class" defaultTheme="system" enableSystem disableTransitionOnChange>
          <QueryProvider>
            {children}
            <Toaster
              position="bottom-right"
              toastOptions={{
                classNames: {
                  toast: 'bg-card border border-border text-foreground shadow-lg',
                  description: 'text-muted-foreground',
                  actionButton: 'bg-primary text-primary-foreground',
                  cancelButton: 'bg-muted text-muted-foreground',
                },
              }}
            />
          </QueryProvider>
        </ThemeProvider>
      </body>
    </html>
  )
}
