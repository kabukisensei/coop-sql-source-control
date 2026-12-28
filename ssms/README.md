# SSMS add-in

A window in SQL Server Management Studio over the same `sqlsc` command line:
**Tools > SQL Source Control**. It does nothing the CLI cannot; every button
runs one `sqlsc --json` command and shows the answer, so the add-in, the CLI,
coop-agent and CI always agree.

- **Repo / Database**: open a repo's `sqlsc.yml` and pick one of its targets. The
  open dialog starts at the `sqlsc.yml` above the project SSMS has open (the SQL
  project sits in the scripts folder, one level down), else at the repo opened last.
  The add-in remembers recent repos and the target last used with each
  (`%APPDATA%\coop-sqlsc\ssms.json`); a remembered repo whose `sqlsc.yml` is
  gone leaves the list. The line under the status says which `sqlsc` the
  window runs, its version and where it came from (coop's install in
  `%USERPROFILE%\.local\bin` first, then `PATH`, then one chosen with **Find
  sqlsc…**, which is forgotten once its file is gone), and warns when the
  add-in and `sqlsc` are not the same `major.minor`.
- **Changes**: what differs between the database and the repo, which side
  changed (*Changed in*: Database, Repo or Both, or *File, not committed* for a
  file the database already matches that git has not got yet; see the main
  README) and who
  has each object checked out (*you* for your own). Select rows, then
  **Commit** (with the message below), **Get latest…** (shows the script, then
  asks before running it), **Diff** (or double-click a row), **Check out**
  (with an optional note for the team), **Check in**, or **Track rows…** to
  keep a selected lookup table's rows in the repo as static data. With nothing
  selected, Commit and Get latest act on everything, after asking. Commit's
  question counts only the rows sqlsc will commit and names the rest (checked
  out by someone else, or changed in the repo, which Get latest applies); when
  nothing in the list can be committed it says so instead of asking. Commit
  pulls the branch's upstream first and reports what it held back because the
  repo moved, and Get latest what it kept because the database did (see
  *Working as a team* in the main README for every rule). When the repo has migration scripts the
  database has not run, the status line says so and Get latest's question
  names them. When sqlsc could not compare everything (an object type it could
  not read, a file with merge conflict markers, a migration history it could
  not read), the status line says the comparison is incomplete instead of that
  the repo matches, and Output lists why. When Get latest fails, the status line says what that left on the
  database: everything rolled back, or what stays applied (the steps a target
  without transactions ran before the failure, "before" migration scripts that
  committed ahead of it) and what was not applied; when sqlsc gave no answer
  (cancelled, stopped), it says the outcome is not known and to Refresh first.
  Check out and Check in are optional: a team can work with Commit and Get
  latest alone (see *Checkout and check-in* in the main README).
- **Checkouts**: everything checked out in this repo. **Check in** commits and
  releases, **Undo checkout** releases without committing, and **Release…**
  takes someone else's checkout away (`sqlsc unlock --force`).
- **Output**: diffs, the get-latest script, and connection errors.
- **Initialize SQL Source Control…**: a button shown while no repo is open. It
  sets a folder up for a database (`sqlsc init`). On SSMS 22 the same dialog
  opens from a database's right-click menu in Object Explorer. See *Setting up
  a new database* below.
- **Sign in to Azure**: a button that appears under the status line when sqlsc
  answers that Azure needs a fresh sign-in for the database (an expired sign-in,
  MFA). The status line names the target and the Entra error code. Clicking it
  runs `sqlsc sign-in` for that target; nothing is signed in before the click.
  See *Signing in to Azure* below.

## Setting up a new database

**Initialize SQL Source Control…** links a local folder to a database, which is
what `sqlsc init` does from a terminal. There are two ways in:

- Right-click a database in Object Explorer and choose **Initialize SQL Source
  Control...** (SSMS 22 only; see *The right-click entry* below).
- The **Initialize SQL Source Control…** button in the window, shown while no
  repo is open.

Both open the same dialog. It asks for:

- **Server** and **Database**: filled in and read-only when you came from Object
  Explorer, typed in when you came from the button.
- **Target name**: what `sqlsc.yml` calls this database (`dev` unless you change
  it). It starts with a letter and holds letters, digits, dots, dashes and
  underscores.
- **Kind**: always shown, to be checked. A server whose name ends
  `.database.windows.net` is preselected as Azure SQL Database, with the note
  "Detected from the server name". No other kind is guessed: for SQL Server,
  Fabric and Synapse you choose it.
