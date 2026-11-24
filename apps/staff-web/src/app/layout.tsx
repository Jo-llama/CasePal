import type { Metadata } from "next";
import { connection } from "next/server";

import { Header } from "@/components/Header";

import "./globals.css";

export const metadata: Metadata = {
  title: "CasePal – Kanzlei",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default async function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  await connection(); // per-request rendering: the CSP nonce is applied (ADR-0023)
  return (
    <html lang="de">
      <body>
        <Header />
        <main className="container">{children}</main>
      </body>
    </html>
  );
}
