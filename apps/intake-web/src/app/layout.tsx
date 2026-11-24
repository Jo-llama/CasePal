import type { Metadata } from "next";
import "./globals.css";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `casepal – ${t("app.title")}`,
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="de">
      <body>
        <header className="site-header">casepal</header>
        <main className="container">{children}</main>
      </body>
    </html>
  );
}
