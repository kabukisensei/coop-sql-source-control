using System;
using System.IO;
using System.Linq;
using CoopSqlSourceControl.Core;
using Xunit;

namespace CoopSqlSourceControl.Core.Tests
{
    /// <summary>The decisions behind the right-click entry in Object Explorer (SSMS 22 only).</summary>
    public class ObjectExplorerSupportTests
    {
        private const string Sales = "Server[@Name='example-server.database.windows.net']/Database[@Name='Sales']";

        [Fact]
        public void TheEntrySaysWhatTheDialogIsCalled()
        {
            Assert.Equal("Initialize SQL Source Control...", ObjectExplorerSupport.MenuText);
            Assert.Equal(InitPlan.Title + "...", ObjectExplorerSupport.MenuText);
            Assert.Equal(
                "Microsoft.SqlServer.Management.UI.VSIntegration.ObjectExplorer.IObjectExplorerService",
                ObjectExplorerSupport.ServiceTypeName);
            Assert.Equal("INodeInformation", ObjectExplorerSupport.NodeTypeName);
            Assert.NotEqual(ObjectExplorerSupport.MenuItemName, ObjectExplorerSupport.SeparatorName);
        }

        [Theory]
        [InlineData("Ssms", 22, 22, 18)]
        [InlineData("ssms", 22, null, null)]
        [InlineData("SSMS", null, 22, null)]
        [InlineData(" Ssms ", null, null, 18)]
        [InlineData("Ssms", 1, 1, 18)]
        [InlineData("Ssms", 22, 21, 17)]
        public void Ssms22IsTheHostWhateverReadingSaysSo(string process, int? file, int? product, int? shell)
        {
            Assert.True(ObjectExplorerSupport.IsSupportedHost(process, file, product, shell));
        }

        [Theory]
        [InlineData("Ssms", 21, 21, 17)]
        [InlineData("Ssms", 20, 20, 15)]
        [InlineData("Ssms", 23, 23, 19)]
        [InlineData("Ssms", null, null, null)]
        [InlineData("devenv", 22, 22, 18)]
        [InlineData("devenv", 18, 18, 18)]
        [InlineData("ssms2", 22, 22, 18)]
        [InlineData("", 22, 22, 18)]
        [InlineData(null, 22, 22, 18)]
        public void NoOtherHostGetsTheEntry(string process, int? file, int? product, int? shell)
        {
            Assert.False(ObjectExplorerSupport.IsSupportedHost(process, file, product, shell));
            var said = ObjectExplorerSupport.UnsupportedHostText(process, file, product, shell);
            Assert.Contains("is for SSMS 22 only", said);
            Assert.Contains("the entry was not added", said);
            Assert.EndsWith(ObjectExplorerSupport.Fallback, said);
            Assert.DoesNotContain("\n", said);
        }

        [Fact]
        public void TheLineForAHostSaysWhatWasRead()
        {
            var said = ObjectExplorerSupport.UnsupportedHostText("Ssms", 21, null, 17);
            Assert.Contains("This is Ssms (file version 21, product version not known, shell version 17)", said);
        }

        [Theory]
        [InlineData("18.0.11205.157 D18.0", 18)]
        [InlineData("17.14.36310.24 D17.14", 17)]
        [InlineData("18", 18)]
        [InlineData(" 18.0 ", 18)]
        [InlineData("22.1.0", 22)]
        public void ReadsTheFirstNumberOfAVersion(string version, int expected)
        {
            Assert.Equal(expected, ObjectExplorerSupport.MajorOf(version));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("  ")]
        [InlineData("v18.0")]
        [InlineData("D18.0")]
        [InlineData(".18")]
        [InlineData("-18.0")]
        [InlineData("99999999999999999999.0")]
        public void AVersionWithNoNumberInFrontHasNoMajor(string version)
        {
            Assert.Null(ObjectExplorerSupport.MajorOf(version));
        }

        [Fact]
        public void ItLooksForObjectExplorerForAboutTenMinutesThenGivesUp()
        {
            Assert.Equal(TimeSpan.FromSeconds(3), ObjectExplorerSupport.DelayBefore(0));
            Assert.Equal(TimeSpan.FromSeconds(2), ObjectExplorerSupport.DelayBefore(1));
            Assert.Null(ObjectExplorerSupport.DelayBefore(-1));

            var total = TimeSpan.Zero;
            var attempts = 0;
            for (var attempt = 0; attempt < 10000; attempt++)
            {
                var delay = ObjectExplorerSupport.DelayBefore(attempt);
                if (delay == null)
                {
                    break;
                }

                Assert.True(delay.Value >= TimeSpan.FromSeconds(2), "a look every few seconds at most: SSMS must not notice it");
                total += delay.Value;
                attempts++;
            }

            Assert.InRange(attempts, 20, 200);
            Assert.InRange(total.TotalMinutes, 5, 15);
            // Once it has given up it stays given up.
            Assert.Null(ObjectExplorerSupport.DelayBefore(attempts));
            Assert.Null(ObjectExplorerSupport.DelayBefore(attempts + 1000));
        }

        [Fact]
        public void OneSelectedUserDatabaseGetsTheEntry()
        {
            string server;
            string database;
            Assert.True(ObjectExplorerSupport.OffersInitialize(1, "Server/Database", Sales, out server, out database));
            Assert.Equal("example-server.database.windows.net", server);
            Assert.Equal("Sales", database);
        }

