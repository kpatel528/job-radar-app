# Running Job Radar in production

Job Radar runs three ways from the same code: on a Mac (`run.sh`), on Vercel + Neon (the live site), and as a
container (Docker Compose or Kubernetes). This page covers the container, monitoring, CI/CD and analytics pieces.

## Health and metrics

| Endpoint | What it answers | Auth |
|---|---|---|
| `GET /healthz` | Is the process up? (liveness) | open |
| `GET /readyz` | Can it reach the database? `503` if not (readiness) | open |
| `GET /metrics` | Prometheus metrics | open on the Mac; elsewhere `Authorization: Bearer $METRICS_TOKEN` (or `CRON_SECRET`) |

Metrics (`app/observability.py`):
- **HTTP:** request counts and a latency histogram by route template and status.
- **Business gauges:** jobs by status and eligibility, new jobs in 24 h, search runs and source fetches by status,
  the time of the last successful search, AI calls, cost and errors, background tasks, and monthly spend.

Every request is logged as one JSON line with an `X-Request-ID` that is also returned to the client.

Monitoring stack: `docker compose --profile monitoring up -d`:
- Prometheus is at :9090. It scrapes `/metrics`, and the alert rules are in `deploy/monitoring/alerts.yml`: app down,
  database down, no successful search in 6 h, more than 5% errors, AI errors, and AI spend over budget.
- Grafana is at :3000, with a 12-panel dashboard provisioned from `deploy/monitoring/grafana/`.

## Containers

- `Dockerfile`:
  - multi-stage build;
  - Tectonic pinned and checksum-verified for amd64 and arm64;
  - non-root user (uid 10001);
  - `HEALTHCHECK` on `/healthz`.
- `docker compose up -d --wait`: app + Postgres 17, with the app bound to 127.0.0.1 only. Put secrets in
  `.env.docker` (copy `.env.docker.example`).

## Kubernetes (`k8s/`, apply with `kubectl apply -k k8s`)

- **Deployment:**
  - 2 replicas, zero-downtime rolling updates, spread across nodes;
  - startup, liveness and readiness probes on `/healthz` and `/readyz`;
  - resource requests and limits;
  - read-only root filesystem, all capabilities dropped, `restricted` Pod Security.
- **HorizontalPodAutoscaler** (2–5 pods at 70% CPU) and a PodDisruptionBudget.
- **CronJob** `job-radar-tick`: calls `/api/cron/tick` hourly with the cron secret (the same job Vercel Cron does).
- **Postgres StatefulSet** for local clusters and CI. In production, point `DATABASE_URL` at a managed database.
- **NetworkPolicy:** only the app can reach Postgres.
- **Secrets:** create them with `kubectl create secret` (see `k8s/secret.example.yaml`). They are never stored in git.

## Infrastructure as code (`infra/terraform/`)

Describes the hosted setup:
- a Neon Postgres project (PG 17, one day of point-in-time restore);
- the Vercel project and its sensitive environment variables;
- a generated Fernet master key and cron secret.

Tokens come from `VERCEL_API_TOKEN` / `NEON_API_KEY`. Existing resources can be adopted with `terraform import`
(commands in `main.tf`). CI runs `fmt`, `init` and `validate`; nothing is applied automatically.

## CI/CD (`.github/workflows/ci.yml`)

| Job | What it proves |
|---|---|
| lint | `ruff` (pyflakes, bugbear, bandit rules, pyupgrade, isort) |
| test (sqlite, postgres) | the full pytest suite on both databases, with coverage and JUnit reports |
| secrets | `gitleaks` over the whole git history |
| security | `bandit` (medium+) on the app, `pip-audit` on dependencies |
| CodeQL (own workflow) | static security analysis of the Python, JavaScript and workflow files; public repositories only |
| docker | image builds; Trivy scan; Compose brings app + Postgres up healthy; smoke test of `/healthz`, `/readyz`, `/metrics` |
| kubernetes | a kind cluster: server-side dry run, deploy, rollouts complete, smoke test through the Service, metrics need the token, CronJob is valid |
| warehouse | dbt build twice on synthetic data (incremental + snapshot paths), docs artifact |
| terraform | `fmt -check`, `init`, `validate` |
| deploy | only on `main`, only when every job passed and the repository variable `DEPLOY_ENABLED` is `true`: deploys to Vercel, smoke-tests production, rolls back automatically if it fails |

Dependabot keeps pip, Docker and Actions versions current.

## Analytics warehouse (`analytics/`)

ELT into DuckDB with dbt:
- `scripts/export_warehouse.py` extracts allow-listed columns over a read-only connection;
- dbt builds staging views, a star schema (dates, companies, sources, postings, job×skill bridge, source runs,
  applications, AI calls) and reporting marts (weekly pipeline, source yield, application funnel, AI cost, skill demand);
- a type-2 snapshot of job status;
- 75 data tests.

See `analytics/README.md`.

## Accessibility

The UI is checked with axe-core against WCAG 2.2 A/AA and best-practice rules, on every page in light and dark mode.
- **Contrast:** muted text meets 4.5:1 on every light background.
- **Links:** links inside text are underlined.
- **Labels:** every form control has an accessible name.
- **Tables:** header cells have screen-reader text.
- **Keyboard:** a skip link reaches the main content.
- **Login page:** has a `main` landmark and announces errors.
