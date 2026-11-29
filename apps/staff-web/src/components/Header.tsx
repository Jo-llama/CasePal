"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { signOut } from "@/lib/auth";

export function Header() {
  const path = usePathname();
  const signedIn = path !== "/login";
  return (
    <header className="site-header">
      <span className="brand">CasePal · Kanzlei</span>
      {signedIn && (
        <>
          <nav>
            <Link href="/cases">Akten</Link>
            <Link href="/admin">Administration</Link>
          </nav>
          <button
            type="button"
            className="secondary"
            onClick={async () => {
              await signOut();
              window.location.replace("/login");
            }}
          >
            Abmelden
          </button>
        </>
      )}
    </header>
  );
}
