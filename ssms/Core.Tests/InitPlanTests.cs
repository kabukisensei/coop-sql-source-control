using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using CoopSqlSourceControl.Core;
using Xunit;

namespace CoopSqlSourceControl.Core.Tests
{
    /// <summary>Reading an Object Explorer node's Context (an SMO URN) and UrnPath, as plain text.</summary>
    public class NodeContextParserTests
    {
        [Theory]
        [InlineData("Server[@Name='SRV01']/Database[@Name='Sales']", "SRV01", "Sales")]
        [InlineData("Server[@Name='SRV01\\SQL2022']/Database[@Name='My Database']", "SRV01\\SQL2022", "My Database")]
        [InlineData("Server[@Name='example-server.database.windows.net']/Database[@Name='a/b']", "example-server.database.windows.net", "a/b")]
        [InlineData("Server[@Name='S']/Database[@Name='odd]name']", "S", "odd]name")]
        [InlineData("Server[@Name='S']/Database[@Name='O''Brien''s']", "S", "O'Brien's")]
        [InlineData("Server[@Name='S']/Database[@Name='it''s ]/[ all']", "S", "it's ]/[ all")]
        [InlineData("Server[@Name='S']/Database[@Name='''']", "S", "'")]
        [InlineData("Server[@Name='it''s/a]server']/Database[@Name='D']", "it's/a]server", "D")]
        [InlineData("  Server[@Name='S']/Database[@Name='D']  ", "S", "D")]
        [InlineData("Server[@Name = 'S']/Database[@ID='7' and @Name='D']", "S", "D")]
        public void ReadsTheServerAndDatabaseOfADatabaseNode(string context, string server, string database)
        {
            string foundServer;
            string foundDatabase;
            Assert.True(NodeContextParser.TryGetDatabase(context, out foundServer, out foundDatabase));
            Assert.Equal(server, foundServer);
            Assert.Equal(database, foundDatabase);

            Assert.True(NodeContextParser.IsUserDatabaseNode("Server/Database", context, out foundServer, out foundDatabase));
            Assert.Equal(server, foundServer);
            Assert.Equal(database, foundDatabase);
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("   ")]
        [InlineData("Server")]
        [InlineData("Server[@Name='S']")]
        [InlineData("Server[@Name='S']/Database")]
        [InlineData("Server[@Name='S']/Database[@Name='Sales'")]
        [InlineData("Server[@Name='S']/Database[@Name='Sales]")]
        [InlineData("Server[@Name='S']/Database[@Name='']")]
        [InlineData("Server[@Name='S']/Database[@Name='   ']")]
        [InlineData("Server[@Name='S']//Database[@Name='D']")]
        [InlineData("Server[@Name='S']/Database[@Name='D']/")]
        [InlineData("Database[@Name='D']/Server[@Name='S']")]
        [InlineData("Server[@Name='S']Database[@Name='D']")]
        [InlineData("[@Name='S']/Database[@Name='D']")]
        [InlineData("Server[@Name=S]/Database[@Name='D']")]
        [InlineData("Server[@Name='S']/Database[@ID='5']")]
        [InlineData("Server[@Name='S']/Table[@Name='D']")]
        [InlineData("server[@Name='S']/database[@Name='D']")]
        [InlineData("Server/Database")]
        [InlineData("not a urn at all")]
        [InlineData("'''''")]
        [InlineData("[[[[")]
        [InlineData("Server[@Name='S']/Database[@Name='D']]")]
        public void TextThatIsNotADatabaseUrnIsRefusedWithoutThrowing(string context)
        {
            string server;
            string database;
            Assert.False(NodeContextParser.TryGetDatabase(context, out server, out database));
            Assert.Null(server);
            Assert.Null(database);
            Assert.False(NodeContextParser.IsUserDatabaseNode("Server/Database", context, out server, out database));
            Assert.Null(server);
            Assert.Null(database);
        }

        [Fact]
        public void ReadsEveryLevelAndFindsTheNameWhereverItStands()
        {
            var levels = NodeContextParser.Levels("Server[@Name='S']/Database[@Name='D']/Table[@Schema='dbo' and @Name='Order Line']/Column");
            Assert.Equal(new[] { "Server", "Database", "Table", "Column" }, levels.Select(level => level.Type));
            Assert.Equal(new[] { "S", "D", "Order Line", null }, levels.Select(level => level.Name));
            Assert.Null(NodeContextParser.Levels("Server[@Name='S'"));
            Assert.Null(NodeContextParser.Levels(null));
        }

