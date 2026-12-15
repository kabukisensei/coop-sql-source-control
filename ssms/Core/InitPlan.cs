using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace CoopSqlSourceControl.Core
{
    /// <summary>What the "Initialize SQL Source Control" dialog's main button does.</summary>
    public enum InitAction
    {
        /// <summary>Something has to be filled in or corrected first; Problem says what.</summary>
        Invalid,

        /// <summary>Run `sqlsc init` in the folder.</summary>
        Initialize,

        /// <summary>The folder already has an sqlsc.yml: open it, and run nothing.</summary>
        OpenExisting,
    }

    /// <summary>What the person filled in on the dialog.</summary>
    public sealed class InitRequest
    {
        public string Server { get; set; }

        public string Database { get; set; }

        public string TargetName { get; set; }

        /// <summary>A kind's name from TargetKinds (azure_sql, sql_server, ...).</summary>
        public string Kind { get; set; }

        /// <summary>The local folder of the repo: where sqlsc.yml goes.</summary>
        public string Folder { get; set; }

        /// <summary>Also run `git init` there (the box is only offered for a folder outside any repository).</summary>
        public bool CreateGitRepo { get; set; }

        /// <summary>
        /// The shared checkout database, for a kind that cannot hold the checkout table
        /// itself: its server and database (both, or neither) and its kind (Azure SQL when
        /// left out). Optional: left empty, the plan carries a warning instead.
        /// </summary>
        public string LocksServer { get; set; }

        public string LocksDatabase { get; set; }

        public string LocksKind { get; set; }
    }

    /// <summary>
    /// What the dialog will do for one set of answers, worked out without touching the disk
    /// (the one question, "does this file exist", is asked through a delegate) so that every
    /// rule is tested without SSMS.
    ///
    /// The command is a list of separate arguments. The runner quotes each one for Windows
    /// (CommandLine.Join); nothing here builds a command line by hand, so a name with a
    /// space or a quote in it stays one argument.
    ///
    /// A folder that already has an sqlsc.yml is never initialized again: the plan is to
    /// open it. `--force` is never part of any plan.
    /// </summary>
    public sealed class InitPlan
    {
        public const string DefaultTargetName = "dev";
        public const string ConfigName = "sqlsc.yml";
        public const int MaxTargetNameLength = 64;

        /// <summary>The right-click entry, the window's dialog title and the dialog's heading.</summary>
        public const string Title = "Initialize SQL Source Control";

        /// <summary>The one line on the dialog that says what Initialize touches.</summary>
        public const string LocalOnlyText =
            "Initialize writes files in this folder only. It does not connect to the database and changes nothing in it.";

        public const string ExistingRepoText =
            "This folder already has an sqlsc.yml, so there is nothing to initialize. Open it to use that repo.";

        /// <summary>The one sentence over the dialog's "Shared checkout database" boxes.</summary>
        public const string CheckoutDatabaseText =
            "This database cannot hold the table that records the team's checkouts, so choose a shared database or configure one later.";

        // Mirrors sqlsc init's warning in cli.py. The Python tests compare the complete message.
        private const string CheckoutWarningFormat =
            "No checkout database is configured: a {0} cannot hold the checkout table. "
            + "`sqlsc status` and Refresh work, but Commit will be blocked until `locks: target:` in sqlsc.yml "
            + "names an Azure SQL, SQL Server or Fabric Warehouse target the whole team can reach "
            + "(see *Checkout and check-in* in the README).";

        // What YAML reads as true, false or nothing rather than as a name. sqlsc writes the
        // target's name into sqlsc.yml as it is, so one of these would not come back as a name.
        private static readonly string[] YamlWords = { "true", "false", "yes", "no", "on", "off", "null" };

        // Checked here, as text, so that joining the folder and the file name can never throw.
        private static readonly char[] NotInAPath = { '<', '>', '|', '"', '*', '?' };

        private InitPlan(InitAction action, string problem, string configPath, IList<string> arguments, string warning)
        {
            Action = action;
            Problem = problem;
            ConfigPath = configPath;
            Arguments = arguments;
            Warning = warning;
        }

        /// <summary>
        /// What `sqlsc init` will also say, shown before Initialize is clicked: the kind
        /// cannot hold the checkout table and no checkout database was named, so status and
        /// Refresh will work and Commit will be blocked. Null when there is nothing to warn
        /// about. Never a reason not to initialize.
        /// </summary>
        public string Warning { get; }

        public InitAction Action { get; }

        /// <summary>What to fill in or correct, as one sentence; null unless Action is Invalid.</summary>
        public string Problem { get; }

        /// <summary>
        /// The sqlsc.yml in the chosen folder: the file `sqlsc init` writes, or the one that is
        /// already there. Null while the folder itself is missing or wrong.
        /// </summary>
        public string ConfigPath { get; }

        /// <summary>
        /// The sqlsc command for Initialize, one argument each, starting with `init`; empty
        /// for any other action. The runner puts `--json --config ConfigPath` in front, as it
        /// does for every command (`init` itself takes no `--json`).
        /// </summary>
        public IList<string> Arguments { get; }

        /// <summary>
        /// What to do once the action has succeeded: open this sqlsc.yml in the window and
        /// Refresh. Null when there is nothing to open.
        /// </summary>
        public string OpenAfter => Action == InitAction.Invalid ? null : ConfigPath;

        /// <summary>The main button's text: "Open it" for a folder that already has a repo.</summary>
        public string PrimaryButton => Action == InitAction.OpenExisting ? "Open it" : "Initialize";

        /// <summary>
        /// The exact command Initialize runs, as the dialog shows it: every argument the
        /// runner passes, quoted the way it quotes them. Empty when nothing will be run.
        /// </summary>
        public string CommandText => Action == InitAction.Initialize
            ? CommandLine.Join(new[] { "sqlsc" }.Concat(SqlscRunner.Arguments(ConfigPath, Arguments)))
            : string.Empty;

        public static InitPlan Build(InitRequest request, Func<string, bool> fileExists)
        {
            if (request == null)
            {
                return Invalid("Fill in the database and the folder.", null);
            }

            var folder = (request.Folder ?? string.Empty).Trim();
            if (folder.Length == 0)
            {
                return Invalid("Choose the folder of the repo.", null);
            }

            if (HasControlCharacter(request.Folder))
            {
                return Invalid(ControlCharacterProblem("folder"), null);
            }

            if (!IsFullPath(folder))
            {
                return Invalid("The folder has to be a full path, such as C:\\Repos\\Sales.", null);
            }

            if (folder.IndexOfAny(NotInAPath) >= 0)
            {
                return Invalid("The folder's path has a character Windows does not allow in one (< > | \" * ?).", null);
            }

            var configPath = Path.Combine(folder, ConfigName);
            if (fileExists != null && fileExists(configPath))
            {
                return new InitPlan(InitAction.OpenExisting, null, configPath, NoArguments(), null);
            }

            var server = (request.Server ?? string.Empty).Trim();
            var database = (request.Database ?? string.Empty).Trim();
            var target = (request.TargetName ?? string.Empty).Trim();
            if (server.Length == 0)
            {
                return Invalid("Type the server's name.", configPath);
            }

            if (HasControlCharacter(request.Server))
            {
                return Invalid(ControlCharacterProblem("server name"), configPath);
            }

            if (database.Length == 0)
            {
                return Invalid("Type the database's name.", configPath);
            }

            if (HasControlCharacter(request.Database))
            {
                return Invalid(ControlCharacterProblem("database name"), configPath);
            }

            var nameProblem = HasControlCharacter(request.TargetName) ? ControlCharacterProblem("target name") : TargetNameProblem(target);
            if (nameProblem != null)
            {
                return Invalid(nameProblem, configPath);
            }

            var kind = TargetKinds.Find(request.Kind);
            if (kind == null || HasControlCharacter(request.Kind))
            {
                return Invalid("Choose the kind of database.", configPath);
            }

            var arguments = new List<string>
            {
                "init", "--target", target, "--kind", kind.Name, "--server", server, "--database", database,
            };
            // Only ever `entra`, and only where it is the kind's own default: the sign-in
            // `sqlsc sign-in` renews. `entra-interactive` cannot work under SSMS, where sqlsc
            // runs with no window, so it is never written from here.
            if (kind.DefaultAuth == TargetKinds.Entra)
            {
                arguments.Add("--auth");
                arguments.Add(TargetKinds.Entra);
            }

            // The shared checkout database: both of its names, or neither.
            if (HasControlCharacter(request.LocksServer) || HasControlCharacter(request.LocksDatabase) || HasControlCharacter(request.LocksKind))
            {
                return Invalid(ControlCharacterProblem("checkout database setting"), configPath);
            }

            var locksServer = (request.LocksServer ?? string.Empty).Trim();
            var locksDatabase = (request.LocksDatabase ?? string.Empty).Trim();
            string warning = null;
            if (locksServer.Length > 0 || locksDatabase.Length > 0)
            {
                if (locksServer.Length == 0 || locksDatabase.Length == 0)
                {
                    return Invalid("A shared checkout database needs both its server and its database (or leave both empty).", configPath);
                }

                if (target == "checkout-locks")
                {
                    return Invalid("Choose a different working target name. The shared checkout database uses checkout-locks.", configPath);
                }

                var locksKind = TargetKinds.Find(string.IsNullOrWhiteSpace(request.LocksKind) ? TargetKinds.AzureSql : request.LocksKind);
                if (locksKind == null || !locksKind.Tables)
                {
                    return Invalid("Choose a kind for the checkout database that can hold a table.", configPath);
                }

                arguments.Add("--locks-server");
                arguments.Add(locksServer);
                arguments.Add("--locks-database");
                arguments.Add(locksDatabase);
                arguments.Add("--locks-kind");
                arguments.Add(locksKind.Name);
            }
            else if (!kind.Tables)
            {
                warning = string.Format(CheckoutWarningFormat, kind.Label);
            }

            if (request.CreateGitRepo)
            {
                arguments.Add("--git-init");
            }

            return new InitPlan(InitAction.Initialize, null, configPath, arguments.AsReadOnly(), warning);
        }

        /// <summary>
        /// Why this cannot be a target's name, or null when it can. sqlsc itself takes any
        /// name and writes it into sqlsc.yml unquoted, so the dialog allows only names that
        /// read back from YAML as the same name: letters, digits, dots, dashes and
        /// underscores, starting with a letter, and not a word YAML reads as a value.
        /// </summary>
        public static string TargetNameProblem(string name)
        {
            var text = name ?? string.Empty;
            if (text.Trim().Length == 0)
            {
                return "Type a name for the target, such as " + DefaultTargetName + ".";
            }

            if (HasControlCharacter(text))
            {
                return ControlCharacterProblem("target name");
            }

            var allowed = IsAsciiLetter(text[0]) && text.All(ch => IsAsciiLetter(ch) || (ch >= '0' && ch <= '9') || ch == '.' || ch == '-' || ch == '_');
            if (!allowed || text.Length > MaxTargetNameLength)
            {
                return "A target's name starts with a letter and holds only letters, digits, dots, dashes and underscores ("
                    + MaxTargetNameLength + " at most), such as " + DefaultTargetName + ".";
            }

            if (YamlWords.Any(word => string.Equals(word, text, StringComparison.OrdinalIgnoreCase)))
            {
                return "A target cannot be called " + text + ": sqlsc.yml would read that as a value, not as a name.";
            }

            return null;
        }

        /// <summary>True for a line break, a tab or any other control character, which no name or path here may hold.</summary>
        public static bool HasControlCharacter(string value)
        {
            return (value ?? string.Empty).Any(ch => char.IsControl(ch) || ch == '\u2028' || ch == '\u2029');
        }

        /// <summary>
        /// True for a path that says where it is by itself (`C:\Repos\Sales`, `\\server\share\x`,
        /// `/home/ada/sales`), read as text so the answer is the same wherever this runs. A
        /// relative path would land wherever SSMS happens to be running from.
        /// </summary>
        public static bool IsFullPath(string folder)
        {
            var text = folder ?? string.Empty;
            if (text.Length >= 3 && IsAsciiLetter(text[0]) && text[1] == ':' && (text[2] == '\\' || text[2] == '/'))
            {
                return true;
            }

            return text.StartsWith("\\\\", StringComparison.Ordinal) || text.StartsWith("/", StringComparison.Ordinal);
        }

        private static InitPlan Invalid(string problem, string configPath)
        {
            return new InitPlan(InitAction.Invalid, problem, configPath, NoArguments(), null);
        }

        private static IList<string> NoArguments()
        {
            return new List<string>().AsReadOnly();
        }

        private static string ControlCharacterProblem(string what)
        {
            return "The " + what + " has a line break or another control character in it.";
        }

        private static bool IsAsciiLetter(char ch)
        {
            return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z');
        }
    }
}
