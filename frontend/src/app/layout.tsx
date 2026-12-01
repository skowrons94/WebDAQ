import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import { Toaster } from "@/components/ui/toaster"
import { ThemeProvider } from "@/components/theme-provider"

const inter = Inter({ subsets: ["latin"] });

export const metadata: Metadata = {
  // Until the installation's own name is read (store/site-store): each page
  // then sets "<Page> · <name>".
  title: "WebDAQ",
  description: "Data acquisition, run control and logbook for nuclear physics experiments",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className={inter.className}>
        <ThemeProvider
          attribute="class"
          defaultTheme="system"
          enableSystem
          disableTransitionOnChange
        >        
        {children}
          <Toaster />

        </ThemeProvider>
      </body>
    </html>
  );
}