        [Theory]
        [InlineData(0, "Server/Database", Sales)]
        [InlineData(2, "Server/Database", Sales)]
        [InlineData(-1, "Server/Database", Sales)]
        [InlineData(1, "Server", "Server[@Name='example-server.database.windows.net']")]
        [InlineData(1, "Server/Database/Table", Sales + "/Table[@Name='Order' and @Schema='dbo']")]
        [InlineData(1, "Server/Database", "Server[@Name='S']/Database[@Name='master']")]
        [InlineData(1, "Server/Database", "Server[@Name='S']/Database[@Name='TempDB']")]
        [InlineData(1, "Server/Database", null)]
        [InlineData(1, null, Sales)]
        [InlineData(1, "Server/Database", "not a urn")]
        [InlineData(1, "Server/Database", "Server[@Name='S']/Database[@Name='Sales'")]
        public void NothingElseGetsTheEntry(int selected, string urnPath, string context)
        {
            string server;
            string database;
            Assert.False(ObjectExplorerSupport.OffersInitialize(selected, urnPath, context, out server, out database));
            Assert.Null(server);
            Assert.Null(database);
        }

        [Fact]
        public void TheLineForSomethingUnexpectedNamesTheReasonAndTheWayOut()
        {
            var said = ObjectExplorerSupport.NotAttachedText("the Object Explorer service has no Tree property");
            Assert.Contains("could not be set up (the Object Explorer service has no Tree property)", said);
            Assert.EndsWith(ObjectExplorerSupport.Fallback, said);
            Assert.Contains("no reason known", ObjectExplorerSupport.NotAttachedText(null));
        }

        // --- the extension's side, read as source (it needs SSMS to compile and run) --------------

        private static string ExtensionFile(string name)
        {
            for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder != null; folder = folder.Parent)
            {
                var path = Path.Combine(folder.FullName, "Extension", name);
                if (File.Exists(path))
                {
                    return File.ReadAllText(path);
                }
            }

            throw new FileNotFoundException("ssms/Extension/" + name + " was not found above " + AppContext.BaseDirectory);
        }

        private static string WithoutComments(string source)
        {
            return string.Join("\n", source.Split('\n').Where(line => !line.TrimStart().StartsWith("//", StringComparison.Ordinal)));
        }

        /// <summary>
        /// CI builds the add-in with the Visual Studio SDK alone: an SSMS assembly in the
        /// project, or an SSMS namespace in the code, would not build there.
        /// </summary>
        [Fact]
        public void NothingInTheExtensionNamesAnSsmsAssemblyAtCompileTime()
        {
            var project = ExtensionFile("CoopSqlSourceControl.Extension.csproj");
            Assert.DoesNotContain("SqlWorkbench", project);
            Assert.DoesNotContain("Microsoft.SqlServer", project);
            Assert.DoesNotContain("SqlPackageBase", project);
            foreach (var name in new[] { "ObjectExplorerHook.cs", "SqlSourceControlPackage.cs", "SourceControlControl.xaml.cs", "InitDialog.xaml.cs" })
            {
                var code = WithoutComments(ExtensionFile(name));
                Assert.DoesNotContain("using Microsoft.SqlServer", code);
                Assert.DoesNotContain("Microsoft.SqlServer.", code);
                Assert.DoesNotContain("IObjectExplorerService", code);
                Assert.DoesNotContain("INodeInformation", code);
            }
        }

        [Fact]
        public void TheHookAsksCoreForEveryDecisionAndIsTheOnlyPlaceThatReflects()
        {
            var hook = WithoutComments(ExtensionFile("ObjectExplorerHook.cs"));
            Assert.Contains("ObjectExplorerSupport.ServiceTypeName", hook);
            Assert.Contains("ObjectExplorerSupport.OffersInitialize(", hook);
            Assert.Contains("ObjectExplorerSupport.DelayBefore(", hook);
            Assert.Contains("ObjectExplorerSupport.MenuText", hook);
            Assert.Contains("menu.Items.ContainsKey(ObjectExplorerSupport.MenuItemName)", hook);
            Assert.Contains("ContextMenuStripChanged += OnContextMenuChanged", hook);
            // No file, process or network use where a right-click is being handled.
            foreach (var slow in new[] { "File.", "Directory.", "Process.", "Thread.Sleep", ".Wait(", ".Result", "HttpClient", "SqlConnection" })
            {
                Assert.DoesNotContain(slow, hook);
            }

            foreach (var name in new[] { "SqlSourceControlPackage.cs", "SourceControlControl.xaml.cs", "InitDialog.xaml.cs" })
            {
                var code = WithoutComments(ExtensionFile(name));
                Assert.DoesNotContain("System.Reflection", code);
                Assert.DoesNotContain("BindingFlags", code);
                Assert.DoesNotContain("ContextMenuStrip", code);
            }
        }

        [Fact]
        public void ThePackageLoadsInTheBackgroundAndChecksTheHostBeforeHooking()
        {
            var package = WithoutComments(ExtensionFile("SqlSourceControlPackage.cs"));
            Assert.Contains("AllowsBackgroundLoading = true", package);
            Assert.Contains("[ProvideAutoLoad(UIContextGuids80.NoSolution, PackageAutoLoadFlags.BackgroundLoad)]", package);
            Assert.DoesNotContain("PackageAutoLoadFlags.None", package);
            Assert.Contains("_ = JoinableTaskFactory.RunAsync(HookObjectExplorerAsync);", package);
            Assert.True(
                package.IndexOf("ObjectExplorerSupport.IsSupportedHost(", StringComparison.Ordinal)
                    < package.IndexOf("new ObjectExplorerHook(", StringComparison.Ordinal),
                "the host is checked before anything of SSMS is touched");
            Assert.True(package.IndexOf("ObjectExplorerSupport.IsSupportedHost(", StringComparison.Ordinal) > 0);
        }
    }
}
