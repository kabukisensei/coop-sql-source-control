# Using coop-sql-source-control from coop-agent

coop-agent calls standalone tools by shelling out and reading JSON, the way its
`data_doc` tool drives `coop-data-doc`. This tool is built for the same pattern.

## What the tool already guarantees

- `--json` on every command prints exactly one JSON document on stdout.
  Success is `{"ok": true, "command": …}`; a problem the user must fix is
  `{"ok": false, "error": {"kind": "config" | "connect" | "read" | "locks" | …, "message": …}}`
  with exit code 2. The message is written for a person and says what to do.
- A database that cannot be opened says why in `error.kind`, so the agent never has
  to read the message to decide what to do:

  | `kind` | Meaning | What to do |
  | --- | --- | --- |
  | `sign_in_required` | Azure wants a fresh interactive sign-in (an expired or revoked sign-in, MFA, no login at all) | Ask the user to sign in, then run the command again |
  | `azure_cli_unavailable` | The Azure CLI, which holds the sign-in, is not installed | Ask the user to install it; signing in cannot work without it |
  | `database_access_denied` | The sign-in worked, but the account cannot open the database | Ask for access; do not sign in again |
  | `connect` | Anything else: the server is unreachable, a firewall, a wrong password, a sign-in a policy blocks | Show the message |

  The error also has `target` (the target's name), `code` when Azure named an Entra
  error (`"AADSTS70043"`), and `"action": "sign_in"` when signing in fixes it:
  `{"ok": false, "error": {"kind": "sign_in_required", "message": …, "code": "AADSTS70043", "target": "dev", "action": "sign_in"}}`.
  A field that is not known is left out. A sign-in that a Conditional Access policy
  blocks outright (a device that is not compliant, for example) stays `connect` and
  keeps its `code`, because signing in again does not help.
- `sqlsc sign-in --target NAME --json` is the one command that opens a prompt (the
  Azure sign-in, in a browser or the Windows account picker), so the agent runs it
  only when the user asks to sign in, never on its own and never in CI. It answers
  `{"ok": true, "target": …, "tenant_id": … or null, "verified": true, "expires_on": "2026-12-15T18:00:00Z"}`
  only after a token for Azure SQL was really acquired; the token itself is never in
  any output. Its failures are `sign_in_required` (the sign-in did not produce a
  token), `sign_in_cancelled` (the prompt was closed or interrupted, or
  `"code": "timeout"` after `--timeout` seconds, default 300),
  `azure_cli_unavailable` and `config` (the target does not sign in to Azure). It
  opens no database, writes no file and never signs anyone out. After it succeeds,
  re-running a read such as `status` is safe; a command that writes (`commit`,
  `get-latest`, `deploy`, `checkin`) is run again only when the user asks for it.
- `status` says whether its comparison was complete: `completeness.complete`, with
  typed `completeness.reasons` when it was not (see below). An empty `changes` list
  alone does not mean the repo matches the database.
- No command prompts, so nothing hangs under the agent.
- No password, token or connection string appears in any output. Target
  summaries carry only name, kind, server, database, sign-in mode and source.
- Targets come from the same `.coop/project.yml` `sql_targets` the agent
  already uses, so `dev`, `test` and `prod` mean the same thing in both.
- `status`, `diff` and `targets` only read the catalog. `script` writes files in
  the repo's scripts folder and nothing else; it never runs DDL. `commit` adds a
  git commit of exactly those files. `get-latest` and `deploy` are the only commands
  that change a database's objects or rows. `get-latest` never touches a
  protected target (prod); `deploy` changes one only with `--confirm <target>`,
  which the agent passes only after the user approves that release. `--dry-run`
  and `--output` on either show the script without running it.
- `script` with no objects named leaves a file when the sync record shows the
  repo side changed since the last sync, as `commit` does, and lists it under
  `held_back` with the reason. With no sync record yet (a fresh clone), it holds
  every file that differs (`origin` `unknown`); an object the repo has no file for
  is still written. `commit` does not hold those: with no sync record it still
  writes the database's version of a file that differs, so look at `sqlsc status`
  first on a fresh clone.
  Scripting the object by name (or `--force`) writes the database's version; an
  agent does that only after the user says the database's side wins.
- `commit` also commits `sqlsc.yml`, `.gitattributes`, `.gitignore` and the
  scripts folder's `.editorconfig` while they are new or changed (listed as
  `setup_files`), so the first baseline commit links
  the repo without a shell `git commit`.
