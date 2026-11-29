"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError } from "@/lib/api";
import { errorText } from "@/lib/format";

type State<T> = { data: T | null; error: string | null };

/**
 * Loads data for a view. ``key`` identifies the request (e.g. case id + view); ``reload`` after
 * actions. State is only set in the promise callbacks, never synchronously in the effect.
 */
export function useLoad<T>(loader: () => Promise<T>, key: string) {
  const [state, setState] = useState<State<T>>({ data: null, error: null });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    loader().then(
      (data) => {
        if (!cancelled) setState({ data, error: null });
      },
      (e: unknown) => {
        if (!cancelled) setState((s) => ({ data: s.data, error: messageOf(e) }));
      },
    );
    return () => {
      cancelled = true;
    };
    // ``key`` captures everything the loader depends on.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, version]);

  const reload = useCallback(() => setVersion((v) => v + 1), []);
  const setError = useCallback((error: string | null) => setState((s) => ({ ...s, error })), []);
  return { data: state.data, error: state.error, setError, reload };
}

export function messageOf(e: unknown): string {
  return errorText(e instanceof ApiError ? e.detail : "error");
}
