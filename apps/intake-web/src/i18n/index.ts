import de from "./de.json";
import en from "./en.json";
import pl from "./pl.json";

export type Locale = "de" | "en" | "pl";
type Messages = Record<string, string>;

const catalogs: Record<Locale, Messages> = { de, en, pl };

/** German is the primary language; missing EN/PL keys fall back to German, then to the key. */
export function t(key: string, locale: Locale = "de"): string {
  return catalogs[locale][key] ?? catalogs.de[key] ?? key;
}

export function errorMessage(detail: string, locale: Locale = "de"): string {
  const key = `error.${detail}`;
  return key in catalogs.de ? t(key, locale) : t("error.generic", locale);
}