- `schemas` / `exclude_schemas` in `sqlsc.yml` (written by `init --schema` /
  `--exclude-schema`) narrow every command to part of the database.
- `layout` in `sqlsc.yml` (written by every `init` since 1.0.16) is `schema`
  (`dbo/Tables/Customer.sql`, what SSMS's Create Project from Database writes; the
  default for an empty folder) or `type` (sqlsc's older `Tables/dbo.Customer.sql`);
  a folder that already holds files keeps their layout, and with no key the files decide. Every answer's
  header carries `layout`. Files in the other layout make `status` warn and every
  writing command refuse with `"error": {"kind": "layout"}` before touching anything,
  so an agent should pass the warning on rather than script around it.
  In the `schema` layout a DML trigger's `path` is its table's file (DacFx keeps
  triggers there); two changes can name one file.
- `data add` and `data remove` only write or delete files under `Data/`.
- `commit` and `checkin` fast-forward the branch onto its upstream before they read
  anything (`--no-pull` skips it) and refuse, with `"error": {"kind": "git"}`, on a
  detached HEAD, a merge in progress, unresolved conflicts, a missing git identity or
  a branch that cannot fast-forward; the answer's `git` block says what was pulled.
  coop-agent's own fetch-and-fast-forward before `sql_source commit` stays: the two
  agree, and sqlsc's check also covers the SSMS window and the shell.
- `commit --prepared-by "coop-agent <version>"` (or the `<agent>:<person>` form of
  `--as` alone) puts a `Prepared-by:` trailer on the commit, so git history says which
  commits the agent prepared while the person stays the author; the answer lists it
  under `prepared_by`. A person's later `checkin` of the agent's checkout adds the
  same trailer on its own.
- `checkout`, `checkin`, `unlock` and `guard` write only to the `sqlsc` schema
  (the lock table and the guard trigger); `checkin` also makes a git commit.
  The guard stops a second login's `ALTER`, `DROP`, index change or `sp_rename`
  on a checked-out object; for `sp_rename` that covers tables, views, procedures,
  functions, columns, indexes and statistics, and does not cover table constraints.
  A checkout that clashes returns `"ok": false` with the owner in `conflicts`
  and exit code 1.

## Wiring it into coop-agent (changes in the coop-agent repo, not done yet)

1. Pin it in `config/release-manifest.json` under `python_tools` so
   `coop install` and `coop update` install it with pipx, and add the matching
   check to `scripts/doctor.ps1`.
2. Add a `sql_source` tool to `extensions/coop-tools/index.ts` that runs
   `coop-sqlsc --json <status|diff> [--target <env>] [objects…]` and renders
   the changes into the tool's `content` (object, action, and for `diff` the
   unified diff, within the 12,000-character cap).
3. Treat `script` as a write, `commit` and `checkin` as source commits (which coop
   leaves to a person), and `get-latest` as a database change:
   under coop's guardrails each runs only after the user approves, and the agent
   shows `get-latest --dry-run` before running it.
4. Before the agent edits an object it runs
   `coop-sqlsc --json checkout <object> --as coop-agent:<user> -m "<task>"`, and
   stops to tell the user if `conflicts` is not empty. After an approved dev change
   it runs `script`, shows the diff, then `commit --as coop-agent:<user> -m "…"`
   (one approval per commit, never `--push` or `--force`) and `unlock --as
   coop-agent:<user>` for what it committed; pushing stays a person's step. A
   checkout held by `coop-agent:<user>` counts as that user's own (`mine` is true
   for them), so the person can also check it in themselves (from the SSMS add-in
   or `sqlsc checkin`). Naming the agent in `--as` keeps it from taking the
   person's own checkouts, and keeps its checkouts apart from everyone else's. Pass
   `--prepared-by "coop-agent <coop version>"` on `commit` so the history names the
   agent and its version.

## Example

