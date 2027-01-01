# coop-sql-source-control

Source control for SQL Server, Azure SQL and Microsoft Fabric databases, in the
spirit of Redgate SQL Source Control: every object lives in the repo as its own
`.sql` file, and one command tells you what differs between a database and the
repo. `sqlsc commit` puts database changes into git, and `sqlsc get-latest`
brings a database up to date with the repo. `sqlsc checkout` tells the team
you are editing an object and `sqlsc checkin` commits it and lets it go.
`sqlsc data add` keeps a lookup table's rows in the repo too, and `sqlsc deploy`
releases a tagged commit to test or prod. The [SSMS add-in](ssms/README.md)
puts the same commands in a window in SQL Server Management Studio.

It is part of the coop suite: a Python CLI installed with pipx like
`coop-data-doc`, readable for people, and `--json` on every command for
coop-agent, CI and the SSMS add-in.

**Nothing is locked in.** The repo sqlsc keeps is plain git: one `.sql` file per
object, deterministic text, no metadata of its own in the history (the sync record
under `.sqlsc/` is ignored, checkouts live in a table in the database). If sqlsc
stopped tomorrow, the repo would still be the whole database as files: SSMS
Generate Scripts, SqlPackage Extract or a Fabric Git export produce the same shape,
git history, blame and pull requests keep working, and a schema compare (coop's or
SSMS's) still deploys. Checkouts, the sync record, migrations and static data are
optional on top; none of them has to be used.

## Install

From a release (the `.whl` on the [releases page](https://github.com/kabukisensei/coop-sql-source-control/releases)):

```powershell
pipx install .\coop_sql_source_control-1.0.20-py3-none-any.whl
```

or straight from the repo, which needs a GitHub sign-in:

```powershell
pipx install git+https://github.com/kabukisensei/coop-sql-source-control
```

Needs Python 3.10 to 3.13 and the ODBC Driver 18 for SQL Server
(`winget install --id Microsoft.msodbcsql.18 -e`). The tool installs as both
`sqlsc` and `coop-sqlsc`.

## Quick start

### Set up a folder in SSMS

In SSMS 22, right-click a user database in Object Explorer and choose
**Initialize SQL Source Control...**. If the entry is missing, open **Tools >
SQL Source Control** and use **Initialize SQL Source Control…** while no repo
is open. The menu depends on SSMS internals and can disappear after an update.
The [window button](ssms/README.md#setting-up-a-new-database) works wherever
the add-in loads.

Confirm the server, database, target name and kind. The menu fills in the
server and database for you. The button lets you type them. Only a host ending
in `.database.windows.net` preselects Azure SQL. Choose the repo folder with
**Browse…**. For Synapse serverless or a Fabric Lakehouse SQL endpoint, you
can also enter a [shared checkout database](#a-shared-checkout-database).

Review the command and click **Initialize**. For Azure SQL with **Create a Git
repo here** checked, the dialog runs the following command.

```powershell
sqlsc --json --config "<folder>\sqlsc.yml" init --target dev --kind azure_sql --server "<server>.database.windows.net" --database "<database>" --auth entra --git-init
```

Replace the placeholders with your values. `sqlsc init --git-init` writes the
local setup files first and runs `git init` only if the folder is outside a Git
repository. It creates no commit or remote. If Git is missing, `sqlsc.yml` is
already on disk. Install Git and run `git init` in that folder. Omit
`--git-init` to leave Git alone.

Initialize makes no database connection. The add-in opens `sqlsc.yml` and
runs **Refresh** afterward. If the folder already has `sqlsc.yml`, choose
**Open it** to open and refresh the existing setup. When the server and
database are known and absent from the local target list, you can also choose
**Add this database as a new target...**. Check the suggested name and kind.
Review the proposed YAML, file and line, then select **Add to sqlsc.yml**.
If sqlsc refuses an automatic edit, **Copy** gives you the proposed text to
merge by hand. See [Changing an existing sqlsc.yml](#changing-an-existing-sqlscyml).

### Start from a terminal

```powershell
cd my-sql-repo
sqlsc init --kind azure_sql --server myserver.database.windows.net --database Sales
sqlsc status          # what differs between the database and the repo
sqlsc diff dbo.Foo    # the text of one difference
sqlsc commit -m "Script Sales"   # write the changed objects and commit just those files
git pull                          # a teammate's changes arrive as files
sqlsc get-latest                  # apply them to your dev database
```

`init` writes `sqlsc.yml` at the repo root, a `.gitattributes` for the
scripts and an `.editorconfig` in the scripts folder (so SSMS and Visual Studio
save `.sql` files without a byte order mark, as sqlsc writes them, and a first
save is not a change in git); the first `commit` commits them (and `.gitignore`)
with the objects. Inside a repo that has coop's `.coop/project.yml`, `sqlsc init` with no
options uses the contract's `sql_targets` (dev, test, prod) as they are.

In a new repo the scripts folder is named after the database: the example above
puts the objects in `Sales/` and writes `folder: Sales` in `sqlsc.yml`. Characters
a folder name cannot have are dropped, and a database with no usable name gets
`database`. `--folder NAME` picks any other folder. A repo that already has its
scripts keeps them where they are: `init` stays with a `database` folder that
holds scripts, and an `sqlsc.yml` with no `folder:` line still means `database`.

sqlsc never renames the folder of an existing repo. To do it by hand, move the
folder with git and name it in `sqlsc.yml`, in one commit:

```powershell
git mv database Sales
# in sqlsc.yml, set:   folder: Sales
git add sqlsc.yml
git commit -m "Rename the scripts folder to Sales"
sqlsc status          # should show what it showed before the rename
```

Everyone else pulls that commit before their next `sqlsc` command, and a build
or pipeline that names the old path needs the new one. This procedure follows
from how sqlsc reads the folder; it has not been tested against a live database,
so compare `sqlsc status` before and after.

## Commands

| Command | What it does |
| --- | --- |
| `sqlsc init` | Links the repo to a database by writing `sqlsc.yml`; `--schema NAME` and `--exclude-schema NAME` (each repeatable) write the schema filter (see *Schemas*); `--layout schema\|type` picks the file layout (see *Repo layout*; default: what the folder already holds, `schema` for an empty one); `--folder NAME` picks the scripts folder (default: the database's name for a new repo); `--sqlproj` also writes the SQL project (see *Compile check*); `--git-init` also runs `git init` in the folder when it is not inside a Git repository yet (no commit, no remote, no settings; with `--json` the answer then has `git_initialized`); `--locks-server HOST --locks-database NAME` also write a shared checkout database as a second target (see *A shared checkout database*), with `--locks-kind` (default `azure_sql`), `--locks-auth` and `--locks-name` (default `checkout-locks`) |
| `sqlsc sqlproj` | Writes a SQL project over the scripts folder so `dotnet build` compiles the repo (see *Compile check*); `--name`, `--force` |
| `sqlsc targets` | Lists the databases the repo can talk to |
| `sqlsc status` | Lists objects that are new, changed or deleted in the database compared with the repo, plus object files written but not committed yet (from `script`, `data add` or an applied edit), which side changed (see *Which side changed*) and who has each checked out (`mine` in `--json`); `--exit-code` exits 1 when anything differs, and 3 when the comparison was incomplete, whether or not anything differs (see *Drift and permissions*); in `--json`, `checkouts` says whether the checkouts could be read and, when not, why (see *A shared checkout database*) |
| `sqlsc diff [objects…]` | Shows the text differences, for everything or the objects named (`dbo.Customer`, `Customer`) |
| `sqlsc script [objects…]` | Writes new and changed objects into the repo and removes files for dropped ones; with no objects named, leaves a file when the sync record shows the repo side changed since the last sync (a hand edit, a teammate's file) and, while there is no sync record yet (a fresh clone), leaves every file that differs, each time saying why (name the object, or pass `--force`, to write it); `--dry-run` shows what it would do |
| `sqlsc commit [objects…] -m "…"` | Leaves differing files with no sync record alone unless you name the object or pass `--force`. Scripts eligible changes, then commits exactly those files (nothing else you have staged), plus object files that already match the database but are not committed yet (from `script`, `data add`, or an edit applied with `get-latest`) and `sqlsc.yml`, `.gitattributes`, `.gitignore` and the scripts folder's `.editorconfig` while they are new or changed; objects the repo changed since your last sync are left for `get-latest` unless `--force`; `--push` pushes the branch; `--prepared-by TEXT` (or an `<agent>:<person>` `--as` name) adds a `Prepared-by:` trailer naming the agent that prepared the change (see *Who prepared a change*). It fast-forwards the branch onto its upstream first and stops on a detached HEAD, a merge in progress, unresolved conflicts or a missing git identity (see *Working as a team*); `--no-pull` skips the pull |
| `sqlsc get-latest [objects…]` | Changes the database to match the repo, running any migration scripts it has not had yet; `--dry-run` prints the script, `--output FILE` saves it without running it, `--allow-drops` also drops objects and columns the repo no longer has, `--force` also overwrites objects changed in the database since your last sync |
| `sqlsc checkout objects… [-m note]` | Checks objects out to you; `--type view` checks out one you are about to create |
| `sqlsc checkin [objects…] [-m "…"]` | Commits your checked-out objects (all of them when none are named) and releases them, pulling first like `commit` (`--no-pull` skips that); `--no-commit` only releases them; a checkout an agent took for you gives the commit a `Prepared-by:` trailer |
| `sqlsc locks` | Lists who has what checked out; `--mine` for yours, `--all-repos` for every repo sharing the lock table |
| `sqlsc unlock objects…` | Releases checkouts without committing; someone else's need `--force` |
| `sqlsc guard install\|remove\|status` | The optional edit guard (see below) |
| `sqlsc data add tables…` | Starts keeping these tables' rows in the repo as static data |
| `sqlsc data remove tables…` | Stops keeping them (the rows stay in the database) |
| `sqlsc dependencies` | Writes the database's own dependency list to `Dependencies.json` for lineage tools (see *Lineage*); `commit` and `checkin` keep it current after that |
| `sqlsc deploy` | Releases a commit (`--ref`, default `HEAD`) to a database; `--output FILE` writes the script for review, `--confirm NAME` is needed for a protected target |
| `sqlsc history` | Lists the releases `deploy` has made to a database |
| `sqlsc migrations` | Lists the hand-written migration scripts and which a database has run (see *Migration scripts*); `migrations add NAME` starts a new one |
| `sqlsc sign-in` | Signs in to Azure for a target (`az login` for its tenant and for Azure SQL) and checks that a token can really be acquired; for when a command answers `sign_in_required`. Opens no database and writes nothing; `--timeout SECONDS` (default 300) is how long it waits for the prompt |

Global options: `--json` prints one JSON document (`{"ok": true, …}`, or
`{"ok": false, "error": {"kind", "message"}}` with exit code 2), `--config PATH`
uses a specific `sqlsc.yml`, and `-t/--target NAME` picks a target per command.
No command ever prompts.

When a database cannot be opened, the error's `kind` says why: `sign_in_required`
(Azure wants a fresh sign-in), `azure_cli_unavailable` (the Azure CLI is not
installed), `database_access_denied` (signed in, but the account cannot open the
database) or `connect` (anything else). Such an error also carries the `target`,
the Entra error `code` (for example `AADSTS70043`) when Azure gave one, and
`"action": "sign_in"` when signing in is what fixes it. `sqlsc sign-in` is the
command that does: it is the only one that ever opens a sign-in prompt, and it
reports `sign_in_cancelled` when the prompt was closed, interrupted or not
finished in time (`"code": "timeout"`). See *Signing in to Azure*.

You are your git `user.email` for checkouts. `--as NAME` (or the `SQLSC_USER`
environment variable) overrides it, for an agent or a shared machine.

## Targets

| Kind | Platform | What is scripted |
| --- | --- | --- |
| `sql_server` | SQL Server on-premises or in a VM | Schemas, tables (columns, keys, checks, foreign keys, indexes), views, functions, procedures, triggers |
| `azure_sql` | Azure SQL Database, including serverless | Same as SQL Server |
| `fabric_sql_database` | Fabric SQL database | Same as SQL Server |
| `fabric_warehouse` | Fabric Warehouse | Schemas, tables (keys as `NOT ENFORCED`), views, functions, procedures |
| `fabric_lakehouse` | Fabric Lakehouse SQL analytics endpoint | Schemas, views, functions, procedures (Delta tables are read-only) |
| `synapse_serverless` | Synapse serverless SQL pool | Schemas, views, functions, procedures |

`sqlsc.yml`:

```yaml
folder: Sales             # object scripts, relative to this file; init names it after the
                          # database, and without this line it is `database`
layout: schema            # schema (dbo/Tables/Customer.sql, what SSMS writes; init's default)
                          # or type (Tables/dbo.Customer.sql); see Repo layout
target: dev               # used when a command names none
targets:
  dev:
    kind: azure_sql
    server: myserver.database.windows.net
    database: Sales       # auth defaults to entra for every kind but sql_server
  local:
    kind: sql_server
    server: localhost,1433
    database: Sales
    auth: sql             # sql | windows | entra | entra-interactive
    user: sa
    password_env: SQLSC_PASSWORD   # the password is read from this variable, never stored
    trust_server_certificate: true # local dev only
  gold:
    kind: fabric_warehouse
    server: abc123.datawarehouse.fabric.microsoft.com  # the item's SQL connection string
    database: WH_Gold
```

Entra sign-in uses `azure-identity`: `az login`, a service principal in the
environment (`AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_CLIENT_SECRET`) or a
managed identity. Set `tenant_id` on a target to pin a tenant.

`auth: entra` (the Azure CLI's sign-in) is the default for Azure SQL, and the
one to use there; `sqlsc init` writes it into `sqlsc.yml` for a new Azure SQL,
Fabric or Synapse target. `auth: entra-interactive` makes the ODBC driver open its own
sign-in window instead, so it needs a person in front of that window: it works
from a terminal, and fails when sqlsc runs in the background (under the SSMS
add-in, in CI), where no window can appear. `user:` is optional for it (the
account the window offers, for example `ada@example.com`). When such a login
fails, the error says to use `auth: entra` and `sqlsc sign-in` instead.

When the repo (or a parent folder) has coop's `.coop/project.yml`, its
`sql_targets` entries are targets too, and its `default_environment` is the
default. An entry in `sqlsc.yml` with the same name is laid over the coop entry
field by field. A Fabric Warehouse, Lakehouse or SQL database entry with
`workspace_id` and `item_id` but no `server` (how coop names them) gets its SQL
host from the Fabric API, signed in the same way, with the contract's
`fabric.tenant_id`; a SQL database also gets its name on the server
(`<display name>-<item id>`), which is not its display name. Add `server:` (and,
for a SQL database, `database:`) in `sqlsc.yml` to skip the lookup. The Fabric system schemas
`queryinsights` and `_rsc` are never scripted.

## Changing an existing sqlsc.yml

Review a new target from the repo folder. Replace the placeholders first.

```powershell
sqlsc targets add extra --kind azure_sql --server "<server>.database.windows.net" --database "<database>"
sqlsc targets add extra --kind azure_sql --server "<server>.database.windows.net" --database "<database>" --write
```

The first command prints the insertion line and the exact YAML to add. With
`--json`, read `line`, `proposal` and `written`. Only the second command writes.
The default sign-in follows the kind, as in `init`. For `targets add`, supply
`--user` with `--auth sql` or `--auth entra-interactive`. Use `--auth entra`
for Azure CLI sign-in. Adding a target leaves the default target alone.

To use an existing table-capable target for team checkouts, review and then apply
the change to `locks.target`. Use an approved shared database everyone can reach.

```powershell
sqlsc locks set-target extra
sqlsc locks set-target extra --write
```

Neither command connects, creates a database or table, or commits. They refuse
duplicate target names and never replace a different checkout target. Repeating
the same checkout setting makes no change. There is no force option.

Use a UTF-8 file with a top-level `targets:` block and, if present, a simple
`locks:` block. An empty `targets:` uses two spaces. For flow mappings such as
`targets: {}`, anchors, aliases or uncertain indentation, review the refusal
and merge the proposed lines by hand. Invalid or unreadable files must be
fixed first. sqlsc preserves the existing bytes, including comments, quotes,
line endings and any UTF-8 BOM. It parses the result, checks that only the
requested settings changed, loads it as a configuration and replaces the file
atomically. Review again if someone edits the file in the meantime.

## Signing in to Azure

A target with `auth: entra` uses the sign-in the Azure CLI holds. Every command
takes a token from it in the background and never prompts, so a refresh in the
SSMS add-in, an agent's run and a CI job behave the same. When that sign-in has
expired (a Conditional Access sign-in frequency rule, a revoked session, MFA
that has to be answered again), the command stops with a `sign_in_required`
error instead of a generic connection failure, and nothing is changed.

Sign in again with:

```powershell
sqlsc sign-in --target dev
```

It runs `az login` for the target's `tenant_id` (when it has one) and for Azure
SQL, which opens the sign-in prompt: a browser, or the Windows account picker.
Then it takes a token exactly the way every other command does, and only that
counts as success. A cached account, or `az login` ending without an error, is
not enough. After it succeeds, run the command you wanted again.

- The token never leaves sqlsc. It is handed to the database driver and nowhere
  else: it is not printed, not logged, not returned in `--json`, not passed to
  the SSMS add-in and not written to `sqlsc.yml`. `sign-in --json` answers with
  the target, the tenant, `"verified": true` and when the token expires.
- `sign-in` opens no database and writes nothing in the repo. It never signs
  anyone out and never clears the Azure CLI's accounts.
- It waits 300 seconds for the prompt (`--timeout SECONDS` changes that). On a
  timeout or Ctrl-C (and on SIGTERM where the system has it) it ends `az`
  together with whatever `az` started, and leaves the Azure CLI's sign-ins as
  they were. The SSMS add-in's Cancel ends `sqlsc` and that `az` itself.
- The Azure CLI is looked for on `PATH` only, never in the current folder or
  the repo.
- It is for targets that sign in to Azure; for a target with `auth: sql` or
  `auth: windows` it stops with a `config` error.

What each error `kind` means when a database cannot be opened:

| `kind` | What happened | What to do |
| --- | --- | --- |
| `sign_in_required` | Azure wants a fresh interactive sign-in: the saved one expired or was revoked, MFA is needed, or nobody has signed in yet | `sqlsc sign-in --target NAME`, then run the command again |
| `sign_in_cancelled` | Only from `sqlsc sign-in`: the prompt was closed or declined, the command was interrupted, or it was not finished in time (`"code": "timeout"`) | Nothing was changed; run `sqlsc sign-in` again when you can finish it |
| `azure_cli_unavailable` | The Azure CLI (`az`), which holds the sign-in, is not installed or not on `PATH` | Install it (on Windows: `winget install --id Microsoft.AzureCLI -e`), open a new terminal, then `sqlsc sign-in` |
| `database_access_denied` | The sign-in worked, but the account cannot open the database (no access, or the wrong database name) | Ask the database's owner for access; signing in again does not help |
| `connect` | Anything else: the server does not answer, a firewall rule, a wrong password, or a sign-in that a policy blocks outright (a device that is not compliant, a tenant that was not found) | Read the message; it says what to check |

With `--json` the error carries the same facts for a program:
`{"ok": false, "error": {"kind": "sign_in_required", "message": …, "code": "AADSTS70043", "target": "dev", "action": "sign_in"}}`.
`code` is the Entra error code when Azure gave one, `target` the target's name,
and `action` is `sign_in` when signing in is what fixes it; a field that is not
known is left out. The message keeps what the Azure CLI said, with Microsoft's
trace and correlation ids for a support request, and never a token. The exit
code is 2, as for every problem the user has to fix.

`auth: entra` is the default for Azure SQL, Fabric and Synapse targets, and the
mode `sqlsc sign-in` is for. `auth: entra-interactive` leaves the sign-in to the
ODBC driver's own window, which the Azure CLI's sign-in does not feed and which
cannot open when sqlsc runs in the background (see *Targets*).

In the SSMS add-in a `sign_in_required` answer shows a **Sign in to Azure**
button that runs this command (see `ssms/README.md`).

## Schemas

By default sqlsc takes the whole database. Two optional lists in `sqlsc.yml`
narrow it:

```yaml
schemas: [sales, finance]     # only these schemas
exclude_schemas: [staging]    # never these; wins over schemas
```

Names match without regard to case. A schema left out is not scripted,
compared, applied or listed in `Dependencies.json`, by any command; files
already in the repo for it stay as they are and are never reported as deleted.
`sqlsc init --schema sales --exclude-schema staging` writes the same lists.

## Which side changed

An object that is in the repo but not in the database reads one way only:
"deleted". That is right when it was dropped from the database (commit should
remove its file) and wrong when a teammate committed a new object you have not
applied yet (commit would throw their work away). To tell them apart, sqlsc
remembers what the repo and each database last agreed on, per object, in
`.sqlsc/sync/<target>.json` next to `sqlsc.yml` (`init` adds `.sqlsc/` to
`.gitignore`; the record belongs to one working copy and one database, like
Redgate's working base). Every `status`, `script`, `commit` and `get-latest`
brings it up to date, so nothing has to be run to start it.

On a checkout sqlsc cannot write (a read-only CI workspace or container mount, a
`.sqlsc/` that belongs to another user), `status`, `diff`, `migrations`,
`script --dry-run` and `get-latest --dry-run` or `--output` answer as usual and add a
warning that the record could not be read or saved, or that `.sqlsc/` could not be
added to `.gitignore`; the exit code stays what the comparison gives. `script`,
`commit`, `checkin` and `get-latest` without those options still fail when the record
cannot be saved, sometimes after they have written an object file or updated the
database, so make `.sqlsc/` writable before running them.

`status` then shows a *Changed in* column: **Database** (commit it), **Repo**
(get it with `get-latest`) or **Both** (changed on both sides since the last
sync: `diff` it, then `commit --force` takes the database's version or
`get-latest --force` the repo's). An object dropped on one side and edited on
the other since the last sync is **Both** too, never a plain deletion. `commit`
leaves Repo and Both objects alone,
and `get-latest` leaves Database and Both objects alone, each saying why; in
`--json` they are listed under `held_back` and `kept`. An object never seen in
sync (a fresh clone, or a difference older than the record) has no side, and
both commands treat it the way they always did. A file you edited and applied
with `get-latest` (or wrote with `script`) already matches the database but is
not in git yet: its *Changed in* reads **File, not committed** (`"uncommitted":
true` in `--json`, origin still `database`), and `commit` takes it as it is.

## Working as a team

Several people (and coop) share one dev database and one repo; what keeps them
off each other's work:

- **Checkouts** (below) say who is editing what. `commit` leaves objects someone
  else has checked out to them, and coop checks out before it edits.
- **The sync record** (above) tells which side moved. `commit` never writes the
  database's text over a change the repo made since your last sync, and
  `get-latest` never writes the repo's text over a change the database made.
  An object that moved on both sides is held back by both until someone runs a
  `diff` and picks a side with `--force`.
- **Pull first.** `commit` and `checkin` fetch the branch's upstream and
  fast-forward onto it before they read anything, so a teammate's pushed commit
  is in your clone before yours is made: a file the pull just changed is held
  back for `get-latest` even in a fresh clone that has no sync record yet, and a
  later `--push` cannot be rejected as non-fast-forward. When the branch cannot
  fast-forward (you have commits of your own too, or a hand edit would be
  overwritten), the commit stops and says what to run; `--no-pull` commits
  anyway, and a rejected push then says to `git pull` and `git push`.
- **git states that would lose the commit stop it**: a detached HEAD, a merge,
  rebase or cherry-pick in progress, files still marked conflicted, or a repo
  where `user.name`/`user.email` are not set. `status` warns about them (and
  about a branch that is behind its upstream, as last fetched) under `warnings`
  and `git` in `--json`. A repo that sets only one of them in its own config
  commits with the machine's other one; `status`, `commit` and `checkin` say so
  (a warning, not a stop), naming the identity git will use.
- **A half-merged object file** (one that still has `<<<<<<<` / `>>>>>>>`
  conflict markers) is left out of every comparison, with a warning and under
  `conflicted` in `--json`: `get-latest` will not run the markers as SQL and
  `script`/`commit` will not overwrite the merge, and `checkin` keeps it checked
  out (listed under `held_back` with the reason, exit 1) instead of releasing an
  object it did not commit. Resolve it in git and run again.
- **A catalog read that came back incomplete** (the database answered the
  object list but not, say, its indexes, keys, constraints, defaults or schemas:
  a permission, a timeout, a dropped connection) leaves every object of that type
  out of the comparison on both sides, with a warning and under `unread` in
  `--json`. A table scripted without the index it has would otherwise be
  committed as if the index had been dropped, and a later `get-latest` on a
  healthy database would drop it. Fix the access and run again.
- **An object the database has but cannot give sqlsc** is held the same way:
  a view, procedure, function or trigger whose definition comes back empty
  (`WITH ENCRYPTION`, or a login without `VIEW DEFINITION` on it), and a
  tracked static-data table that is still there but whose rows cannot be read
  as static data (it lost its primary key, gained a `geometry` column, its
  key uses a computed or `timestamp` column, which static data does not hold, or it
  has an identity column outside its key, see *Static data*). Its
  file, HEAD and its sync record stay as they are, it is listed under `unread`,
  and it is compared again once it can be read. A dropped object or table is
  still a deletion; `sqlsc data remove` still stops tracking a table's rows.
- **A file name that does not fit.** SQL Server allows 128 characters for a
  schema and 128 for a name, and a file system allows 255 for a file name, so
  `script` and `commit` check every file name first and refuse with
  `"error": {"kind": "path"}` naming the objects, before writing anything,
  rather than failing half-way through with a raw file error. Name the other
  objects on the command line to leave those out.
- **`GO` inside a literal is text, not a batch break.** A line reading `GO`
  inside a string literal, a quoted name or a block comment stays in the
  statement; only a `GO` line in plain code splits a script into batches
  (`get-latest`, `deploy`, migrations alike).
- **Unknown checkouts stop a commit.** When the lock table cannot be read (the
  lock database is down, `SELECT` is denied, `locks: target:` names a target
  that does not exist or cannot hold the table), `status` warns and goes on,
  but `commit` refuses with `"error": {"kind": "locks"}` before writing
  anything: not knowing who has what checked out is not the same as nobody
  having anything checked out. `--force` commits without consulting checkouts. A
  database that simply has no lock table yet (nobody has checked anything out)
  reads as no checkouts, as before.
- **Only its own files.** `commit` stages and commits the object files it wrote
  (plus `sqlsc.yml`, `.gitattributes`, `.gitignore` and `Migrations/` scripts
  when they changed); anything else you have staged or edited stays as it was.
  Two sqlsc runs at once in one clone (the SSMS window and coop) wait for each
  other on git's `index.lock`.
- **Line endings never count**: `init` writes `*.sql text` so git stores LF and
  checks out the machine's style, comparisons ignore CR/LF, and an object file
  whose only change is its line-ending style is not reported as uncommitted. A
  byte-order mark (SSMS saves `.sql` files with one) is ignored on reading and kept
  when sqlsc rewrites a file that has it.
- **SSMS's own Git windows** (Git Changes, Manage Branches, Sync) work on the same
  files: a commit made there is an ordinary commit of the object files, and the sync
  record still tells which side moved. What it skips is sqlsc's checks (pull first,
  held-back objects, checkouts), so use **Commit** in the add-in window or `sqlsc
  commit` for object files and SSMS's windows for pull, push, history and branches.
  **Publish** from an SSMS project deploys straight to whatever database is picked,
  with no protected-target check and no `sqlsc.Deployment` row: keep it for a
  personal dev database and release with `deploy`.
- git is run without prompts (`GIT_TERMINAL_PROMPT=0`, no interactive
  credentials): a remote that needs a sign-in fails at once with the reason,
  instead of hanging the SSMS window.

## How get-latest changes a database

- Objects only in the repo are created; foreign keys are added after every new table exists.
- Views, functions, procedures and triggers that differ are changed with `ALTER`, so their permissions stay.
  New and changed ones run after the ones their text names by a two-part name (a view after the
  scalar function it calls), in the written script too; ones that still fail on a missing object
  are retried until they succeed, so file order never matters.
- Tables are altered, never rebuilt: columns are added, changed (`ALTER COLUMN`) or, with
  `--allow-drops`, dropped, and constraints and indexes are dropped and added by name. Rows are kept.
- On SQL Server, Azure SQL and Fabric SQL database, `--allow-drops` refuses to drop an object or
  column that a view, function, procedure or trigger still uses, naming them, unless the same update
  drops those too. Change or drop them first, or do it in a migration script.
- Changes `ALTER` cannot make safely (a new `IDENTITY`, a changed computed column, removing a
  constraint SQL Server named itself) are listed as held back, with the reason; everything else runs.
- On SQL Server, Azure SQL and Fabric SQL database the whole update is one transaction: if any
  statement fails, nothing changes. Fabric Warehouse and Lakehouse run the statements one by one.
- A module scripted with `QUOTED_IDENTIFIER` or `ANSI_NULLS` off turns the option back on after
  itself, so the objects after it are created with their own settings.
- Targets named `prod`, `production`, `prd` or `live`, or marked `protected: true`, are never
  changed by `get-latest`; `--output` still writes the script for review.
- Column order is not compared: `ALTER TABLE` can only add a column at the end, so a column placed
  mid-table in the repo lands last in the database and both sides still count as the same.

## Checkout and check-in

Checkouts are rows in a small table, `sqlsc.ObjectLock`, which the first
`sqlsc checkout` creates. By default it lives in the database being worked on,
which suits a team sharing one dev database. Teams where everyone has their own
dev database point every clone at one shared database instead:

```yaml
locks:
  target: shared   # any target in this file: Azure SQL, SQL Server or Fabric Warehouse
  repo: sales-db   # optional; locks are scoped by the git origin URL by default
```

Every clone has to arrive at the same scope, or teammates do not see each
other's checkouts. sqlsc reads the origin URL into one name whatever its
spelling: `https://`, `ssh://` and `git@host:` forms, a user or token, a port
and `.git` are dropped (`github.com/org/repo`); Azure DevOps SSH and old
`*.visualstudio.com` addresses become their `dev.azure.com/org/project/_git/repo`
name; a folder remote reads with forward slashes (`C:\dev\remote.git` and
`C:/dev/remote` are both `c:/dev/remote`). For any other mix of addresses,
set `locks: repo:`.

A Fabric Lakehouse or Synapse serverless pool cannot hold the table, so those
need `locks: target:`. The `sqlsc` schema is never scripted or compared.

### Fabric Warehouse checkouts

Upgrade all writers together, including add-ins that invoke sqlsc. Older
versions bypass the protection. The first checkout or release needs permission
to create and seed `sqlsc.LockGate`, even with an existing `sqlsc.ObjectLock`.
Everyone needs SELECT and UPDATE on the gate. Initialize it with one writer
before teammates resume work. If initialization was interrupted, have an
administrator pause all writers and check `SELECT TurnNumber FROM sqlsc.LockGate`.
Only if the table exists and is empty, run `INSERT INTO sqlsc.LockGate (TurnNumber) VALUES (0)`
once. Verify exactly one row (0 or 1) before retrying.

Warehouse uses [snapshot isolation](https://learn.microsoft.com/en-us/fabric/data-warehouse/transactions).
Two inserts can both succeed. Each checkout or release therefore updates the
same gate row inside its transaction. Overlapping changes may conflict even
across different repos. Check `sqlsc locks` and retry only the lock operation.
If check-in already committed, do not repeat it. Use `sqlsc unlock <object>`
only for committed objects you still hold. Duplicate checkouts block `commit`
(even with `--force`) and `checkin` before they write to Git. If
older clients left duplicate rows, agree on ownership and have an administrator
reconcile them before resuming; sqlsc refuses to guess which owner to keep.

### Upgrading the lock table

This section is about lock tables in SQL Server, Azure SQL and a Fabric SQL
database. A Fabric Warehouse has no `nvarchar` columns: its `varchar` is UTF-8
and stores such characters as they are, so a lock table there keeps `varchar`
and is never converted.

`SchemaName`, `ObjectName` and `LockedBy` are `nvarchar` (128, 128 and 256).
They used to be `varchar`, which stores characters in the database collation's
code page. Under a Latin1 collation a name such as `dbo.売上` was saved as
`dbo.??`: sqlsc could not release that lock, the edit guard compared the real
name with `??` and never fired, and two names of the same length became the
same row.

The first `sqlsc checkout` or `sqlsc guard install` after an upgrade runs
`ensure()`, which converts those columns once, in a transaction. Each column
that is still `varchar` becomes `nvarchar` of the same length and nullability.
A primary key, unique constraint, index or other constraint that covers one of
those columns is dropped and recreated around the change, and the edit guard
is rewritten so its `@owner` variable is `nvarchar`. User-created statistics
on those columns are dropped and recreated in that same transaction, because
SQL Server will not change the type while they exist. A second run does
nothing. ASCII rows are unchanged. A name already stored as `?` cannot be
recovered. The conversion needs `ALTER` permission on `sqlsc.ObjectLock`.
Without it the table is left as it is, sqlsc prints one warning (and, with
`--json`, puts that warning in `warnings`), and checkout, locks and unlock
keep working as they do today for names the old columns can store. The
warning is printed again on the next `ensure()` until someone with `ALTER`
rights runs it. If the columns do convert but this login cannot change the
guard trigger, or cannot see whether there is one, the trigger is left as it is
and a separate warning says so. An old trigger still stops the edit, but may show
`?` in the name of whoever holds the checkout until `sqlsc guard install` is run.

- `status` shows who has each changed object checked out.
- `commit` leaves objects someone else has checked out for them to check in
  (`--force` commits them anyway); `checkin` commits only your own. An object
  `checkin` cannot commit (the repo changed it too since your last sync, its
  file still has merge conflict markers, or the database did not give sqlsc its
  definition or rows) stays checked out, listed under
  `held_back`, and `checkin` exits 1; `--no-commit` releases without committing.
  If ownership changes before release, `checkin` leaves the new owner's checkout
  alone and exits 1. JSON lists those locks in `refused` alongside any successful
  `released` objects and the commit SHA, if any. Do not repeat a completed commit.
- If a fast-forward changes the working database, checkout database or effective
  `locks.repo`, or the new settings cannot be verified, `commit` (even `--force`)
  and `checkin` stop. The pull remains in place. No checkout is released. Review
  both configurations and confirm ownership with `sqlsc locks` before retrying.
- Checking out the same object twice is fine; checking out someone else's fails
  with their name, when they took it and their note, and exits 1.
- An agent working for you checks out as `<agent>:<you>` (coop-agent uses
  `--as coop-agent:ada@example.com`). Those checkouts are yours as well: `status`
  shows them as *you (coop-agent)*, and your `checkin` commits and releases them,
  so you review the agent's change and check it in. The agent cannot take yours.

Checking out an object is optional. Commit still needs to check whether
someone else has it checked out. A reachable database with no lock table yet
counts as having no checkouts. The usual protections against writing over
changes since the last sync still apply (see *Which side changed*).

### A shared checkout database

A Fabric Lakehouse SQL endpoint and a Synapse serverless SQL pool cannot
hold the checkout table. Add a second target to `sqlsc.yml` and point
`locks.target` at it. For example, this repo compares a Synapse database
with the scripts and keeps checkouts in Azure SQL.

```yaml
target: dev
targets:
  dev:
    kind: synapse_serverless
    server: <workspace>-ondemand.sql.azuresynapse.net
    database: <database>
    auth: entra
  checkout-locks:
    kind: azure_sql
    server: <server>.database.windows.net
    database: <checkout database>
    auth: entra
locks:
  target: checkout-locks
```

The checkout database can be an Azure SQL database, a SQL Server database, a
Fabric SQL database or a Fabric Warehouse. Scripting and comparison still use
the working target (`dev` above).

- **Everyone uses the same database and repo scope.** Commit `sqlsc.yml` so
  every clone uses the same checkout server and database. By default sqlsc
  uses the normalized Git origin URL as the scope. Without an origin it uses
  the repo folder's name. Set `repo: <shared-scope>` under `locks:` if those
  defaults differ between teammates.
- **The first `sqlsc checkout` creates the table.** Nothing is created before
  that, and not by `init` or `status`. Whoever runs it first needs the right to
  create a schema and a table there (`sqlsc.ObjectLock`); after that, everyone
  needs to read and write that table.
- **Without one, `status` works and `commit` stops.** `sqlsc status` (and
  Refresh in the SSMS add-in) compare as usual, with a warning that the
  checkouts could not be read. `sqlsc commit` then stops with "Not committed:
  Checkouts could not be read", because it cannot know whether a teammate has
  an object checked out.
- **Fix the configuration or restore access before committing.** Avoid using
  `commit --force` as a workaround. It skips the ownership check and can
  commit objects a teammate has checked out.

If the working target cannot hold the table and you omit the checkout
database, `sqlsc init` still succeeds and writes a valid `sqlsc.yml`. It
prints a warning or includes it in the JSON `warnings` list. To write the
second target and the `locks:` settings during setup, run the following
command with your server and database names.

```powershell
sqlsc init --target dev --kind synapse_serverless --server "<workspace>-ondemand.sql.azuresynapse.net" --database "<database>" --locks-server "<server>.database.windows.net" --locks-database "<checkout database>"
```

Supply both `--locks-server` and `--locks-database`. The checkout target needs
a distinct name (`--locks-name`, default `checkout-locks`) and a kind that holds
tables (`--locks-kind`, default `azure_sql`). `init` puts a target name that YAML
would read as something else (`2026`, `on`, `null`) in quotes. Do the same when you
edit the file by hand: sqlsc stops with a configuration error on such a name without
quotes. `--locks-auth` defaults to
`windows` for SQL Server and `entra` for the other supported kinds. SQL
authentication needs a `user` in the checkout target, which these flags cannot
set. Configure that target in `sqlsc.yml` if it needs SQL authentication.
`init` connects to neither database. With a checkout target configured,
`sqlsc --json init` includes its name in `locks_target`.

In SSMS, use **Repo settings...** in the open repo to see the checkout
database and the result of the last Refresh. If no shared host is set,
choose **Set checkout database...**. Enter the approved shared server and
database, check the kind and choose a new target name. The defaults are
Azure SQL and `checkout-locks`. Review both the new target and `locks.target`
before choosing **Add to sqlsc.yml**. The two edits run in order. If the
second fails, the target remains and the dialog tells you to check
`locks.target`. To change a host already set, edit `sqlsc.yml` by hand.
The same optional checkout fields are available during Initialize.

On **Refresh**, the SSMS add-in shows checkout problems alongside the
comparison. **Copy example** copies placeholder YAML for a missing setup.
Merge the new entry into the existing `targets:` block, set `locks.target`
and fill in the placeholders. Copying the example leaves the file alone. If Azure
requests a fresh sign-in for the checkout target, **Sign in to Azure** retries
Refresh once after verification. If the database denies access, the banner
shows the error without a sign-in button.

`sqlsc --json status` includes a `checkouts` object like this one.

```json
{"checkouts": {"state": "not_configured", "lock_target": null, "message": "…", "configured": false}}
```

| `state` | Meaning |
| --- | --- |
| `ok` | The checkouts were read (a table that does not exist yet reads as none) |
| `not_configured` | There is nowhere to keep them: the working target cannot hold the table and `locks: target:` is missing, or names a target that does not exist or cannot hold it either |
| `unreachable` | The checkout database could not be connected to or read |
| `access_denied` | It answered, and refused the sign-in or the read |
| `sign_in_required` | Azure wants a fresh sign-in for it; `sqlsc sign-in --target <lock_target>` |

`lock_target` names the configured target or the working target if it can
hold the table. It is `null` when neither is available. `configured` says
whether `locks.target` was set explicitly. When the host is known, `kind`,
`server` and `database` identify it. `message` gives the
sanitized reason for a failure and is `null` on success. `code` appears when
Azure supplies an Entra error code. The existing `warnings` list still carries
the text warning. Use `checkouts.state` to decide what action to offer.

### Who prepared a change

A commit is authored by the person whose git identity made it, since they reviewed
it. When an agent prepared the change, the commit says so in a git trailer, its last
paragraph:

```
Change dbo.vSales to read the new column

Prepared-by: coop-agent 0.38.6
```

`commit` and `checkin` add it when `--prepared-by TEXT` (or `SQLSC_PREPARED_BY`)
names the agent, when the `--as` name has the `<agent>:<person>` form
(`coop-agent:ada@example.com` gives `Prepared-by: coop-agent`), and, for `checkin`,
when any object checked in was checked out by an agent for you. A person's own
commit carries no trailer. `git log --format='%h %an %s%n%(trailers:key=Prepared-by)'`
is then the change log of who did what, person and agent both, and
`git log --grep='^Prepared-by:'` lists what an agent prepared. The trailer is a
commit's, never a comment in the object: the scripts stay exactly what the database
holds.

**The edit guard** (`sqlsc guard install`) goes further on SQL Server, Azure SQL
and Fabric SQL database: a database-level DDL trigger rolls back an `ALTER`,
`DROP`, `sp_rename` or index change to an object that a different login has
checked out, and says who has it. For `sp_rename` it covers renames of tables,
views, procedures, functions, columns, indexes and statistics. It does not cover
table constraints: another login can still rename a primary key, foreign key,
check, default or unique constraint of a checked-out table with `sp_rename`. A
guard installed by an earlier sqlsc does not see `sp_rename`; run
`sqlsc guard install` again to bring it up to date. It reads
the lock table in the same database, so it only works
when locks are not kept elsewhere, and it tells people apart by database login:
two people sharing one SQL login are the same person to it. An agent signed in as you (coop-agent with your `az login`) is you to it too. Remove it with
`sqlsc guard remove`. Note that `get-latest` run by someone else is stopped by
it too, and rolled back as a whole.

## Static data

Lookup tables (statuses, countries, settings) often need their rows in source
control as well as their structure. `sqlsc data add sales.Status` writes
`Data/sales.Status.sql`; the file being there is what tracks the table, and
`sqlsc data remove` deletes it. From then on the rows are one more object:
`status` and `diff` show changed rows, `commit` writes them, and `get-latest` and
`deploy` apply them.

The file is a single `MERGE` that makes the table hold exactly its rows: missing
rows are inserted, differing ones updated, extra ones deleted, matched on the
primary key (or the first unique constraint; a table with neither cannot be
tracked). Identity values are kept with `IDENTITY_INSERT`, and an identity column
has to be part of that key (see below). Values are written so
that the same rows always give the same file: dates in ISO 8601, floats with all
17 digits, line breaks inside a value as `NCHAR(13)`/`NCHAR(10)` (`CHAR(13)`/
`CHAR(10)` in a `varchar` or `char` column; a file written with `NCHAR` there
by v1.0.21 or earlier still compares as unchanged). Comparisons
are case-sensitive, so `'Ok'` changed to `'OK'` is a change. Computed and
`rowversion` columns are left out, and `geography`, `geometry` and `sql_variant`
columns cannot be tracked. Static data suits small tables; `sqlsc` warns above
1,000 rows. When one tracked table refers to another, `get-latest` retries the
`MERGE` until the order works out, inside the same transaction.

**An identity column outside the key cannot be tracked**, for example `Code int
PRIMARY KEY` next to `Id int IDENTITY`. SQL Server can insert an identity value but
never update one, so a row that matches on `Code` would keep its own `Id`, and the
table would not hold exactly the file's rows. sqlsc does not delete and insert the row
again instead, because foreign keys and other references may use its `Id`.

- `sqlsc data add` refuses such a table and writes nothing.
- A table that is already tracked is held, with a warning: `script`, `commit`,
  `get-latest` and `deploy` leave its file and its rows as they are, even where the
  values agree today.
- A data file an earlier version wrote for such a table is also held back
  (`held_back` in `--json`) when the database's own table is fine or does not exist
  yet, so a new database gets the table without those rows.

To keep the rows in source control, write a migration script that makes the identity
column the primary key (a `UNIQUE` constraint can keep `Code` unique) or replaces it
with a plain column, then script the table's data again. On each database the rows
follow on the run after the one that changes the key. Otherwise `sqlsc data remove`
stops tracking them.

## Releasing to test and prod

`sqlsc deploy` is `get-latest` for a release: it compares a database with a
commit of the repo rather than your working folder, so only what has been
committed (and tagged, if you release by tag) goes out.

```powershell
sqlsc deploy -t test --ref v1.4                     # straight to test
sqlsc deploy -t prod --ref v1.4 -o release-v1.4.sql # the script, for review
sqlsc deploy -t prod --ref v1.4 --confirm prod      # run it
sqlsc history -t prod                               # what has been released there
```

The script says which commit it releases and when it was written, against the
database as it was at that moment, so write it again if the database changes
before it runs. Protected targets (named `prod`, `production`, `prd` or `live`,
or `protected: true`) need `--confirm` with the target's name. Every release, run
by `sqlsc` or by hand from the script in SSMS or sqlcmd, ends by adding a row to
`sqlsc.Deployment` (even one with nothing left to change, so the history says
what was released) with the commit, the ref, who prepared it and the login that
ran it; `sqlsc history` reads that table. On transactional targets that row is
part of the release's transaction: a release that cannot be recorded is rolled
back. Drops still need `--allow-drops`, and
changes `ALTER` cannot make safely are still held back with the reason.

## Compile check

`sqlsc sqlproj` (or `sqlsc init --sqlproj`) writes `<folder>/<database>.sqlproj`, an
SDK-style SQL project (`Microsoft.Build.Sql`) over the scripts folder: every object
file is in it, the files directly in `Data/` and `Migrations/` are not (a schema named
Data or Migrations keeps its objects; a project written before that fix drops them, so
rewrite it with `sqlsc sqlproj --force`), and the target platform follows
the target's kind (SQL Server, Azure SQL and Fabric SQL database, Fabric Warehouse,
or the serverless endpoint for a Lakehouse and Synapse). Then

```powershell
dotnet build database
```

compiles the repo into a dacpac and fails on bad syntax or a reference to an object
that is not there, before anything touches a database. Nobody publishes the dacpac:
`get-latest` and `deploy` stay the way changes reach a database, and the build is
the check in front of them. It needs the .NET SDK (`winget install Microsoft.DotNet.SDK.8`;
SSMS's own build uses .NET 10) and restores the SDK package from NuGet on the first build.
`bin/`, `obj/` and `.vs/` (where SSMS and Visual Studio keep their state once
they open the project) are added to `.gitignore`, and the scripts folder gets the
`.editorconfig` `init` writes if it has none; the project file is committed and is yours
to edit (sqlsc never rewrites it unless `--force`). The project pins Microsoft.Build.Sql
2.3.0, so SSMS 22's Database DevOps workload (which needs 2.1.0 or newer) and Visual
Studio open it as a database project, and a project SSMS created is left as it is. Ready-made pipelines: [docs/ci/github-build.yml](docs/ci/github-build.yml)
and [docs/ci/azure-pipelines-build.yml](docs/ci/azure-pipelines-build.yml) build it on
every pull request. A Fabric Warehouse script the build rejects but the Warehouse
accepts is a DacFx gap: suppress that warning in the project rather than change the
script.

## Drift and permissions

A change made straight in a database that nobody commits is overwritten by the next
`get-latest` or `deploy` of the repo, with no conflict to warn anyone. sqlsc shows
such a change as *Database* in `status`, holds it back from `get-latest`, and
`sqlsc status --exit-code` reports it from a pipeline
([docs/ci/github-drift.yml](docs/ci/github-drift.yml) runs it nightly against one
target, read only, and fails when anything differs); the edit guard stops a live
edit of a checked-out object where the platform has DDL triggers.

`status` calls the two a match only when it compared everything in scope. What it
had to leave out is listed in `--json` under `completeness`, as
`{"complete": false, "reasons": [...]}` with one reason for each gap, whatever
`changes` holds. A reason's `kind` is `catalog_facet_unread` (a catalog read failed,
so a whole object `type` is out; `facet` names the read, such as `keys` or `indexes`,
and `paths` are the type's held files, possibly none; two reads that fail for one
type are two reasons with the same `type` and `paths`),
`object_unread` (the database lists the object but did not give it; `tracked` says
whether the repo has a file for it), `merge_conflict` (the object's file has conflict
markers, or git still lists it as unmerged with no markers in it, as after a file
changed on one side of a merge and deleted on the other; a script under `Migrations/` counts
the same way, with `type` `migration`) or `migration_history_unknown` (the repo has migration scripts and
`sqlsc.Migration` could not be read); each has a `detail` for a person. The text
summary then says the comparison is incomplete instead of reporting a match, and
still lists the differences it did find. With `--exit-code`, an incomplete
comparison exits 3 whether or not it found differences, and exit 1 is kept for
differences from a complete one: a drift job never passes on a comparison that was
not made, and never takes the differences listed for all of them. A migration script
known to be pending counts as a difference, and exits 3 the same way next to a gap.
Without `--exit-code` the exit code stays 0. A schema that `sqlsc.yml` leaves out
and an object type the platform cannot hold are out of scope, not gaps, and neither
is a failed catalog read that concerns only those: a table read that fails while
every table is in a left-out schema, with no table file in scope held for it, or
any read that fails while every name under `schemas` is also under `exclude_schemas`,
which leaves no schema in scope at all.

None of that replaces permissions. The arrangement that works:

| Database | Who can change objects | How changes arrive |
| --- | --- | --- |
| dev | developers (SSMS, coop with approval) | edit live, then `commit`; teammates `get-latest` |
| test | the deployment identity only | `sqlsc deploy -t test` |
| prod | the deployment identity, plus a break-glass login whose use is logged | `sqlsc deploy -t prod --confirm prod`, or the `--output` script run by a person |

With that in place a drift report on test or prod is a security event, and on dev
it is a reminder to commit.

## Migration scripts

Most changes need no script: `get-latest` and `deploy` work them out from the
object files. A few cannot be worked out, or move data as well as structure:
splitting a column, backfilling a new `NOT NULL` column, renaming a table
without losing its rows (the things `get-latest` lists as held back). Those go
in `Migrations/` next to the object folders, one file each, named so they sort
in the order they should run:

```powershell
sqlsc migrations add backfill-region          # Sales/Migrations/20261020103000_backfill-region.sql
sqlsc migrations add widen-code --before      # the same, run before the structural changes
sqlsc migrations -t test                      # which scripts test has run, which are pending
```

Every whole update (`get-latest` or `deploy` with no object names) runs the
scripts the database has not had yet, in file-name order, and records each in
`sqlsc.Migration` so it never runs twice there; `status` counts the pending
ones. A script runs after the structural changes by default, where it can rely
on the new columns and tables. One whose first line is `-- sqlsc: before` runs
before them, for work the structural change depends on (filling a column before
it becomes `NOT NULL`); sqlsc reads the database again after the before scripts,
so the structural changes build on what they did. A review script written with
`--output` cannot do that, so it says so when before scripts are pending. On
transactional targets the after scripts share the update's transaction; each
before script is its own. `commit` takes new and edited scripts along with the
objects. A script that is edited after a database has run it does not run
there again; `sqlsc migrations` marks it *edited*, so put the further change
in a new script. A file name (without `.sql`) is at most 200 characters, what
`sqlsc.Migration` records: `migrations add` keeps within it, and a whole update
stops before running anything when a longer one is pending, naming the file to
rename. When `sqlsc.Migration` exists but cannot be read (no SELECT
permission, a dropped connection), a whole update stops before changing
anything, since it cannot tell which scripts already ran; `status` reports
`history_unknown` and `sqlsc migrations` marks the scripts *unknown*.

Renames are a migration too. Without one, renaming `dbo.Customer` to
`dbo.Client` reads as a new table and a deleted one, and `get-latest` would
create an empty `Client` (and drop `Customer` only with `--allow-drops`, rows
and all). Instead, rename the file as well as the table, and add a *before*
script that renames whichever name a database still has:

```sql
-- sqlsc: before
IF OBJECT_ID('dbo.Customer') IS NOT NULL AND OBJECT_ID('dbo.Client') IS NULL
    EXEC sp_rename 'dbo.Customer', 'Client';
```

The script runs first, the database is read again, and the compare then sees
`Client` on both sides with its rows intact. The same shape works for a column
(`sp_rename 'dbo.Client.Name', 'FullName', 'COLUMN'`).

## Repo layout

Two layouts, one per repo. `type` is the older shape, the one Redgate SQL Source
Control uses (sqlsc's default before 1.0.16):

```
Sales/
  Migrations/20261020103000_backfill-region.sql
  Security/Schemas/sales.sql
  Tables/sales.Customer.sql
  Views/sales.vCustomerTotals.sql
  Functions/dbo.fn_Double.sql
  Stored Procedures/sales.usp_GetCustomer.sql
  Triggers/sales.trCustomer_Touch.sql
  Data/sales.Status.sql
  Dependencies.json        (optional, see Lineage)
```

`schema` is the shape SSMS's **Create Project from Database** (the Database DevOps
workload, SSMS 22.6 and later), SqlPackage's `ExtractTarget=SchemaObjectType` and
Visual Studio database projects write (checked against SSMS 22, DacFx 170), so a
repo one of them started works as it is:

```
Sales/
  Migrations/20261020103000_backfill-region.sql
  Security/sales.sql
  sales/Tables/Customer.sql          (its DML triggers follow the table, after GO)
  sales/Views/vCustomerTotals.sql
  dbo/Functions/fn_Double.sql
  sales/StoredProcedures/usp_GetCustomer.sql
  Data/sales.Status.sql
  Sales.sqlproj            (SSMS's, or from sqlsc sqlproj)
```

A DML trigger has no file of its own in this layout: like DacFx, sqlsc keeps it as the
last batches of its table's file, and `status` shows the table's path for it. Dropping
the trigger takes its batches out; dropping the table takes the file. `DatabaseTriggers/`
and `UserDefinedTypes/` hold objects sqlsc does not script and are left alone.

`schema` is the default for a new repo: `sqlsc init` writes `layout: schema` into
`sqlsc.yml` when the scripts folder is empty, so a repo sqlsc starts and one SSMS
starts have the same shape; `sqlsc init --layout type` picks the other. A folder
that already holds object files keeps their layout, whichever was asked for (`init`
writes the key it found, and refuses `--layout` for the other one). With no key at all
(a `sqlsc.yml` from before 1.0.16), the files decide: a folder that holds
`dbo/Tables/Customer.sql` reads as `schema`, one with `Tables/dbo.Customer.sql` as
`type`, an empty one as `type`. `status` reports the layout in use. Files in the other layout are never
read: `status` warns about them, and `script`, `commit`, `checkin`, `get-latest`
and `deploy` stop with `"error": {"kind": "layout"}` before writing anything,
because an object only such a file holds would otherwise count as missing from the
repo (scripted a second time, or dropped by a release). Keep one layout per repo.
`Data/` and `Migrations/` are sqlsc's own and look the same in both; a schema named
`Data`, `Security`, `Tables` or `bin` has its own folder beside them (`Data/Tables/T.sql`
is table `[Data].[T]`, `Data/dbo.T.sql` static data: the whole path tells them apart).
A procedures folder spelled `Stored Procedures` (Visual Studio's import, and sqlsc
1.0.9) and a `Triggers/` folder (sqlsc 1.0.9) are read as well; a trigger written
again moves into its table's file, and the commit that moves it removes the old file.
Because a table and its triggers share one file, `commit` and `checkin` find each
object's change by reading the file object by object, and leave an object alone
(named in `held_back`) when its file also carries an uncommitted change to an object
you did not name: name both, or put the other edit back first.

Tables are scripted the way SSMS 22's DacFx writes them (1.0.11): **Create Project
from Database** and Schema Compare's **Update** into the project write the same file
sqlsc writes, byte for byte apart from line endings (`.gitattributes` settles those),
so neither rewrites the other's files. A table file is read whatever wrote it: DacFx,
sqlsc before 1.0.11 (constraints as `ALTER TABLE` statements after the table), or a
person, and two files that describe the same table compare as the same. A table
change made in SSMS and saved into the repo is applied by `get-latest` like any
other. What sqlsc does not script is not read either: a table file with index
options, a filegroup, `ROWGUIDCOL` or `SPARSE` shows as changed and `get-latest`
holds it back, naming what it could not read. Extended properties
(`sp_addextendedproperty`, MS_Description) are not tracked: they never count as a
change, are not applied, and stay in the file when sqlsc rewrites the table. DacFx
does not script whether a constraint is trusted, so a constraint added `WITH NOCHECK`
reads as an ordinary one; a disabled one keeps its `NOCHECK CONSTRAINT` line. On a
Fabric Warehouse, whose keys take only `ALTER TABLE ... NOT ENFORCED`, tables keep
sqlsc's own shape.

Scripts are deterministic: the same object always produces the same bytes, tables
follow DacFx (every name bracketed, types upper case, columns aligned), and
constraint names SQL Server generated itself (`PK__Tag__3214EC07…`) are left out
because they differ in every database. Views, procedures, functions
and triggers are stored exactly as written, with line endings and trailing
spaces normalized outside string literals and quoted names. Inside a literal
every space and line break is the value: it is kept, and a change there is a
change (only a literal's line-break style, CR LF or LF, does not count, since
Git's `text` attribute rewrites it on checkout).

A view, procedure, function or trigger renamed with `sp_rename` (or moved with
`ALTER SCHEMA ... TRANSFER`) keeps its old name in its stored `CREATE`. Its
script takes the current name, so running the file re-creates the object it now
is, and the read warns about it until the object is altered from that script.
`get-latest` and `deploy` hold back (as a manual step) any file whose `CREATE`
names another object than its file, such as one scripted before 1.0.4.

## Lineage

The repo is enough for coop-data-doc to map lineage: point its `sql` repo at
the scripts folder and it reads the views, procedures, functions and triggers
(`Data/`, `Migrations/` and `Security/` hold no lineage; exclude them). Its
parse can still miss a reference, for example in a statement it cannot read or
a call to a scalar function.

`sqlsc dependencies` writes `Dependencies.json` next to the object folders:
what each view, procedure, function and trigger references, as the database
records it in `sys.sql_expression_dependencies`. Commit it once, and every
`commit` and `checkin` refreshes it with the objects it describes. Name the file
in coop-data-doc's `catalog_dependencies` setting and it warns about each
reference its parse did not find. The list says that an object references
another, not whether it reads or writes it, so it checks lineage rather than
adding to it. Neither side sees inside dynamic SQL. SQL Server, Azure SQL and Fabric SQL database have the view;
on a target without it the command says so and commit leaves the file alone.

## Use from coop-agent

See [docs/coop-agent.md](docs/coop-agent.md).

## Develop

Releasing the package: bump `__version__` in `src/coop_sqlsc/__init__.py` (the one
place the version is written), merge, then push the matching `vX.Y.Z` tag or run
the Release workflow by hand with that tag. `.github/workflows/release.yml` checks
the tag against `__version__`, builds the wheel and the SSMS add-in, attaches both
to a GitHub Release, then prints the coop-website sync command to run by hand
(`bash scripts/sync-release.sh coop-sql-source-control X.Y.Z` in a site clone): the
site's reusable sync workflow lives in a private repository, which a public
repository like this one cannot call. Releases happen only when Aaron asks for one
and names the version.

```bash
pip install -e ".[dev]" ruff
ruff check src tests && ruff format --check src tests
pytest                                    # unit tests
docker run -d -e ACCEPT_EULA=Y -e 'MSSQL_SA_PASSWORD=Sqlsc_Dev_Pw1!' -p 1433:1433 mcr.microsoft.com/mssql/server:2022-latest
SQLSC_TEST_SERVER=localhost,1433 SQLSC_PASSWORD='Sqlsc_Dev_Pw1!' pytest   # plus the live tests
```

On Windows without Docker, SQL Server Express LocalDB works too. It accepts SQL
logins, so give its `sa` a password once, from a Windows-authenticated
connection (SSMS, or sqlcmd if you have it):

```sql
ALTER LOGIN sa WITH PASSWORD = '<a password>', CHECK_POLICY = OFF; ALTER LOGIN sa ENABLE;
```

```powershell
$env:SQLSC_TEST_SERVER = '(localdb)\MSSQLLocalDB'; $env:SQLSC_PASSWORD = '<that password>'
pytest -m integration
```

The live tests build a sample database, script it, rebuild a second database
from the files with `get-latest` and check that it scripts back identically, then
exercise table alters with data in place, held-back drops, rollback on failure,
protected targets, `commit`, checkouts between two users, a separate lock
database, the edit guard against a second login, static data across every
column type, and releases by tag to a protected target.

## Roadmap

1. **Script and diff**: `init`, `targets`, `status`, `diff`, `script`.
2. **Commit and get latest**: `commit` scripts and commits in one step; `get-latest` applies repo changes to a dev database.
3. **Checkout and check-in**: a shared lock table, `checkout`, `checkin`, `locks`, `unlock`, and an optional edit guard on SQL Server and Azure SQL.
4. **Deploy and static data**: `deploy` and `history` for test and prod releases, lookup-table rows as `MERGE` scripts.
5. **SSMS add-in**: a window in SSMS 21/22 over the same CLI; see [ssms/README.md](ssms/README.md).
6. **Migration scripts**: hand-written, run-once scripts around the structural changes.
7. **Compile check and the agent's mark** (1.0.8): a SQL project for `dotnet build`, `Prepared-by:` trailers, the drift pipeline.
8. **Living with SSMS's Database DevOps** (1.0.9 to 1.0.12): the `schema` layout SSMS and SqlPackage write (triggers in the table's file, `StoredProcedures`), a project SSMS opens, BOMs kept, and table files in DacFx's own shape, written and read; the SQL project keeps a schema named Data or Migrations in the build. Since 1.0.16 `init` gives a new repo that layout by default.

Design notes: [SQL Source Control design proposal](https://claude.ai/code/artifact/b6a4d639-6a01-40a7-a64f-cb97231ce159).
