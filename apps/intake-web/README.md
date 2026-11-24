# intake-web

Client intake (Next.js 16). Link entry (`/i#<token>`), one-time code, session page with
encrypted draft save. API calls go same-origin through `/api/intake/*` (rewrite to the API).

```bash
pnpm dev          # needs the API on CASEPAL_API_URL (default http://localhost:8000)
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```