```
$ coop-sqlsc --json status --target dev
{
  "ok": true,
  "command": "status",
  "target": {"name": "dev", "kind": "azure_sql", "server": "…", "database": "Sales", "auth": "entra", "source": "coop project.yml"},
  "folder": "C:\\work\\sales\\database",
  "completeness": {"complete": true, "reasons": []},
  "summary": {"new": 1, "changed": 0, "deleted": 0},
  "sides": {"to_commit": 1, "to_get": 0, "conflicts": 0, "unknown_side": 0},
  "user": "ada@example.com",
  "changes": [{"action": "new", "origin": "database", "type": "view", "schema": "dbo", "name": "vSales", "object": "[dbo].[vSales]", "path": "Views/dbo.vSales.sql", "locked_by": null, "mine": false}],
  "locks": [],
  "checkouts": {"state": "ok", "lock_target": "dev", "message": null},
  "warnings": []
}
```

`origin` says which side moved since the repo and this database last agreed
(sqlsc keeps that record itself, per target, under `.sqlsc/`): `database`
(commit it), `repo` (apply it with `get-latest`), `both` (changed on both
sides: show the diff and ask), or `unknown` (never seen in sync). `commit`
leaves `repo` and `both` objects alone and lists them under `held_back`;
`get-latest` leaves `database` and `both` objects alone and lists them under
`kept`. Each entry carries a `reason`. An object dropped on one side and
edited on the other is `both`, never a plain deletion. When that record cannot be
read or saved (a read-only checkout), `status`, `diff`, `migrations`,
`script --dry-run` and `get-latest --dry-run` still answer `ok: true` and say so in `warnings`. `checkin` keeps its
`held_back` objects checked out and answers `ok: false`. `--force` on either command overrides
that, so only pass it when the person has chosen a side.

`completeness` says whether everything in scope was compared, apart from what
`changes` lists. When `complete` is false, `reasons` has one entry for each gap,
each with a `kind` and a `detail` written for a person: `catalog_facet_unread`
(`type`, the `facet` whose read failed, and `paths` of the files held back, possibly
none; one entry for each failed read, so two can share a `type` and its `paths`),
`object_unread` (`object`, `type`, `schema`, `name`, `path`, and `tracked`: whether
the repo has a file for it), `merge_conflict` (`object`, `type`, `schema`, `name`,
`path`; the file has conflict markers and is in `conflicted`, or it has none and git
still lists it under `git.unmerged`; for a migration script `type` is `migration`,
`schema` is empty and `path` is under `Migrations/`, and it is not in `conflicted`) and
`migration_history_unknown`. Read this field rather than the warnings: report
"incomplete" instead of "matches" when it is false, and still show the changes
that were found. A plain `status` exits 0 either way; `status --exit-code` exits
3 when the comparison was incomplete, with or without changes, and 1 when it was
complete and anything differs.

`checkouts` says whether the checkouts could be read: `state` is `ok`,
`not_configured` (the target cannot hold the checkout table and `locks: target:`
names nothing usable), `unreachable`, `access_denied` or `sign_in_required`,
with the `lock_target` they are read from, a `message` when they could not be,
and the Entra error `code` when there is one. Read it rather than the warnings.
When it is not `ok`, `commit` will stop with a `locks` error: say why, and do
not answer it with `--force` unless the person asks for that (see *A shared
checkout database* in the README).

`user` is who sqlsc ran as (git `user.email`, or `--as`); `locked_by` names
who has an object checked out and `mine` is true when that is this user, so
"checked out by you" needs no name comparison.

`status` also lists `migrations.pending`: hand-written scripts under
`Migrations/` that this database has not run yet (see the README). A whole
`get-latest` or `deploy` runs them and lists them under `migrations`; a
`get-latest` of named objects does not. `sqlsc --json migrations` gives every
script with its `state` (`pending`, `applied`, `edited`, or `unknown` when
`sqlsc.Migration` could not be read: then `status` says
`migrations.history_unknown: true` and a whole update fails with error kind
`history` before running anything), and
`sqlsc --json migrations add <name>` creates one and returns its `path`; the
agent then writes the SQL into that file and commits it with `commit`.
