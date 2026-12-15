using CoopSqlSourceControl.Core;
using Newtonsoft.Json.Linq;
using Xunit;

namespace CoopSqlSourceControl.Core.Tests
{
    /// <summary>
    /// What the window shows about the checkouts after a Refresh, from the `checkouts`
    /// object of `sqlsc status --json`.
    /// </summary>
    public class CheckoutsBannerTests
    {
        private const string Denied = "Could not connect to Azure SQL Database 'shared' (<server>.database.windows.net): you are signed in to Azure, but this account cannot open the database '<database>'.";

        private static CheckoutsInfo Read(string checkouts)
        {
            return StatusReport.Checkouts(JObject.Parse("{\"ok\": true, \"checkouts\": " + checkouts + "}"));
        }

        private static CheckoutsBanner Banner(string checkouts)
        {
            return CheckoutsBanner.For(Read(checkouts));
        }

        [Fact]
        public void ReadsStateLockTargetMessageAndCode()
        {
            var found = Read("{\"state\": \"sign_in_required\", \"lock_target\": \"shared\", \"message\": \"Azure needs you to sign in again.\", \"code\": \"AADSTS70043\"}");
            Assert.Equal("sign_in_required", found.State);
            Assert.Equal("shared", found.LockTarget);
            Assert.Equal("Azure needs you to sign in again.", found.Message);
            Assert.Equal("AADSTS70043", found.Code);

            var ok = Read("{\"state\": \"ok\", \"lock_target\": \"dev\", \"message\": null}");
            Assert.Equal("ok", ok.State);
            Assert.Equal("dev", ok.LockTarget);
            Assert.Null(ok.Message);
            Assert.Null(ok.Code);
        }

        [Fact]
        public void ACheckoutBannerReplacesOnlyTheLegacyCheckoutWarning()
        {
            var status = JObject.Parse(@"{""warnings"": [""Other warning."", ""Checkouts could not be read from 'shared': raw driver text""]}");
            Assert.Contains("raw driver text", StatusReport.Describe("dev", status));
            status["checkouts"] = JObject.Parse(@"{""state"": ""access_denied"", ""lock_target"": ""shared"", ""message"": ""Access denied.""}");
            var text = StatusReport.Describe("dev", status);
            Assert.Contains("Other warning.", text);
            Assert.DoesNotContain("raw driver text", text);
            Assert.Contains("Access denied.", CheckoutsBanner.For(StatusReport.Checkouts(status)).Text);
            Assert.Equal(2, ((JArray)status["warnings"]).Count);

            status["warnings"] = new JArray("Checkouts could not be read: missing target");
            status["checkouts"] = JObject.Parse(@"{""state"": ""not_configured""}");
            Assert.DoesNotContain("missing target", StatusReport.Describe("dev", status));
        }

        [Fact]
        public void TheStatesAreTheOnesSqlscWrites()
        {
            Assert.Equal("ok", CheckoutsInfo.Ok);
            Assert.Equal("not_configured", CheckoutsInfo.NotConfigured);
            Assert.Equal("unreachable", CheckoutsInfo.Unreachable);
            Assert.Equal("access_denied", CheckoutsInfo.AccessDenied);
            Assert.Equal("sign_in_required", CheckoutsInfo.SignInRequired);
        }

        [Theory]
        [InlineData("{\"ok\": true}")]
        [InlineData("{\"ok\": true, \"checkouts\": null}")]
        [InlineData("{\"ok\": true, \"checkouts\": \"ok\"}")]
        [InlineData("{\"ok\": true, \"checkouts\": []}")]
        [InlineData("{\"ok\": true, \"checkouts\": 3}")]
        public void AnOlderSqlscWithoutCheckoutsMeansNoBanner(string status)
        {
            Assert.Null(StatusReport.Checkouts(JObject.Parse(status)));
            Assert.Null(CheckoutsBanner.For(StatusReport.Checkouts(JObject.Parse(status))));
            Assert.Null(StatusReport.Checkouts(null));
            Assert.Null(CheckoutsBanner.For(null));
        }

        [Theory]
        [InlineData("{}")]
        [InlineData("{\"state\": null}")]
        [InlineData("{\"state\": \"\"}")]
        [InlineData("{\"state\": 7, \"message\": {\"a\": 1}, \"lock_target\": [\"x\"]}")]
        [InlineData("{\"state\": \"ok\"}")]
        [InlineData("{\"state\": \"ok\", \"lock_target\": \"dev\", \"message\": null}")]
        [InlineData("{\"state\": \"ok\", \"lock_target\": \"dev\", \"message\": \"all read\"}")]
        public void CheckoutsThatWereReadOrSayNothingShowNothing(string checkouts)
        {
            Assert.Null(Banner(checkouts));
        }

        [Theory]
        [InlineData("{\"state\": \"not_configured\", \"lock_target\": null, \"message\": \"'dev' is a Synapse serverless SQL pool and cannot hold the lock table.\"}")]
        [InlineData("{\"state\": \"not_configured\", \"lock_target\": \"nowhere\", \"message\": \"There is no target called 'nowhere'.\"}")]
        [InlineData("{\"state\": \"not_configured\"}")]
        public void NotConfiguredSaysSoAndOffersTheExample(string checkouts)
        {
            var banner = Banner(checkouts);
            Assert.Equal(
                "Checkouts are not set up for this target. You can compare, but Commit is blocked until a shared checkout database is configured.",
                banner.Text);
            Assert.True(banner.OffersCopyExample);
            Assert.False(banner.OffersSignIn);
            Assert.Null(banner.SignInTarget);
        }

