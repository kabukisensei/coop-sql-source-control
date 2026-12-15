using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using CoopSqlSourceControl.Core;
using Newtonsoft.Json.Linq;
using Xunit;

namespace CoopSqlSourceControl.Core.Tests
{
    public class ConfigEditTests
    {
        private static readonly string Before = new string('a', 64);
        private static readonly string After = new string('b', 64);

        private static TargetPlan Plan(bool checkout = false) =>
            new TargetPlan("extra", "azure_sql", "<server>", "<database>", checkout);

        private static CliResult Preview(bool checkout = false)
        {
            var doc = new JObject
            {
                ["ok"] = true, ["written"] = false, ["line"] = 4,
                ["proposal"] = "  extra:\n    kind: azure_sql\n", ["revision"] = Before,
            };
            if (checkout)
            {
                doc["checkout"] = new JObject
                {
                    ["proposal"] = "locks:\n  target: extra\n", ["line"] = 3, ["revision"] = After,
                };
            }

            return CliResult.FromOutput(0, doc.ToString(), "");
        }

        [Theory]
        [InlineData(false, "<server>", "<database>", false)]
        [InlineData(true, null, "<database>", false)]
        [InlineData(true, "  ", "<database>", false)]
        [InlineData(true, "<server>", null, false)]
        [InlineData(true, "tcp:<SERVER>", "<DATABASE>", false)]
        [InlineData(true, "<server>", "<other>", true)]
        [InlineData(true, "<other>", "<database>", true)]
        [InlineData(true, "<server>\\other", "<database>", true)]
        public void OfferDependsOnFolderAndEndpoint(bool exists, string server, string database, bool expected)
        {
            var list = CliResult.FromOutput(0,
                "{'ok':true,'targets':[{'name':'dev','server':'<server>','database':'<database>'}]}", "");
            Assert.Equal(expected, RepoActions.CanAdd(exists, server, database, list));
        }

        [Theory]
        [InlineData("{'ok':false}")]
        [InlineData("{'ok':true}")]
        [InlineData("{'ok':true,'targets':[{'problem':'unreadable'}]}")]
        [InlineData("{'ok':true,'targets':[{'server':'(not looked up)','database':'<database>'}]}")]
        public void NeverGuessThatAnUnreadableListIsEmpty(string json)
        {
            Assert.False(RepoActions.CanAdd(true, "<server>", "<database>", CliResult.FromOutput(0, json, "")));
        }

        [Theory]
        [InlineData("not_configured", null, false, true)]
        [InlineData("not_configured", "missing", true, false)]
        [InlineData("ok", "dev", false, true)]
        [InlineData("ok", "dev", true, false)]
        [InlineData("access_denied", "dev", false, true)]
        [InlineData("unreachable", "dev", false, true)]
        [InlineData("unreachable", "shared", true, false)]
        [InlineData("access_denied", "shared", true, false)]
        [InlineData("sign_in_required", "shared", true, false)]
        public void OnlyAnUnsetCheckoutHostCanBeConfigured(string state, string name, bool configured, bool expected)
        {
            var doc = new JObject
            {
                ["checkouts"] = new JObject
                {
                    ["state"] = state, ["lock_target"] = name, ["configured"] = configured,
                    ["kind"] = "azure_sql", ["server"] = "<server>", ["database"] = "<database>",
                },
            };
            var info = StatusReport.Checkouts(doc);
            Assert.Equal(expected, RepoActions.CanSetCheckout(info));
            Assert.Contains(state, RepoActions.Describe(info));
            Assert.Contains("azure_sql / <server> / <database>", RepoActions.Describe(info));
            Assert.Equal(!expected, RepoActions.Describe(info).Contains("Edit sqlsc.yml"));
            Assert.False(RepoActions.CanSetCheckout(null));
        }

        [Fact]
        public void ArgumentsAreSeparateAndPreviewDoesNotWrite()
        {
            var plan = new TargetPlan("extra", "sql_server", "<server>", "<checkout database>", true);
            Assert.Equal(new[] { "targets", "add", "extra", "--kind", "sql_server", "--server", "<server>",
                "--database", "<checkout database>", "--preview-locks" }, plan.AddArguments());
            Assert.Equal(new[] { "locks", "set-target", "extra" }, TargetPlan.LocksArguments("extra"));
            Assert.DoesNotContain("--preview-locks", Plan().AddArguments());
            Assert.DoesNotContain("--write", Plan().AddArguments());
            Assert.Equal(new[] { "--write", "--if-unchanged", Before }, plan.AddArguments(Before).TakeLast(3));
            Assert.Equal(new[] { "--write", "--if-unchanged", After }, TargetPlan.LocksArguments("extra", After).TakeLast(3));
            Assert.Equal(new[] { "--locks-name", "extra" }, plan.InitLocksArguments("dev").TakeLast(2));
            Assert.Throws<ArgumentException>(() => plan.InitLocksArguments("extra"));
            Assert.Throws<ArgumentException>(() => new TargetPlan("extra", "fabric_lakehouse", "<server>", "<database>", true));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData(" ")]
        [InlineData("x\r")]
        [InlineData("x\n")]
        [InlineData("\tvalue")]
        [InlineData("x\0y")]
        [InlineData("x\u2028")]
        public void ValuesMustBeNonemptyAndFreeOfControls(string bad)
        {
            Assert.Throws<ArgumentException>(() => TargetPlan.LocksArguments(bad));
            Assert.Throws<ArgumentException>(() => new TargetPlan(bad, "azure_sql", "<server>", "<database>", false));
            Assert.Throws<ArgumentException>(() => new TargetPlan("extra", bad, "<server>", "<database>", false));
            Assert.Throws<ArgumentException>(() => new TargetPlan("extra", "azure_sql", bad, "<database>", false));
            Assert.Throws<ArgumentException>(() => new TargetPlan("extra", "azure_sql", "<server>", bad, true));
            Assert.Throws<ArgumentException>(() => Plan().AddArguments(bad ?? "invalid"));
            Assert.Throws<ArgumentException>(() => TargetPlan.LocksArguments("extra", bad ?? "invalid"));
        }

