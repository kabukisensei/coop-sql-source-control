using CoopSqlSourceControl.Core;
using Newtonsoft.Json.Linq;
using Xunit;

namespace CoopSqlSourceControl.Core.Tests
{
    public class StatusReportTests
    {
        private const string View = @"{""action"": ""changed"", ""type"": ""view"", ""schema"": ""dbo"", ""name"": ""v"", ""object"": ""[dbo].[v]"", ""origin"": ""database""}";

        private const string Unread = @"{""complete"": false, ""reasons"": [
            {""kind"": ""catalog_facet_unread"", ""type"": ""procedure"", ""facet"": ""modules"", ""paths"": [""Stored Procedures/dbo.p.sql""], ""detail"": ""SELECT permission was denied""},
            {""kind"": ""catalog_facet_unread"", ""type"": ""procedure"", ""facet"": ""parameters"", ""paths"": [], ""detail"": ""timeout""},
            {""kind"": ""merge_conflict"", ""type"": ""view"", ""path"": ""Views/dbo.vB.sql"", ""detail"": ""the file has merge conflict markers""}]}";

        private static JObject Status(string changes, string completeness)
        {
            return JObject.Parse(@"{""ok"": true, ""changes"": [" + changes + "]"
                + (completeness == null ? string.Empty : @", ""completeness"": " + completeness)
                + @", ""warnings"": [""Views/dbo.vB.sql has merge conflict markers.""]}");
        }

        [Fact]
        public void ACompleteMatchSaysTheRepoMatches()
        {
            var json = Status(string.Empty, @"{""complete"": true, ""reasons"": []}");
            Assert.True(StatusReport.IsComplete(json));
            Assert.StartsWith("The repo matches dev.", StatusReport.Describe("dev", json));
            Assert.Equal(string.Empty, StatusReport.Details(json));
        }

        [Fact]
        public void AnOlderSqlscWithoutCompletenessIsReadAsComplete()
        {
            var json = Status(string.Empty, null);
            Assert.True(StatusReport.IsComplete(json));
            Assert.StartsWith("The repo matches dev.", StatusReport.Describe("dev", json));
        }

        [Fact]
        public void AnIncompleteComparisonWithNoChangesIsNotAMatch()
        {
            var json = Status(string.Empty, Unread);
            var text = StatusReport.Describe("dev", json);
            Assert.False(StatusReport.IsComplete(json));
            Assert.DoesNotContain("matches", text);
            Assert.StartsWith("The comparison with dev is incomplete (1 object type(s) not read, 1 file(s) with an unresolved merge conflict).", text);
            Assert.EndsWith("Views/dbo.vB.sql has merge conflict markers.", text);
        }

        [Fact]
        public void AnIncompleteComparisonWithChangesSaysThereMayBeMore()
        {
            var text = StatusReport.Describe("dev", Status(View, Unread));
            Assert.StartsWith("1 object(s) differ between dev and the repo: 1 to commit. The comparison is incomplete", text);
            Assert.Contains("there may be differences besides the ones listed", text);
        }

        [Fact]
        public void DetailsListEachReasonForOutput()
        {
            var details = StatusReport.Details(Status(string.Empty, Unread)).Split('\n');
            Assert.Equal(new[]
            {
                "The comparison is incomplete (1 object type(s) not read, 1 file(s) with an unresolved merge conflict):",
                "- Stored Procedures/dbo.p.sql: SELECT permission was denied",
                "- procedure: timeout",
                "- Views/dbo.vB.sql: the file has merge conflict markers",
            }, details);
        }

        [Fact]
        public void ANullCompletenessIsReadAsCompleteAndAnIncompleteOneWithoutReasonsIsNot()
        {
            var json = Status(string.Empty, "null");
            Assert.True(StatusReport.IsComplete(json));
            Assert.StartsWith("The repo matches dev.", StatusReport.Describe("dev", json));

            json = Status(string.Empty, @"{""complete"": false}");
            Assert.False(StatusReport.IsComplete(json));
            Assert.StartsWith("The comparison with dev is incomplete (sqlsc gave no reason).", StatusReport.Describe("dev", json));
            Assert.Equal("The comparison is incomplete (sqlsc gave no reason):", StatusReport.Details(json));
        }

        [Fact]
        public void AReasonThisAddInDoesNotKnowStillMakesItIncomplete()
        {
            var json = Status(string.Empty, @"{""complete"": false, ""reasons"": [{""kind"": ""something_new"", ""detail"": ""x""}]}");
            var text = StatusReport.Describe("dev", json);
            Assert.DoesNotContain("matches", text);
            Assert.Contains("(1 other reason(s))", text);
        }
    }
}