- **Repo folder**: chosen with **Browse…**, which starts in the folder of the
  open solution, else beside the repo opened last.
- **Create a Git repo here**: offered only when the folder is not inside a Git
  repository. It adds `--git-init` (`git init`, with no commit and no remote).
- **Shared checkout database (optional)** lets you name an approved shared
  server and database. Check the kind and target name, which default to Azure
  SQL and `checkout-locks`. Synapse serverless and Fabric Lakehouse SQL
  endpoints cannot store the checkout table. If you leave both fields blank
  for those kinds, the dialog warns that Refresh works but Commit is blocked.

The dialog shows the exact command it will run, for example:

```
sqlsc --json --config "<folder>\sqlsc.yml" init --target dev --kind azure_sql --server "<server>.database.windows.net" --database "<database>" --auth entra
```

`--auth entra` is added only for a kind whose sign-in is Entra by default
(every kind but SQL Server). `entra-interactive` is never written from here: it
needs a sign-in window, and sqlsc runs under SSMS without one.

**Initialize** writes files in that folder only. It does not connect to the
database and changes nothing in it. When it has finished, the new `sqlsc.yml`
is opened in the window and compared (Refresh), which is the first time the
database is contacted; if Azure needs a sign-in then, the **Sign in to Azure**
button appears as usual. If `sqlsc` reports a problem, the dialog shows its
message as it is and stays open.

### Opening or adding to an existing repo

If the folder has `sqlsc.yml`, **Open it** opens and refreshes that repo.
When the server and database are known and the local target list confirms
they are new, **Add this database as a new target...** is available too.
The dialog suggests a target name from the database. Check the name and kind,
then review the file, line and read-only YAML returned by `sqlsc targets add`.
Changing a field requires a fresh review. Only **Add to sqlsc.yml** runs
the write and opens the repo for Refresh. The default target stays unchanged.

If sqlsc cannot insert the lines safely, read the reason and use **Copy** to
merge the proposal by hand. The add-in never writes the file itself. A file
that changed after review needs a new proposal.

### Choosing a checkout database

Open **Repo settings...** to see the latest checkout state and the target,
kind, server and database when known. An explicit checkout host is read-only
here. To change it, edit `sqlsc.yml` and Refresh. If no shared host is set,
choose **Set checkout database...**, enter the shared server and database,
and check the kind and new target name. Setup uses the same fields and defaults.

Choose an approved database the entire team can reach. Coop never provisions
it. The first checkout creates the lock table and needs permission to do so.
Share the same [repo scope](../README.md#a-shared-checkout-database) across clones.

**Review proposed changes** shows both insertions before either runs. The
second line number refers to the file after the first insertion. **Add to
sqlsc.yml** runs `targets add` and then `locks set-target` with `--write`.
Each file replacement is atomic. If the second step fails, check the file
before continuing. The new target can remain without a `locks.target` entry.
After success the add-in reopens the repo and refreshes.

### The right-click entry

**Initialize SQL Source Control...** appears when you right-click a user
database in Object Explorer (one database selected; not `master`, `model`,
`msdb` or `tempdb`). It opens the SQL Source Control window and the dialog,
with that server and database filled in.

- **SSMS 22 only.** On any other host the entry is not added.
- **It relies on SSMS internals.** SSMS builds a node's right-click menu while
  it runs and gives extensions no supported way to add to it, so the add-in
  finds Object Explorer's tree through parts of SSMS that are not public. An
  SSMS update can change them. When that happens the entry is simply missing:
  nothing else in SSMS or in the add-in is affected, and one line saying why is
  written to the window's **Output** tab (and to the Visual Studio activity
  log).
- **The button is the fallback.** The **Initialize SQL Source Control…** button
  in the window opens the same dialog and uses nothing of the above. It is
  shown while no repo is open.

For the entry to be there before anything of the add-in has been used, the
add-in now loads when SSMS starts, in the background.

## When Refresh cannot read checkouts

You can still compare objects. The banner explains what needs attention
before Commit. **Output** shows the details from sqlsc.