        [Fact]
        public void ANodeBelowADatabaseStillNamesItsDatabaseButIsNotADatabaseNode()
        {
            const string table = "Server[@Name='S']/Database[@Name='Sales']/Table[@Name='Order' and @Schema='dbo']";
            string server;
            string database;
            Assert.True(NodeContextParser.TryGetDatabase(table, out server, out database));
            Assert.Equal("S", server);
            Assert.Equal("Sales", database);
            Assert.False(NodeContextParser.IsUserDatabaseNode("Server/Database/Table", table, out server, out database));
            // A UrnPath and a Context that disagree are not believed either.
            Assert.False(NodeContextParser.IsUserDatabaseNode("Server/Database", table, out server, out database));
            Assert.Null(server);
            Assert.Null(database);
        }

        [Theory]
        [InlineData("Server/Database", true)]
        [InlineData(" Server/Database ", true)]
        [InlineData("Server/Database/Table", false)]
        [InlineData("Server/Database/", false)]
        [InlineData("Server", false)]
        [InlineData("Server/DatabaseSnapshot", false)]
        [InlineData("Server/Login", false)]
        [InlineData("server/database", false)]
        [InlineData("Database", false)]
        [InlineData("", false)]
        [InlineData(null, false)]
        public void OnlyTheExactDatabasePathIsADatabaseNode(string urnPath, bool expected)
        {
            string server;
            string database;
            Assert.Equal(expected, NodeContextParser.IsUserDatabaseNode(urnPath, "Server[@Name='S']/Database[@Name='Sales']", out server, out database));
            Assert.Equal(expected ? "Sales" : null, database);
        }

        [Theory]
        [InlineData("master")]
        [InlineData("MASTER")]
        [InlineData("Model")]
        [InlineData("msdb")]
        [InlineData("TempDB")]
        public void ASystemDatabaseIsNotAUserDatabase(string name)
        {
            string server;
            string database;
            Assert.True(NodeContextParser.IsSystemDatabase(name));
            Assert.False(NodeContextParser.IsUserDatabaseNode("Server/Database", "Server[@Name='S']/Database[@Name='" + name + "']", out server, out database));
            Assert.Null(database);
        }

        [Theory]
        [InlineData("masterdata")]
        [InlineData("tempdb2")]
        [InlineData("my model")]
        [InlineData("Sales")]
        public void ANameThatOnlyLooksLikeASystemDatabaseIsAUserDatabase(string name)
        {
            string server;
            string database;
            Assert.False(NodeContextParser.IsSystemDatabase(name));
            Assert.True(NodeContextParser.IsUserDatabaseNode("Server/Database", "Server[@Name='S']/Database[@Name='" + name + "']", out server, out database));
            Assert.Equal(name, database);
        }
    }

    /// <summary>The kinds of database the dialog offers, and the one a server's name gives away.</summary>
    public class TargetKindsTests
    {
        private static readonly string[] AuthModes = { "sql", "windows", "entra", "entra-interactive" };

        [Fact]
        public void EveryKindHasADefaultAuthALabelAndItsOwnName()
        {
            Assert.NotEmpty(TargetKinds.All);
            foreach (var kind in TargetKinds.All)
            {
                Assert.False(string.IsNullOrWhiteSpace(kind.Name), "a kind has no name");
                Assert.False(string.IsNullOrWhiteSpace(kind.Label), kind.Name + " has no label");
                Assert.True(!string.IsNullOrWhiteSpace(kind.DefaultAuth), kind.Name + " has no default auth: InitPlan cannot tell whether to write `--auth entra` for it");
                Assert.Contains(kind.DefaultAuth, AuthModes);
                Assert.Same(kind, TargetKinds.Find(kind.Name));
                Assert.Equal(kind.Label, kind.ToString());
            }

            Assert.Equal(TargetKinds.All.Count, TargetKinds.All.Select(kind => kind.Name).Distinct().Count());
            Assert.Null(TargetKinds.Find("oracle"));
            Assert.Null(TargetKinds.Find(null));
        }

        /// <summary>
        /// TargetKinds mirrors KINDS in src/coop_sqlsc/config.py. The Python file is read as
        /// text here, so a kind added, renamed or given another default there fails this test
        /// until the table is changed too.
        /// </summary>
        [Fact]
        public void TheKindsAreTheOnesSqlscHas()
        {
            var theirs = KindsMirror.FromConfigPy();
            Assert.True(theirs.Count >= 6, "KINDS was not found in config.py; has it moved or changed shape?");
            Assert.Equal(theirs.Select(kind => kind.Name), TargetKinds.All.Select(kind => kind.Name));
            foreach (var kind in theirs)
            {
                var ours = TargetKinds.Find(kind.Name);
                Assert.True(ours != null, "config.py has the kind " + kind.Name + ", which TargetKinds does not list");
                Assert.Equal(kind.Label, ours.Label);
                Assert.Equal(kind.DefaultAuth, ours.DefaultAuth);
                Assert.True(kind.Tables == ours.Tables, kind.Name + ": `tables` is " + kind.Tables + " in config.py");
            }
        }