        [Fact]
        public void UnreachableShowsTheMessageAndTheLockTargetAndNoButton()
        {
            var banner = Banner("{\"state\": \"unreachable\", \"lock_target\": \"shared\", \"message\": \"Could not connect to Azure SQL Database 'shared': the server did not answer.\"}");
            Assert.Equal(
                "The checkout database (shared) could not be reached, so nobody's checkouts are known and Commit is blocked. "
                    + "Could not connect to Azure SQL Database 'shared': the server did not answer.",
                banner.Text);
            Assert.False(banner.OffersCopyExample);
            Assert.False(banner.OffersSignIn);
        }

        [Fact]
        public void AccessDeniedShowsTheMessageAndNeverASignInButton()
        {
            var banner = Banner("{\"state\": \"access_denied\", \"lock_target\": \"shared\", \"message\": \"" + Denied + "\", \"code\": \"AADSTS70043\"}");
            Assert.StartsWith("The checkout database (shared) refused access, so nobody's checkouts are known and Commit is blocked. ", banner.Text);
            Assert.EndsWith(Denied, banner.Text);
            Assert.False(banner.OffersSignIn, "signed in already: another sign-in cannot help, and offering one would be a loop");
            Assert.Null(banner.SignInTarget);
            Assert.False(banner.OffersCopyExample);
        }

        [Theory]
        [InlineData("AADSTS70043", "shared: Azure needs you to sign in again (AADSTS70043).")]
        [InlineData(null, "shared: Azure needs you to sign in again.")]
        public void SignInRequiredOffersTheSignInForTheLockTarget(string code, string expected)
        {
            var banner = Banner("{\"state\": \"sign_in_required\", \"lock_target\": \"shared\", \"message\": \"Run sqlsc sign-in.\""
                + (code == null ? string.Empty : ", \"code\": \"" + code + "\"") + "}");
            Assert.True(banner.OffersSignIn);
            Assert.Equal("shared", banner.SignInTarget);
            Assert.False(banner.OffersCopyExample);
            Assert.StartsWith("Checkouts are kept in shared. " + expected, banner.Text);
            // The same words as the prompt for a working database, so the two read alike.
            Assert.EndsWith(SignInPolicy.Prompt("shared", code), banner.Text);
        }

        [Fact]
        public void TheSignInIsARefreshSoItIsRetriedOnceAndOnlyOnce()
        {
            // The window offers the banner's sign-in as a Refresh: the one operation run again, once.
            Assert.True(SignInPolicy.MayRunAgain(Operations.Refresh, false));
            Assert.False(SignInPolicy.MayRunAgain(Operations.Refresh, true));
            Assert.False(SignInPolicy.MayRunAgain(Operations.Commit, false));
        }

        [Fact]
        public void SignInRequiredWithoutALockTargetHasNothingToSignInFor()
        {
            var banner = Banner("{\"state\": \"sign_in_required\", \"message\": \"Azure needs a sign-in.\"}");
            Assert.False(banner.OffersSignIn);
            Assert.Contains("needs a new Azure sign-in", banner.Text);
            Assert.EndsWith("Azure needs a sign-in.", banner.Text);
        }

        [Fact]
        public void AStateThisAddInDoesNotKnowShowsSqlscsOwnWordsAndNoButton()
        {
            var banner = Banner("{\"state\": \"quota_exceeded\", \"lock_target\": \"shared\", \"message\": \"The checkout database is over its quota.\"}");
            Assert.Equal("Checkouts could not be read (quota_exceeded). The checkout database is over its quota.", banner.Text);
            Assert.False(banner.OffersSignIn);
            Assert.False(banner.OffersCopyExample);
            Assert.Null(Banner("{\"state\": \"quota_exceeded\"}"));
        }

        [Fact]
        public void NoBannerEverOffersForceOrASignInForARefusal()
        {
            var states = new[] { "ok", "not_configured", "unreachable", "access_denied", "sign_in_required", "something_new" };
            foreach (var state in states)
            {
                var banner = Banner("{\"state\": \"" + state + "\", \"lock_target\": \"shared\", \"message\": \"Why.\"}");
                if (banner == null)
                {
                    continue;
                }

                Assert.DoesNotContain("--force", banner.Text);
                Assert.Equal(state == "sign_in_required", banner.OffersSignIn);
                Assert.Equal(state == "not_configured", banner.OffersCopyExample);
            }
        }

        [Fact]
        public void TheExampleIsYamlWithPlaceholdersAndNoRealName()
        {
            var example = CheckoutsBanner.ExampleYaml;
            Assert.Contains("locks:\n  target: checkout-locks\n", example);
            Assert.Contains("targets:\n  checkout-locks:\n    kind: azure_sql\n", example);
            Assert.Contains("    server: <server>.database.windows.net\n", example);
            Assert.Contains("    database: <database>\n", example);
            Assert.Contains("    auth: entra\n", example);
            Assert.Contains("Do not add a second `targets:`", example);
            Assert.DoesNotContain("\t", example);
            Assert.DoesNotContain("--force", example);
        }
    }
}