        [Theory]
        [InlineData("true", "db-true")]
        [InlineData("123 records", "db-123-records")]
        [InlineData("<database>", "database")]
        [InlineData("...", "dev")]
        public void DatabaseGivesAValidDefault(string database, string expected)
        {
            Assert.Equal(expected, RepoActions.SuggestedName(database));
            Assert.Null(InitPlan.TargetNameProblem(RepoActions.SuggestedName(database + new string('x', 90))));
        }

        [Fact]
        public void RefusalKeepsCopyableYamlButCannotWrite()
        {
            var refused = CliResult.FromOutput(2,
                "{'ok':false,'written':false,'line':2,'proposal':'  extra: {}','error':{'kind':'config','message':'flow style'}}", "");
            var flow = new EditFlow(Plan(), refused);
            Assert.Equal("  extra: {}", flow.Yaml);
            Assert.Equal("flow style", flow.Problem);
            Assert.False(flow.CanConfirm);
            Assert.False(new EditFlow(Plan(true), Preview()).CanConfirm);
            Assert.False(new EditFlow(Plan(), null).CanConfirm);
            var invalid = Preview();
            invalid.Json["written"] = "false";
            Assert.False(new EditFlow(Plan(), invalid).CanConfirm);
            invalid.Json["written"] = true;
            Assert.True(EditProposal.Read(invalid).Written);
            Assert.False(new EditFlow(Plan(), invalid).CanConfirm);
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public async Task OnlyConfirmationCanWriteAndItIsConsumedOnce(bool checkout)
        {
            var calls = new List<string>();
            var flow = new EditFlow(Plan(checkout), Preview(checkout));
            Assert.True(flow.CanConfirm);
            Assert.Contains("Line 4", flow.Location);
            Assert.Equal(checkout, flow.Yaml.Contains("target: extra"));
            Task<CliResult> Written(string command)
            {
                calls.Add(command);
                return Task.FromResult(CliResult.FromOutput(0, "{'ok':true,'written':true}", ""));
            }

            Task<CliResult> Add(TargetPlan plan, string revision, CancellationToken token) =>
                Written(string.Join(" ", plan.AddArguments(revision)));
            Task<CliResult> Set(string name, string revision, CancellationToken token) =>
                Written(string.Join(" ", TargetPlan.LocksArguments(name, revision)));

            Assert.NotNull(await flow.ApplyAsync(false, Add, Set, CancellationToken.None));
            Assert.Empty(calls);
            Assert.Null(await flow.ApplyAsync(true, Add, Set, CancellationToken.None));
            Assert.NotNull(await flow.ApplyAsync(true, Add, Set, CancellationToken.None));
            Assert.Equal(checkout ? 2 : 1, calls.Count);
            Assert.EndsWith("--write --if-unchanged " + Before, calls[0]);
            if (checkout)
            {
                Assert.Equal("locks set-target extra --write --if-unchanged " + After, calls[1]);
            }
        }

        [Theory]
        [InlineData(true)]
        [InlineData(false)]
        public async Task AFailedStepStopsTheFlowAndSaysWhetherTheTargetWasAdded(bool firstSucceeded)
        {
            var flow = new EditFlow(Plan(true), Preview(true));
            var failed = new CliResult(2, null, "config", "File changed.");
            var added = CliResult.FromOutput(0, "{'ok':true,'written':true}", "");
            var attempted = false;
            var problem = await flow.ApplyAsync(true, (plan, revision, token) => Task.FromResult(firstSucceeded ? added : failed),
                (name, revision, token) => { attempted = true; return Task.FromResult(failed); }, CancellationToken.None);
            Assert.Equal(firstSucceeded, attempted);
            Assert.Contains("File changed.", problem);
            Assert.Equal(firstSucceeded, problem.Contains("target was added"));
            Assert.False(flow.CanConfirm);
        }
    }
}
