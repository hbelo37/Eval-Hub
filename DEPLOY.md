# Putting Quality Hub live (Supabase + Render)

```
Browser ── sign in (Supabase Auth, invited emails only) ──► Quality Hub on Render ──► Supabase Postgres
Agents ─── runs via the SDK (agent API key) ─────────────►
```

- **Supabase** holds the data (Postgres) and the sign-in (Auth).
- **Who gets in**: with `ADMIN_EMAILS` set, anyone can ask for access by signing in, and an admin approves them on the
  *Access* page (top bar). Without it, only people you invite in Supabase get in.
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
4. **Sign-in**: *Authentication → Sign In / Providers*: **Email** provider on, all other providers off. Then choose:
   - **You approve people** (recommended): leave **Allow new users to sign up** *on* and set `ADMIN_EMAILS` on Render.
     People without access get no email: entering their address sends an access request to the *Access* page, and
     once an admin approves it they get a sign-in link the next time they enter their email.
   - **A fixed list**: leave **Allow new users to sign up** *on*, leave `ADMIN_EMAILS` empty and list the emails in
     `ALLOWED_EMAILS`. Only those emails get in.
   - **Invite in Supabase**: turn **Allow new users to sign up** *off*, leave both lists empty, and invite people in
     Supabase (step 6). Only people in Supabase's user list get a sign-in link.

   With `ADMIN_EMAILS` or `ALLOWED_EMAILS` set, sign-ups must stay *on*: Quality Hub decides who gets in, and with
   sign-ups off Supabase only sends links to people already in its user list.
5. **Where sign-in links go**: *Authentication → URL Configuration*. After Render gives you a URL (step 2.4), set
   **Site URL** to it (e.g. `https://quality-hub.onrender.com`) and add the same URL under **Redirect URLs**.
6. **Invite people** (only for the *Invite in Supabase* setup): *Authentication → Users → Add user → Send invitation*
   for each email. With `ADMIN_EMAILS` or `ALLOWED_EMAILS` set, skip this: people sign in themselves.
7. **Emails to people outside your Supabase team**: Supabase's built-in email sender only delivers to members of your
   Supabase organisation and only a few emails an hour. To invite anyone else, set up your own email sender under
   *Authentication → Emails → SMTP Settings* (e.g. Resend, SendGrid, Postmark, or your company's SMTP).
8. **Only if your project uses the legacy JWT secret** (*Project Settings → JWT Keys*: "Legacy JWT secret" is in use):
   copy it as `SUPABASE_JWT_SECRET`. Newer projects sign with keys the server fetches by itself, so leave it empty.

## 2. Render: the Quality Hub server

1. **Put this folder in a GitHub repository** (Render deploys from Git). `.gitignore` already keeps out the local
   database, Python environments, `.env` files and a local `samples/` folder.
2. In Render, either
   - **New → Web Service** (works on the **Free** instance type): connect the repository, Language **Docker**, Branch
     `main`, Instance type **Free** (or a paid one), *Advanced → Health Check Path* `/api/health`, and add the variables
     below under **Environment Variables**; or
   - **New → Blueprint**: Render reads `render.yaml` (paid *Starter* plan; change `plan:` to `free` for the free one)
     and asks for the values marked `sync: false`.

   The variables:
   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | the session pooler URI with your password (1.2) |
   | `SUPABASE_URL` | the Project URL (1.3) |
   | `SUPABASE_ANON_KEY` | the anon key (1.3) |
   | `ADMIN_EMAILS` | you (and anyone else who approves people), e.g. `you@company.com` |
   | `ALLOWED_EMAILS` | optional: people approved in advance, e.g. `qc.lead@company.com` |
   | `SUPABASE_JWT_SECRET` | only for legacy-secret projects (1.8); otherwise leave empty |
3. **Apply**. The first build takes a few minutes. The `starter` plan stays on; the `free` plan sleeps after 15 idle
   minutes (the first request then takes about a minute).
4. Render shows the URL, e.g. `https://quality-hub.onrender.com`. Check `https://<your-url>/api/health`: it should say
   `"database": "postgres", "sign_in": true`. Go back to step 1.5 and put this URL into Supabase.

## 3. First sign-in and set-up

1. Open the URL, enter your email, click the link in the email. You land in Quality Hub, signed in; your email
   shows in the top bar and in the Activity tab. As an admin you also see **Access** in the top bar.
2. **Letting people in** (with `ADMIN_EMAILS`): send them the URL. When they enter their email the first time, no
   sign-in email is sent; they're told the admin has been asked, and the **Access** link in your top bar shows how many
   are waiting. *Approve* or *Reject* them there;
   *Approve in advance* lets someone in before they sign in, and *Remove access* takes it away at once. Quality Hub
   does not email you about new requests, so check the Access page (or tell people to message you).
3. The database starts empty: **+ Add agent**, then upload the gold set, reference data (e.g. `rules.json`), and add
   evaluators, or **Evaluators → Import plan** with a plan file (e.g. `ai-search-agent/evals/ai_search_eval_plan.json`).
4. **Connect the agent**: on the agent's *Connect agent (SDK)* tab, copy the API key, and in the agent's `.env` set
   ```
   QH_API_URL=https://<your-render-url>
   QH_API_KEY=<the new key>
   ```
   Restart the agent; its runs now appear under Live monitoring.
5. **Try the agent / Test by running the agent** need the agent at a **public** URL. The hosted Quality Hub refuses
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
| `ADMIN_EMAILS` | recommended | comma separated; turns on approval: these people approve everyone else on the Access page |
| `ALLOWED_EMAILS` | no | comma separated; approved in advance (with `ADMIN_EMAILS`), or the only emails allowed (without it) |
| `SUPABASE_JWT_SECRET` | legacy projects | checks sign-in tokens signed with the legacy secret |
| `MAX_UPLOAD_MB` | no (25) | largest upload accepted |
| `BLOCK_PRIVATE_AGENT_URLS` | no | `1` / `0` forces the private-address check on or off (default: on when sign-in is on) |

## Not done yet (before wider use)

- Agent API keys are stored as plain text in the database (they are only shown to signed-in users).
- Scoring runs inside each request; very high live traffic would need a background queue.
- Supabase's free plan pauses a project after a week without activity; use a paid plan for anything people rely on.
- Backups: Supabase takes daily backups on paid plans; on the free plan, export regularly.
