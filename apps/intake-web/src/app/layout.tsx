import type { Metadata } from "next";
import { connection } from "next/server";
import "./globals.css";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `CasePal – ${t("app.title")}`,
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default async function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  await connection(); // per-request rendering: the CSP nonce is applied (ADR-0023)
  return (
    <html lang="de">
      <body>
        <header className="site-header">CasePal</header>
        <main className="container">{children}</main>
      </body>
    </html>
  );
}
