#!/bin/zsh
# Put Job Radar on Vercel. Run it yourself in Terminal; it asks before anything that needs your decision.
#   scripts/deploy_vercel.sh            first deploy (or redeploy)
# Steps: sign in to Vercel → link project → free Neon Postgres → secrets → (optional) copy your Mac data → deploy.
set -e
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/node/bin:$PATH"
command -v vercel >/dev/null || { echo "Vercel CLI not found. Install Node, then: npm i -g vercel"; exit 1; }

step() { print -P "\n%B▸ $1%b"; }

step "1/6  Vercel account"
vercel whoami >/dev/null 2>&1 || vercel login
echo "Signed in as $(vercel whoami 2>/dev/null)"

step "2/6  Link this folder to a Vercel project called job-radar"
[ -f .vercel/project.json ] || vercel link --yes --project job-radar

step "3/6  Database (free Neon Postgres)"
if vercel env ls 2>/dev/null | grep -qE "^\s*(DATABASE_URL|POSTGRES_URL)\b"; then
  echo "Database already connected."
else
  echo "This installs Neon's free plan on your Vercel account and connects it to the project."
  echo "Vercel/Neon will show their terms; accept them only if you agree."
  vercel integration add neon
  for i in 1 2 3 4 5 6; do  # the new variables take a few seconds to show up
    vercel env ls 2>/dev/null | grep -qE "^\s*(DATABASE_URL|POSTGRES_URL)\b" && break; sleep 5
  done
  vercel env ls 2>/dev/null | grep -qE "^\s*(DATABASE_URL|POSTGRES_URL)\b" || {
    echo "No DATABASE_URL yet. In the Vercel dashboard: job-radar → Storage → connect the Neon database to this project, then run this script again."; exit 1; }
fi

step "4/6  Secrets (stored by Vercel as sensitive env vars; never printed)"
[ -f .env.cloud ] || .venv/bin/python scripts/migrate_to_cloud.py --new-key
for k in JR_MASTER_KEY CRON_SECRET; do
  if ! vercel env ls 2>/dev/null | grep -qE "^\s*$k\b"; then
    grep "^$k=" .env.cloud | cut -d= -f2- | tr -d '\n' | vercel env add "$k" production --sensitive >/dev/null
    echo "Added $k"
  else
    echo "$k already set (kept)"
  fi
done
if ! vercel env ls 2>/dev/null | grep -qE "^\s*JR_PASSWORD\b"; then
  read -rs "pw?Choose the password for your Job Radar website (12+ characters): "; echo
  [ ${#pw} -ge 12 ] || { echo "Too short."; exit 1; }
  printf %s "$pw" | vercel env add JR_PASSWORD production --sensitive >/dev/null; unset pw
  echo "Added JR_PASSWORD"
else
  echo "JR_PASSWORD already set (kept). Change it in the Vercel dashboard if needed."
fi

step "5/6  Copy your Mac data into the cloud database? (jobs, pipeline, content bank, template, profile; NOT your transcript, NOT API keys)"
read -r "ans?Copy now? [y/N] "
if [[ "$ans" == [yY]* ]]; then
  tmp=$(mktemp); vercel env pull "$tmp" --environment=production --yes >/dev/null
  DATABASE_URL=$(grep -E '^(DATABASE_URL|POSTGRES_URL)=' "$tmp" | head -1 | cut -d= -f2- | tr -d '"')
  rm -f "$tmp"
  [ -z "$DATABASE_URL" ] && [ -f .env.local ] && DATABASE_URL=$(grep -E '^DATABASE_URL=' .env.local | head -1 | cut -d= -f2- | tr -d '"')
  if [ -z "$DATABASE_URL" ]; then  # sensitive values can't be pulled
    echo "Vercel keeps the database URL hidden. Copy it from: vercel integration open neon → your database → Connection string."
    read -rs "DATABASE_URL?Paste the postgres:// connection string (hidden): "; echo
  fi
  DATABASE_URL="$DATABASE_URL" .venv/bin/python scripts/migrate_to_cloud.py
  unset DATABASE_URL
fi

step "6/6  Deploy"
url=$(vercel deploy --prod --yes 2>&1 | grep -oE 'Production URL: https://[^" ]+' | head -1 | sed 's/Production URL: //')
[ -n "$url" ] || url="(see vercel.com → job-radar → Domains)"
echo "\nLive at: $url"
echo "Next: open it, sign in, then Settings → API keys (paste keys) and Settings → Discord bot (step 5 shows the Interactions Endpoint URL)."
echo "Keep .env.cloud safe (it holds JR_MASTER_KEY; without it the encrypted data in the database can't be read)."
