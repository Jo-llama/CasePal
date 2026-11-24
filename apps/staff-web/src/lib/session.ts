"use client";

import { useEffect, useState } from "react";

import { api, ApiError } from "./api";

export type Me = { oid: string; roles: string[] };

/** The signed-in staff member (roles from the verified token, via the API). */
export function useMe(): { me: Me | null; loading: boolean } {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    api<Me>("/me")
      .then((value) => {
        if (!cancelled) setMe(value);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setMe(null);
        if (e instanceof ApiError && (e.status === 401 || e.detail === "signed_out")) {
          window.location.replace("/login");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  return { me, loading };
}

export const isLawyer = (me: Me | null) => !!me?.roles.includes("HandlingLawyer");
export const isAdmin = (me: Me | null) => !!me?.roles.includes("Admin");
