# Staff panel (ADR-0007). Build from the repository root: docker build -f apps/staff-web/Dockerfile .
# Rewrites and NEXT_PUBLIC_* values are fixed at build time, so they are build arguments.
FROM node:22-slim AS build
ARG CASEPAL_API_URL=http://api:8000
ARG NEXT_PUBLIC_STAFF_AUTH=dev
ARG NEXT_PUBLIC_ENTRA_CLIENT_ID=""
ARG NEXT_PUBLIC_ENTRA_TENANT_ID=""
ARG NEXT_PUBLIC_ENTRA_API_SCOPE=""
ENV CASEPAL_API_URL=$CASEPAL_API_URL NEXT_TELEMETRY_DISABLED=1 \
    NEXT_PUBLIC_STAFF_AUTH=$NEXT_PUBLIC_STAFF_AUTH \
    NEXT_PUBLIC_ENTRA_CLIENT_ID=$NEXT_PUBLIC_ENTRA_CLIENT_ID \
    NEXT_PUBLIC_ENTRA_TENANT_ID=$NEXT_PUBLIC_ENTRA_TENANT_ID \
    NEXT_PUBLIC_ENTRA_API_SCOPE=$NEXT_PUBLIC_ENTRA_API_SCOPE
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
COPY apps/staff-web/package.json apps/staff-web/
RUN pnpm install --frozen-lockfile --filter staff-web...
COPY apps/staff-web apps/staff-web
RUN pnpm --filter staff-web build

FROM node:22-slim
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3001 HOSTNAME=0.0.0.0
WORKDIR /app
COPY --from=build /src/apps/staff-web/.next/standalone ./
COPY --from=build /src/apps/staff-web/.next/static ./apps/staff-web/.next/static
COPY --from=build /src/apps/staff-web/public ./apps/staff-web/public
USER node
EXPOSE 3001
CMD ["node", "apps/staff-web/server.js"]
