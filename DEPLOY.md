# Putting Quality Hub live (Supabase + Render)

```
Browser ── sign in (Supabase Auth, invited emails only) ──► Quality Hub on Render ──► Supabase Postgres
Agents ─── runs via the SDK (agent API key) ─────────────►
```

- **Supabase** holds the data (Postgres) and the sign-in (Auth).
- **Render** runs the Quality Hub server from this repository's `Dockerfile` (`render.yaml` describes it).
- Without Supabase settings the server runs exactly as on a laptop (SQLite, no sign-in), so local use is unchanged.

Allow about 30 minutes. You need a Supabase account, a Render account and a GitHub (or GitLab) repository for this
folder: Render deploys from a repository.

## 1. Supabase: database and sign-in

1. **Create a project** at supabase.com. Pick the region closest to where you'll run Render (e.g. both in
   Frankfurt or both in Oregon) and set a database password; keep it somewhere safe.
2. **Database connection string**: *Connect* (top of the project page) → **Session pooler** → copy the URI. It looks like
   `postgresql://postgres.<project-ref>:[YOUR-PASSWORD]@aws-0-<region>.pooler.supabase.com:5432/postgres`.
   Put your password in place of `[YOUR-PASSWORD]`. This is `DATABASE_URL`. (Use the *session pooler*: Render cannot
   reach Supabase's direct connection, which is IPv6 only.)
3. **Project URL and public key**: *Project Settings → API Keys*. Copy the **Project URL** (`SUPABASE_URL`, e.g.
   `https://abcd1234.supabase.co`) and the **anon** key (*Legacy API keys* tab; `SUPABASE_ANON_KEY`). This key is public
   by design: the browser uses it to sign in.
4. **Invite-only sign-in**: *Authentication → Sign In / Providers*:
   - **Email** provider on; turn **Allow new users to sign up** off. Then only invited people can get a sign-in link.
5. **Where sign-in links go**: *Authentication → URL Configuration*. After Render gives you a URL (step 2.4), set
   **Site URL** to it (e.g. `https://quality-hub.onrender.com`) and add the same URL under **Redirect URLs**.
6. **Invite people**: *Authentication → Users → Add user → Send invitation* for each email. Add the same emails to
   `ALLOWED_EMAILS` on Render (a second lock on the server).
7. **Emails to people outside your Supabase team**: Supabase's built-in email sender only delivers to members of your
   Supabase organisation and only a few emails an hour. To invite anyone else, set up your own email sender under
   *Authentication → Emails → SMTP Settings* (e.g. Resend, SendGrid, Postmark, or your company's SMTP).
8. **Only if your project uses the legacy JWT secret** (*Project Settings → JWT Keys*: "Legacy JWT secret" is in use):
   copy it as `SUPABASE_JWT_SECRET`. Newer projects sign with keys the server fetches by itself, so leave it empty.

## 2. Render: the Quality Hub server

1. **Put this folder in a private GitHub repository** (Render deploys from Git). From this folder:
   ```bash
   git init && git add . && git commit -m "Quality Hub"
   ```
   then create an empty **private** repository on GitHub and follow its "push an existing repository" commands.
   `.gitignore` already keeps out the local database, Python environments, `.env` files and a local `samples/` folder.
2. In Render: **New → Blueprint**, connect the repository. Render reads `render.yaml` and asks for the values marked
   `sync: false`:
   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | the session pooler URI with your password (1.2) |
   | `SUPABASE_URL` | the Project URL (1.3) |
   | `SUPABASE_ANON_KEY` | the anon key (1.3) |
   | `ALLOWED_EMAILS` | e.g. `you@company.com, qc.lead@company.com` |
   | `SUPABASE_JWT_SECRET` | only for legacy-secret projects (1.8); otherwise leave empty |
3. **Apply**. The first build takes a few minutes. The `starter` plan stays on; the `free` plan sleeps after 15 idle
   minutes (the first request then takes about a minute).
4. Render shows the URL, e.g. `https://quality-hub.onrender.com`. Check `https://<your-url>/api/health`: it should say
   `"database": "postgres", "sign_in": true`. Go back to step 1.5 and put this URL into Supabase.

## 3. First sign-in and set-up

1. Open the URL, enter your invited email, click the link in the email. You land in Quality Hub, signed in; your email
   shows in the top bar and in the Activity tab.
2. The database starts empty: **+ Add agent**, then upload the gold set, reference data (e.g. `rules.json`), and add
   evaluators, or **Evaluators → Import plan** with a plan file (e.g. `ai-search-agent/evals/ai_search_eval_plan.json`).
3. **Connect the agent**: on the agent's *Connect agent (SDK)* tab, copy the API key, and in the agent's `.env` set
   ```
   QH_API_URL=https://<your-render-url>
   QH_API_KEY=<the new key>
   ```
   Restart the agent; its runs now appear under Live monitoring.
4. **Try the agent / Test by running the agent** need the agent at a **public** URL. The hosted Quality Hub refuses
   `localhost` and private network addresses (it cannot reach your laptop, and must not reach internal systems).
   Agents on your laptop still log runs through the SDK.

## Updating

Every push to the repository's main branch redeploys (`autoDeploy: true`). New database columns are added on startup;
nothing to run by hand.

## Settings reference

| Variable | Needed | Meaning |
|---|---|---|
| `DATABASE_URL` | yes (hosted) | Postgres URI; without it, a local SQLite file |
| `SUPABASE_URL` | yes (hosted) | turns sign-in on |
| `SUPABASE_ANON_KEY` | yes (hosted) | public key the browser signs in with |
| `ALLOWED_EMAILS` | recommended | comma separated; only these emails can use the app |
| `SUPABASE_JWT_SECRET` | legacy projects | checks sign-in tokens signed with the legacy secret |
| `MAX_UPLOAD_MB` | no (25) | largest upload accepted |
| `BLOCK_PRIVATE_AGENT_URLS` | no | `1` / `0` forces the private-address check on or off (default: on when sign-in is on) |

## Not done yet (before wider use)

- Agent API keys are stored as plain text in the database (they are only shown to signed-in users).
- Scoring runs inside each request; very high live traffic would need a background queue.
- Supabase's free plan pauses a project after a week without activity; use a paid plan for anything people rely on.
- Backups: Supabase takes daily backups on paid plans; on the free plan, export regularly.