- If checkouts are missing or misconfigured, click **Copy example**. Merge
  the checkout target into the existing `targets:` block in `sqlsc.yml`, set
  `locks.target` to its name and replace the placeholders. The button only
  copies text. Share the same [checkout database and repo scope](../README.md#a-shared-checkout-database)
  with your team, then click **Refresh**.
- If the checkout database is unreachable or refuses access, check the
  named target and the reported error. A permission denial has no sign-in
  button.
- If Azure needs a fresh sign-in, **Sign in to Azure** uses the checkout
  target, which may differ from the selected database. After verification,
  the window retries **Refresh** once. It never retries **Commit**.

An older sqlsc without the `checkouts` field still shows its usual warnings.

## Signing in to Azure

The window runs `sqlsc` in the background, and a background command never opens
a sign-in prompt. When the Azure sign-in a target uses has expired, Refresh (or
whichever command was running) stops, and the window shows:

- the target's name and one sentence saying that Azure needs a sign-in, with the
  Entra error code when there is one (for example `AADSTS70043`);
- a **Sign in to Azure** button under the status line;
- sqlsc's whole message in **Output**.

Clicking the button runs `sqlsc sign-in` for that target: the Azure sign-in
prompt opens (a browser, or the Windows account picker, possibly behind SSMS),
and sqlsc then checks that a token can really be acquired. SSMS stays usable
while it waits, and **Cancel** stops it, together with the `az` it started.

What happens next:

- **Refresh is run again once.** When Refresh is what failed and the sign-in
  worked, the window refreshes by itself, one time, with no restart of SSMS. If
  that refresh still fails, its error is shown; the window does not sign in or
  refresh again on its own.
- **Nothing that writes is run again.** When Commit, Get latest, Check out,
  Check in, Undo checkout, Release or Track rows is what failed, the window says
  that you are signed in and that the command was not run again. Run it again
  yourself when you still want it: nothing was changed in the meantime.
- **Cancelling changes nothing.** The status line says "Sign-in cancelled.
  Nothing was changed.", and the button stays for another try.
- **A sign-in that fails shows sqlsc's error as it is.**
- **No access is not a sign-in problem.** When the sign-in works but the account
  cannot open the database, the window shows that message and no button: signing
  in again would not help, so it does not offer to. The same goes for a machine
  without the Azure CLI, where the message says how to install it.

The add-in never runs `az` itself, never signs anyone out, never clears
accounts and never changes the target's `auth`. The token stays inside `sqlsc`:
the add-in only learns whether the sign-in was verified. The button needs a
`sqlsc` that has the `sign-in` command; an older one never asks for it, so it
never appears.

## Install

1. Install the CLI. It comes with coop (`coop update` keeps it current in
   `%USERPROFILE%\.local\bin`, which the add-in uses first); without coop,
   `pipx install git+https://github.com/kabukisensei/coop-sql-source-control`
   puts it on PATH. Otherwise use **Find sqlsc…** in the window.
2. Download `CoopSqlSourceControl.vsix` and `install-ssms.ps1` from the
   [releases page](https://github.com/kabukisensei/coop-sql-source-control/releases)
   (or, between releases, the `CoopSqlSourceControl-vsix` artifact of the latest
   CI run on `main`).
3. Close SSMS, then from a normal (not elevated) PowerShell:
   `.\install-ssms.ps1 -Vsix .\CoopSqlSourceControl.vsix`
   (`-Uninstall` removes it again).

The add-in targets SSMS 21, which runs on the 64-bit Visual Studio 2022 (17.x)
shell, and SSMS 22, which runs on the Visual Studio 2026 (18.x) shell. Both
register with the Visual Studio installer as their own product
(`Microsoft.VisualStudio.Product.Ssms`) and ship `VSIXInstaller.exe`, so the
script installs the add-in for the current user through it, the way a Visual
Studio extension installs: no admin rights, nothing written under Program
Files. Microsoft does not support third-party SSMS extensions officially. The
same `.vsix` also installs into Visual Studio 2022, which is the easiest place
to debug it (F5 opens the experimental instance).

## Build

CI builds it on Windows (`ssms-vsix` job) and runs the core tests on Linux
(`ssms-core` job). Locally, on Windows with Visual Studio 2022 and the
"Visual Studio extension development" workload:

```powershell
msbuild ssms\Extension\CoopSqlSourceControl.Extension.csproj /restore /p:Configuration=Release
dotnet test ssms\Core.Tests
```

`ssms/Core` holds everything that does not need SSMS (running `sqlsc`, reading
its JSON, quoting arguments, settings, the rules for what follows a sign-in,
the plan behind the Initialize dialog, every decision about the right-click
entry) and is compiled into the extension, so the add-in ships as one assembly.
The extension references no SSMS assembly: what it needs from Object Explorer
it finds by reflection, in `ObjectExplorerHook` alone.