        [Fact]
        public void ACheckoutDatabaseCanOnlyBeAKindThatHoldsTables()
        {
            Assert.Equal(new[] { "fabric_lakehouse", "synapse_serverless" }, TargetKinds.All.Where(kind => !kind.Tables).Select(kind => kind.Name));
            Assert.Equal(TargetKinds.All.Where(kind => kind.Tables).Select(kind => kind.Name), TargetKinds.ForCheckouts.Select(kind => kind.Name));
            Assert.Contains(TargetKinds.Find("azure_sql"), TargetKinds.ForCheckouts);
            Assert.DoesNotContain(TargetKinds.Find("synapse_serverless"), TargetKinds.ForCheckouts);
        }

        [Theory]
        [InlineData("example-server.database.windows.net")]
        [InlineData("EXAMPLE-SERVER.DATABASE.WINDOWS.NET")]
        [InlineData("  example-server.database.windows.net  ")]
        [InlineData("tcp:example-server.database.windows.net,1433")]
        [InlineData("example-server.database.windows.net,1433")]
        [InlineData("TCP:example-server.database.windows.net")]
        public void AnAzureSqlHostIsAzureSql(string server)
        {
            Assert.Equal("azure_sql", TargetKinds.Infer(server));
        }

        [Theory]
        [InlineData("localhost")]
        [InlineData("localhost,1433")]
        [InlineData("SRV01\\SQL2022")]
        [InlineData("(local)")]
        [InlineData("example-ondemand.sql.azuresynapse.net")]
        [InlineData("example.sql.azuresynapse.net")]
        [InlineData("abc123.datawarehouse.fabric.microsoft.com")]
        [InlineData("abc123.database.fabric.microsoft.com")]
        [InlineData(".database.windows.net")]
        [InlineData("database.windows.net")]
        [InlineData("example.database.windows.net.example.com")]
        [InlineData("example-database.windows.net.example")]
        [InlineData("")]
        [InlineData(null)]
        public void NoOtherHostIsGuessed(string server)
        {
            Assert.Null(TargetKinds.Infer(server));
        }
    }

    /// <summary>KINDS as src/coop_sqlsc/config.py has it, read from the file's text.</summary>
    internal static class KindsMirror
    {
        internal sealed class Kind
        {
            public string Name { get; set; }

            public string Label { get; set; }

            public string DefaultAuth { get; set; }

            public bool Tables { get; set; }
        }

        public static IList<Kind> FromConfigPy()
        {
            var text = File.ReadAllText(ConfigPyPath());
            var start = text.IndexOf("KINDS: dict", StringComparison.Ordinal);
            var end = start < 0 ? -1 : text.IndexOf("AUTH_MODES", start, StringComparison.Ordinal);
            Assert.True(start >= 0 && end > start, "KINDS (followed by AUTH_MODES) was not found in config.py");
            var block = text.Substring(start, end - start);
            var kinds = new List<Kind>();
            foreach (Match entry in Regex.Matches(block, "\"(\\w+)\": \\{(.*?)\\}", RegexOptions.Singleline))
            {
                var body = entry.Groups[2].Value;
                var tables = Regex.Match(body, "\"tables\": (True|False)");
                Assert.True(tables.Success, entry.Groups[1].Value + " has no `tables` in config.py");
                kinds.Add(new Kind
                {
                    Name = entry.Groups[1].Value,
                    Label = Regex.Match(body, "\"label\": \"([^\"]+)\"").Groups[1].Value,
                    DefaultAuth = Regex.Match(body, "\"default_auth\": \"([^\"]+)\"").Groups[1].Value,
                    Tables = tables.Groups[1].Value == "True",
                });
            }

            return kinds;
        }

        private static string ConfigPyPath()
        {
            for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder != null; folder = folder.Parent)
            {
                var path = Path.Combine(folder.FullName, "src", "coop_sqlsc", "config.py");
                if (File.Exists(path))
                {
                    return path;
                }
            }

            throw new FileNotFoundException("src/coop_sqlsc/config.py was not found above " + AppContext.BaseDirectory);
        }
    }

    /// <summary>What the "Initialize SQL Source Control" dialog will do for a set of answers.</summary>
    public class InitPlanTests
    {
        private const string Server = "example-server.database.windows.net";

        private static readonly string Folder = Path.Combine(Path.GetTempPath(), "repos", "sales");
        private static readonly string Config = Path.Combine(Folder, "sqlsc.yml");

        private static InitRequest Request(string kind = "azure_sql")
        {
            return new InitRequest { Server = Server, Database = "Sales", TargetName = "dev", Kind = kind, Folder = Folder };
        }

        private static InitPlan NewRepo(InitRequest request)
        {
            return InitPlan.Build(request, path => false);
        }

        [Fact]
        public void AnAzureSqlDatabaseGetsTheCommandAPersonWouldHaveTyped()
        {
            var plan = NewRepo(Request());
            Assert.Equal(InitAction.Initialize, plan.Action);
            Assert.Null(plan.Problem);
            Assert.Equal(
                new[] { "init", "--target", "dev", "--kind", "azure_sql", "--server", Server, "--database", "Sales", "--auth", "entra" },
                plan.Arguments);
            Assert.Equal(Config, plan.ConfigPath);
            Assert.Equal("Initialize", plan.PrimaryButton);
        }

        [Fact]
        public void AfterASuccessfulInitTheNewSqlscYmlIsWhatToOpenAndRefresh()
        {
            Assert.Equal(Config, NewRepo(Request()).OpenAfter);
        }

        [Fact]
        public void EntraIsWrittenOnlyWhereItIsTheKindsDefaultAndNeverTheInteractiveMode()
        {
            foreach (var kind in TargetKinds.All)
            {
                var arguments = NewRepo(Request(kind.Name)).Arguments;
                Assert.Equal(kind.Name, arguments[arguments.IndexOf("--kind") + 1]);
                Assert.DoesNotContain("entra-interactive", arguments);
                if (kind.DefaultAuth == "entra")
                {
                    Assert.Equal("entra", arguments[arguments.IndexOf("--auth") + 1]);
                }
                else
                {
                    Assert.DoesNotContain("--auth", arguments);
                }
            }

            Assert.DoesNotContain("--auth", NewRepo(Request("sql_server")).Arguments);
            Assert.Contains("--auth", NewRepo(Request("synapse_serverless")).Arguments);
        }

        [Fact]
        public void GitInitIsAddedOnlyWhenAsked()
        {
            Assert.DoesNotContain("--git-init", NewRepo(Request()).Arguments);
            var request = Request();
            request.CreateGitRepo = true;
            var arguments = NewRepo(request).Arguments;
            Assert.Equal("--git-init", arguments.Last());
            Assert.Single(arguments, argument => argument == "--git-init");
        }

        [Fact]
        public void TheCommandNeverForcesAndLeavesJsonToTheRunner()
        {
            foreach (var kind in TargetKinds.All)
            {
                var request = Request(kind.Name);
                request.CreateGitRepo = true;
                var arguments = NewRepo(request).Arguments;
                Assert.Equal("init", arguments[0]);
                Assert.DoesNotContain("--force", arguments);
                // `sqlsc init` has no --json of its own; the runner's leading --json is the one.
                Assert.DoesNotContain("--json", arguments);
            }
        }

        [Fact]
        public void TheCommandShownIsExactlyWhatTheRunnerPasses()
        {
            var plan = NewRepo(Request());
            var passed = SqlscRunner.Arguments(plan.ConfigPath, plan.Arguments);
            Assert.Equal(new[] { "--json", "--config", Config, "init" }, passed.Take(4));
            Assert.Equal("sqlsc " + CommandLine.Join(passed), plan.CommandText);
            Assert.StartsWith("sqlsc --json --config ", plan.CommandText);
            Assert.EndsWith(" init --target dev --kind azure_sql --server " + Server + " --database Sales --auth entra", plan.CommandText);
        }

        [Fact]
        public void ANameWithSpacesOrQuotesStaysOneArgument()
        {
            var request = Request();
            request.Database = "My \"odd\" DB";
            request.Folder = Path.Combine(Path.GetTempPath(), "my repos", "sales");
            var plan = NewRepo(request);
            Assert.Equal("My \"odd\" DB", plan.Arguments[plan.Arguments.IndexOf("--database") + 1]);
            Assert.Contains(" --database \"My \\\"odd\\\" DB\" ", plan.CommandText);
            Assert.Contains("--config \"" + Path.Combine(request.Folder, "sqlsc.yml") + "\" init", plan.CommandText);
        }

        [Fact]
        public void ValuesAreTrimmed()
        {
            var plan = NewRepo(new InitRequest { Server = "  " + Server + " ", Database = " Sales ", TargetName = " dev ", Kind = "azure_sql", Folder = "  " + Folder + "  " });
            Assert.Equal(InitAction.Initialize, plan.Action);
            Assert.Equal(new[] { "init", "--target", "dev", "--kind", "azure_sql", "--server", Server, "--database", "Sales", "--auth", "entra" }, plan.Arguments);
            Assert.Equal(Config, plan.ConfigPath);
        }

        [Fact]
        public void AFolderThatAlreadyHasSqlscYmlIsOpenedAndNeverInitializedAgain()
        {
            var asked = new List<string>();
            var request = Request();
            request.CreateGitRepo = true;
            var plan = InitPlan.Build(request, path =>
            {
                asked.Add(path);
                return path == Config;
            });
            Assert.Equal(InitAction.OpenExisting, plan.Action);
            Assert.Equal(new[] { Config }, asked);
            Assert.Empty(plan.Arguments);
            Assert.Equal(string.Empty, plan.CommandText);
            Assert.Equal("Open it", plan.PrimaryButton);
            Assert.Equal(Config, plan.OpenAfter);
            Assert.Null(plan.Problem);

            // Nothing else has to be filled in to open what is already there.
            var bare = InitPlan.Build(new InitRequest { Folder = Folder }, path => path == Config);
            Assert.Equal(InitAction.OpenExisting, bare.Action);
            Assert.Empty(bare.Arguments);
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("   ")]
        [InlineData("repos\\sales")]
        [InlineData(".\\sales")]
        [InlineData("sales")]
        [InlineData("C:sales")]
        [InlineData("C:\\repos\\sa<les")]
        [InlineData("C:\\repos\\sales|x")]
        [InlineData("C:\\repos\\\"sales\"")]
        [InlineData("C:\\repos\\sales?")]
        [InlineData("/home/ada/sa*les")]
        public void TheFolderHasToBeChosenAndBeAFullPath(string folder)
        {
            var request = Request();
            request.Folder = folder;
            var plan = InitPlan.Build(request, path => true);
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.Contains("folder", plan.Problem);
            Assert.Empty(plan.Arguments);
            Assert.Null(plan.ConfigPath);
            Assert.Null(plan.OpenAfter);
            Assert.Equal(string.Empty, plan.CommandText);
        }

        [Theory]
        [InlineData("C:\\Repos\\Sales", true)]
        [InlineData("c:/repos/sales", true)]
        [InlineData("\\\\fileserver\\share\\sales", true)]
        [InlineData("/home/ada/sales", true)]
        [InlineData("Repos\\Sales", false)]
        [InlineData(".\\Sales", false)]
        [InlineData("..\\Sales", false)]
        [InlineData("C:Sales", false)]
        [InlineData("C:", false)]
        [InlineData("", false)]
        [InlineData(null, false)]
        public void AFullPathSaysWhereItIsByItself(string folder, bool expected)
        {
            Assert.Equal(expected, InitPlan.IsFullPath(folder));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("   ")]
        public void TheServerAndTheDatabaseHaveToBeNamed(string blank)
        {
            var noServer = Request();
            noServer.Server = blank;
            var first = NewRepo(noServer);
            Assert.Equal(InitAction.Invalid, first.Action);
            Assert.Contains("server", first.Problem);
            Assert.Empty(first.Arguments);
            Assert.Null(first.OpenAfter);

            var noDatabase = Request();
            noDatabase.Database = blank;
            var second = NewRepo(noDatabase);
            Assert.Equal(InitAction.Invalid, second.Action);
            Assert.Contains("database", second.Problem);
            Assert.Empty(second.Arguments);
        }

        [Theory]
        [InlineData("dev")]
        [InlineData("Dev-2")]
        [InlineData("test_env")]
        [InlineData("a.b")]
        [InlineData("prod")]
        [InlineData("x")]
        [InlineData("nothing")]
        [InlineData("online")]
        public void ATargetNameSqlscYmlReadsBackAsItselfIsAllowed(string name)
        {
            Assert.Null(InitPlan.TargetNameProblem(name));
            var request = Request();
            request.TargetName = name;
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Initialize, plan.Action);
            Assert.Equal(name, plan.Arguments[plan.Arguments.IndexOf("--target") + 1]);
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("  ")]
        [InlineData("1dev")]
        [InlineData("dev env")]
        [InlineData("dev:x")]
        [InlineData("dev#1")]
        [InlineData("-dev")]
        [InlineData(".dev")]
        [InlineData("_dev")]
        [InlineData("dev/test")]
        [InlineData("dev\\test")]
        [InlineData("d\u00e9v")]
        [InlineData("dev'")]
        [InlineData("dev\"")]
        [InlineData("[dev]")]
        [InlineData("{dev}")]
        [InlineData("dev,test")]
        [InlineData("true")]
        [InlineData("False")]
        [InlineData("yes")]
        [InlineData("No")]
        [InlineData("ON")]
        [InlineData("off")]
        [InlineData("NULL")]
        public void ATargetNameThatWouldNotSurviveSqlscYmlIsRefused(string name)
        {
            Assert.NotNull(InitPlan.TargetNameProblem(name));
            var request = Request();
            request.TargetName = name;
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.Contains("target", plan.Problem);
            Assert.Empty(plan.Arguments);
        }

        [Fact]
        public void ATargetNameHasALengthLimit()
        {
            Assert.Null(InitPlan.TargetNameProblem(new string('a', InitPlan.MaxTargetNameLength)));
            Assert.NotNull(InitPlan.TargetNameProblem(new string('a', InitPlan.MaxTargetNameLength + 1)));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("oracle")]
        [InlineData("AZURE_SQL")]
        [InlineData("Azure SQL Database")]
        public void TheKindIsNeverGuessedByThePlan(string kind)
        {
            var plan = NewRepo(Request(kind));
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.Contains("kind", plan.Problem);
            Assert.Empty(plan.Arguments);
        }

        [Fact]
        public void NoValueMayHoldALineBreakOrAControlCharacter()
        {
            // One test over a list, not a theory: a test's name must not carry these characters.
            foreach (var bad in new[] { "\n", "\r", "\r\n", "\t", "\0", "\u001b", "\u2028", "\u2029" })
            {
                Assert.True(InitPlan.HasControlCharacter("a" + bad + "b"));
                var withServer = Request();
                withServer.Server = "example" + bad + "server";
                var withDatabase = Request();
                withDatabase.Database = "Sa" + bad + "les";
                var withTarget = Request();
                withTarget.TargetName = "de" + bad + "v";
                var withFolder = Request();
                withFolder.Folder = Folder + bad + "x";
                foreach (var request in new[] { withServer, withDatabase, withTarget, withFolder })
                {
                    var plan = NewRepo(request);
                    Assert.Equal(InitAction.Invalid, plan.Action);
                    Assert.NotNull(plan.Problem);
                    Assert.Empty(plan.Arguments);
                    Assert.Equal(string.Empty, plan.CommandText);
                }
            }
        }

        [Fact]
        public void OrdinaryTextHasNoControlCharacter()
        {
            Assert.False(InitPlan.HasControlCharacter("My \"odd\" DB's name, with spaces; and - dashes"));
            Assert.False(InitPlan.HasControlCharacter(string.Empty));
            Assert.False(InitPlan.HasControlCharacter(null));
        }

        [Fact]
        public void ANullRequestIsInvalidAndNothingMore()
        {
            var plan = InitPlan.Build(null, path => true);
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.NotNull(plan.Problem);
            Assert.Empty(plan.Arguments);
        }

        // --- a shared checkout database, for a kind that cannot hold the checkout table -----------

        private const string LocksServer = "<server>.database.windows.net";

        private static InitRequest Serverless()
        {
            return new InitRequest
            {
                Server = "<workspace>-ondemand.sql.azuresynapse.net",
                Database = "<database>",
                TargetName = "dev",
                Kind = "synapse_serverless",
                Folder = Folder,
            };
        }

        [Theory]
        [InlineData("synapse_serverless", "Synapse serverless SQL pool")]
        [InlineData("fabric_lakehouse", "Fabric Lakehouse SQL endpoint")]
        public void AKindThatCannotHoldCheckoutsIsInitializedWithAWarning(string kind, string label)
        {
            var request = Serverless();
            request.Kind = kind;
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Initialize, plan.Action);
            Assert.Null(plan.Problem);
            Assert.Equal(
                "No checkout database is configured: a " + label + " cannot hold the checkout table. `sqlsc status` and Refresh work, "
                    + "but Commit will be blocked until `locks: target:` in sqlsc.yml names an Azure SQL, SQL Server or Fabric "
                    + "Warehouse target the whole team can reach (see *Checkout and check-in* in the README).",
                plan.Warning);
            Assert.DoesNotContain("--locks-server", plan.Arguments);
            Assert.DoesNotContain("--locks-database", plan.Arguments);
            Assert.DoesNotContain("--locks-kind", plan.Arguments);
        }

        [Fact]
        public void AKindThatHoldsTablesHasNoWarning()
        {
            foreach (var kind in TargetKinds.All.Where(kind => kind.Tables))
            {
                var plan = NewRepo(Request(kind.Name));
                Assert.Equal(InitAction.Initialize, plan.Action);
                Assert.Null(plan.Warning);
                Assert.DoesNotContain("--locks-server", plan.Arguments);
            }
        }

        [Fact]
        public void AFilledInCheckoutDatabaseBecomesTheLocksArgumentsAndNoWarning()
        {
            var request = Serverless();
            request.LocksServer = " " + LocksServer + " ";
            request.LocksDatabase = " <checkout database> ";
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Initialize, plan.Action);
            Assert.Null(plan.Warning);
            Assert.Equal(
                new[]
                {
                    "init", "--target", "dev", "--kind", "synapse_serverless", "--server", "<workspace>-ondemand.sql.azuresynapse.net",
                    "--database", "<database>", "--auth", "entra",
                    "--locks-server", LocksServer, "--locks-database", "<checkout database>", "--locks-kind", "azure_sql",
                },
                plan.Arguments);
            Assert.EndsWith(" --locks-server " + LocksServer + " --locks-database \"<checkout database>\" --locks-kind azure_sql", plan.CommandText);
        }

        [Fact]
        public void TheCheckoutDatabasesKindIsPassedAndGitInitStaysLast()
        {
            var request = Serverless();
            request.LocksServer = "<server>,1433";
            request.LocksDatabase = "Team Checkouts";
            request.LocksKind = "sql_server";
            request.CreateGitRepo = true;
            var arguments = NewRepo(request).Arguments;
            Assert.Equal("sql_server", arguments[arguments.IndexOf("--locks-kind") + 1]);
            Assert.Equal("Team Checkouts", arguments[arguments.IndexOf("--locks-database") + 1]);
            Assert.Equal("--git-init", arguments.Last());
            Assert.DoesNotContain("--locks-auth", arguments);
            Assert.DoesNotContain("--force", arguments);
        }

        [Theory]
        [InlineData("<server>.database.windows.net", "")]
        [InlineData("<server>.database.windows.net", "   ")]
        [InlineData("<server>.database.windows.net", null)]
        [InlineData("", "<checkout database>")]
        [InlineData(null, "<checkout database>")]
        public void HalfACheckoutDatabaseIsRefused(string server, string database)
        {
            var request = Serverless();
            request.LocksServer = server;
            request.LocksDatabase = database;
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.Contains("both its server and its database", plan.Problem);
            Assert.Empty(plan.Arguments);
            Assert.Null(plan.Warning);
        }

        [Theory]
        [InlineData("synapse_serverless")]
        [InlineData("fabric_lakehouse")]
        [InlineData("oracle")]
        public void ACheckoutDatabaseOfAKindThatCannotHoldATableIsRefused(string locksKind)
        {
            var request = Serverless();
            request.LocksServer = LocksServer;
            request.LocksDatabase = "<checkout database>";
            request.LocksKind = locksKind;
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.Contains("can hold a table", plan.Problem);
            Assert.Empty(plan.Arguments);
        }

        [Fact]
        public void TheCheckoutDatabasesNamesAreCheckedLikeEveryOtherValue()
        {
            foreach (var bad in new[] { "\n", "\r", "\t", "\0", "\u2028" })
            {
                var withServer = Serverless();
                withServer.LocksServer = "example" + bad + "locks";
                withServer.LocksDatabase = "<checkout database>";
                var withDatabase = Serverless();
                withDatabase.LocksServer = LocksServer;
                withDatabase.LocksDatabase = "Check" + bad + "outs";
                foreach (var request in new[] { withServer, withDatabase })
                {
                    var plan = NewRepo(request);
                    Assert.Equal(InitAction.Invalid, plan.Action);
                    Assert.Contains("control character", plan.Problem);
                    Assert.Empty(plan.Arguments);
                }
            }
        }

        [Fact]
        public void TheWorkingTargetCannotBeReplacedByTheDefaultCheckoutTarget()
        {
            var request = Serverless();
            request.TargetName = " checkout-locks ";
            Assert.Equal(InitAction.Initialize, NewRepo(request).Action);
            request.LocksServer = LocksServer;
            request.LocksDatabase = "<checkout database>";
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Invalid, plan.Action);
            Assert.Contains("checkout-locks", plan.Problem);
            Assert.Empty(plan.Arguments);
            Assert.Equal(InitAction.OpenExisting, InitPlan.Build(request, path => true).Action);
        }

        [Fact]
        public void TrimmingDoesNotHideControlCharacters()
        {
            foreach (var change in new Action<InitRequest>[]
            {
                r => r.Server += "\r",
                r => r.Database += "\n",
                r => r.TargetName += "\t",
                r => r.Kind += "\n",
                r => r.Folder += "\t",
                r => r.LocksServer += "\n",
                r => r.LocksDatabase += "\r",
                r => r.LocksKind = "azure_sql\t",
            })
            {
                var request = Serverless();
                request.LocksServer = LocksServer;
                request.LocksDatabase = "<checkout database>";
                change(request);
                Assert.Equal(InitAction.Invalid, NewRepo(request).Action);
            }
        }

        [Fact]
        public void ACheckoutDatabaseBesideAKindThatHoldsTablesIsPassedToo()
        {
            // sqlsc allows it (a team where everyone has their own dev database); the dialog only shows the boxes for a kind that needs them.
            var request = Request();
            request.LocksServer = LocksServer;
            request.LocksDatabase = "<checkout database>";
            var plan = NewRepo(request);
            Assert.Equal(InitAction.Initialize, plan.Action);
            Assert.Contains("--locks-server", plan.Arguments);
            Assert.Null(plan.Warning);
        }

        [Fact]
        public void AnExistingRepoOrAnInvalidPlanCarriesNoWarning()
        {
            Assert.Null(InitPlan.Build(Serverless(), path => true).Warning);
            var request = Serverless();
            request.TargetName = "1dev";
            Assert.Null(NewRepo(request).Warning);
            Assert.Contains("cannot hold the table", InitPlan.CheckoutDatabaseText);
        }

        [Fact]
        public void TheDialogSaysThatInitializeIsLocalOnly()
        {
            Assert.Equal("Initialize SQL Source Control", InitPlan.Title);
            Assert.Contains("does not connect to the database", InitPlan.LocalOnlyText);
            Assert.Contains("already has an sqlsc.yml", InitPlan.ExistingRepoText);
            Assert.Equal("dev", InitPlan.DefaultTargetName);
        }
    }

    /// <summary>Where the dialog's folder browser starts, and whether a folder is already in a Git repository.</summary>
    public class NewRepoFolderTests
    {
        private static readonly string Repo = Path.Combine(Path.GetTempPath(), "repos", "sales");

        [Fact]
        public void TheBrowserStartsInTheSolutionFolderElseBesideTheLastRepo()
        {
            var solution = Path.Combine(Path.GetTempPath(), "solutions", "shop");
            var last = Path.Combine(Repo, "sqlsc.yml");
            Assert.Equal(solution, RepoFolder.NewRepoStartFolder(solution, last));
            Assert.Equal(Path.Combine(Path.GetTempPath(), "repos"), RepoFolder.NewRepoStartFolder(null, last));
            Assert.Equal(Path.Combine(Path.GetTempPath(), "repos"), RepoFolder.NewRepoStartFolder("  ", last));
            Assert.Null(RepoFolder.NewRepoStartFolder(null, null));
            Assert.Null(RepoFolder.NewRepoStartFolder(string.Empty, string.Empty));
        }

        [Fact]
        public void AFolderInOrBelowAGitRepositoryIsInsideOne()
        {
            var head = Path.Combine(Repo, ".git", "HEAD");
            Func<string, bool> exists = path => path == head;
            Assert.True(RepoFolder.IsInsideGitRepo(Repo, exists));
            Assert.True(RepoFolder.IsInsideGitRepo(Repo + Path.DirectorySeparatorChar, exists));
            Assert.True(RepoFolder.IsInsideGitRepo(Path.Combine(Repo, "databases", "sales"), exists));
            Assert.False(RepoFolder.IsInsideGitRepo(Path.Combine(Path.GetTempPath(), "repos", "other"), exists));
            Assert.False(RepoFolder.IsInsideGitRepo(Path.Combine(Path.GetTempPath(), "repos"), exists));
        }

        [Fact]
        public void AGitFileOfAWorktreeOrSubmoduleCountsToo()
        {
            var pointer = Path.Combine(Repo, ".git");
            Assert.True(RepoFolder.IsInsideGitRepo(Path.Combine(Repo, "sales"), path => path == pointer));
        }

        [Fact]
        public void AStrayEmptyGitFolderIsNotARepository()
        {
            // File.Exists is false for a folder, and an empty `.git` folder has no HEAD in it.
            Assert.False(RepoFolder.IsInsideGitRepo(Repo, path => false));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("   ")]
        public void NoFolderIsInsideNothing(string folder)
        {
            Assert.False(RepoFolder.IsInsideGitRepo(folder, path => true));
        }
    }
}
