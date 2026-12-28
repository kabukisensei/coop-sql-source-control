using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.RegularExpressions;
using CoopSqlSourceControl.Core;
using Xunit;

namespace CoopSqlSourceControl.Core.Tests
{
    /// <summary>What CliResult reads from sqlsc's JSON error since it says why a database could not be opened.</summary>
    public class SignInErrorTests
    {
        private static string Error(string kind, string code, string target, string action)
        {
            return "{\"ok\": false, \"error\": {\"kind\": \"" + kind + "\", \"message\": \"It could not be opened.\""
                + (code == null ? string.Empty : ", \"code\": \"" + code + "\"")
                + (target == null ? string.Empty : ", \"target\": \"" + target + "\"")
                + (action == null ? string.Empty : ", \"action\": \"" + action + "\"")
                + "}}";
        }

        [Theory]
        [InlineData("sign_in_required", "AADSTS70043", "dev", "sign_in")]
        [InlineData("sign_in_required", null, "dev", "sign_in")]
        [InlineData("azure_cli_unavailable", null, "dev", null)]
        [InlineData("database_access_denied", null, "dev", null)]
        [InlineData("sign_in_cancelled", null, "dev", null)]
        [InlineData("sign_in_cancelled", "timeout", "dev", null)]
        [InlineData("connect", "AADSTS53003", "locks", null)]
        public void ReadsTheKindCodeTargetAndAction(string kind, string code, string target, string action)
        {
            var result = CliResult.FromOutput(2, Error(kind, code, target, action), string.Empty);
            Assert.False(result.Ok);
            Assert.Equal(2, result.ExitCode);
            Assert.Equal(kind, result.ErrorKind);
            Assert.Equal("It could not be opened.", result.ErrorMessage);
            Assert.Equal(code, result.ErrorCode);
            Assert.Equal(target, result.ErrorTarget);
            Assert.Equal(action, result.ErrorAction);
        }

        [Fact]
        public void TheKindsAreTheOnesSqlscWrites()
        {
            Assert.Equal("sign_in_required", ErrorKinds.SignInRequired);
            Assert.Equal("sign_in_cancelled", ErrorKinds.SignInCancelled);
            Assert.Equal("azure_cli_unavailable", ErrorKinds.AzureCliUnavailable);
            Assert.Equal("database_access_denied", ErrorKinds.DatabaseAccessDenied);
            Assert.Equal("cancelled", ErrorKinds.Cancelled);
        }

        [Fact]
        public void AnOlderSqlscsErrorHasNoCodeTargetOrAction()
        {
            var result = CliResult.FromOutput(2, "{\"ok\": false, \"error\": {\"kind\": \"connect\", \"message\": \"Sign in failed.\"}}", string.Empty);
            Assert.False(result.Ok);
            Assert.Equal("connect", result.ErrorKind);
            Assert.Equal("Sign in failed.", result.ErrorMessage);
            Assert.Null(result.ErrorCode);
            Assert.Null(result.ErrorTarget);
            Assert.Null(result.ErrorAction);
            Assert.False(SignInPolicy.OffersSignIn(result.ErrorKind));
        }

        [Fact]
        public void AnErrorWithNothingInItIsStillRead()
        {
            var result = CliResult.FromOutput(2, "{\"ok\": false, \"error\": {}}", string.Empty);
            Assert.False(result.Ok);
            Assert.Null(result.ErrorKind);
            Assert.Null(result.ErrorMessage);
            Assert.Null(result.ErrorCode);
            Assert.Null(result.ErrorTarget);
            Assert.Null(result.ErrorAction);
        }

        [Fact]
        public void FieldsOfAnUnexpectedShapeAreNullNotAnException()
        {
            var json = "{\"ok\": false, \"error\": {\"kind\": \"sign_in_required\", \"message\": \"m\", "
                + "\"code\": null, \"target\": {\"name\": \"dev\"}, \"action\": [\"sign_in\"]}}";
            var result = CliResult.FromOutput(2, json, string.Empty);
            Assert.Equal("sign_in_required", result.ErrorKind);
            Assert.Null(result.ErrorCode);
            Assert.Null(result.ErrorTarget);
            Assert.Null(result.ErrorAction);

            var blank = CliResult.FromOutput(2, "{\"ok\": false, \"error\": {\"kind\": \"connect\", \"message\": \"m\", \"code\": \"  \", \"target\": \"\"}}", string.Empty);
            Assert.Null(blank.ErrorCode);
            Assert.Null(blank.ErrorTarget);

            var number = CliResult.FromOutput(2, "{\"ok\": false, \"error\": {\"kind\": \"connect\", \"message\": \"m\", \"code\": 70043}}", string.Empty);
            Assert.Equal("70043", number.ErrorCode);
        }

        [Fact]
        public void ASuccessAndACrashHaveNoErrorDetails()
        {
            var ok = CliResult.FromOutput(0, "{\"ok\": true}", string.Empty);
            Assert.Null(ok.ErrorKind);
            Assert.Null(ok.ErrorCode);
            Assert.Null(ok.ErrorTarget);
            Assert.Null(ok.ErrorAction);

            var crash = CliResult.FromOutput(1, string.Empty, "Error: No such command 'sign-in'.");
            Assert.Equal("crash", crash.ErrorKind);
            Assert.Null(crash.ErrorCode);
            Assert.Null(crash.ErrorTarget);
        }

        [Fact]
        public void TheShortConstructorStillWorks()
        {
            var cancelled = new CliResult(-1, null, "cancelled", "Cancelled.");
            Assert.Equal("cancelled", cancelled.ErrorKind);
            Assert.Equal("Cancelled.", cancelled.ErrorMessage);
            Assert.Null(cancelled.ErrorCode);
            Assert.Null(cancelled.ErrorTarget);
            Assert.Null(cancelled.ErrorAction);
            Assert.False(cancelled.Ok);
        }

        [Fact]
        public void SignInRunsSignInForTheTargetWithJson()
        {
            Assert.Equal(new[] { "sign-in", "--target", "dev", "--json" }, SqlscClient.SignInCommand("dev"));
            var args = SqlscRunner.Arguments(@"C:\r\sqlsc.yml", SqlscClient.SignInCommand("my target"));
            Assert.Equal(new[] { "--json", "--config", @"C:\r\sqlsc.yml", "sign-in", "--target", "my target", "--json" }, args);
            Assert.DoesNotContain("logout", string.Join(" ", args));
        }
    }

    /// <summary>The rules for what the window does around a sign-in (SignInPolicy), as a table.</summary>
    public class SignInPolicyTests
    {
        private const string Verified = "{\"ok\": true, \"target\": \"dev\", \"tenant_id\": null, \"verified\": true, \"expires_on\": \"2100-01-01T00:00:00Z\"}";

        /// <summary>Every operation of the window that changes the repo, the lock table or the database.</summary>
        private static readonly string[] WriteNames =
        {
            "Commit", "Get latest", "Check out", "Check in", "Undo checkout", "Release", "Track rows", "Deploy",
        };

        /// <summary>Reads that are not Refresh, and names the policy has never heard of.</summary>
        private static readonly string[] OtherNames = { "Diff", "Open repo", "Something added later", "refresh", " Refresh", "", null };

        public static IEnumerable<object[]> Writes()
        {
            return WriteNames.Select(name => new object[] { name });
        }

        public static IEnumerable<object[]> EverythingButRefresh()
        {
            return WriteNames.Concat(OtherNames).Select(name => new object[] { name });
        }

        public static IEnumerable<object[]> Everything()
        {
            return new[] { Operations.Refresh }.Concat(WriteNames).Concat(OtherNames).Select(name => new object[] { name });
        }

        private static CliResult SignedIn()
        {
            return CliResult.FromOutput(0, Verified, string.Empty);
        }

        private static CliResult Failed(string kind, string code, string message)
        {
            return new CliResult(2, Newtonsoft.Json.Linq.JObject.Parse("{\"ok\": false}"), kind, message, code, "dev", null);
        }

        // --- when a command fails: is the button offered? -----------------------------------

        [Theory]
        [InlineData("sign_in_required", true)]
        [InlineData("database_access_denied", false)]
        [InlineData("azure_cli_unavailable", false)]
        [InlineData("sign_in_cancelled", false)]
        [InlineData("connect", false)]
        [InlineData("config", false)]
        [InlineData("cancelled", false)]
        [InlineData("crash", false)]
        [InlineData("timeout", false)]
        [InlineData("SIGN_IN_REQUIRED", false)]
        [InlineData("", false)]
        [InlineData(null, false)]
        public void OnlySignInRequiredOffersTheButton(string errorKind, bool offered)
        {
            Assert.Equal(offered, SignInPolicy.OffersSignIn(errorKind));
        }

        [Fact]
        public void ThePromptNamesTheTargetAndTheEntraCode()
        {
            Assert.Equal(
                "dev: Azure needs you to sign in again (AADSTS70043). Click Sign in to Azure and finish the prompt that opens; nothing was changed.",
                SignInPolicy.Prompt("dev", "AADSTS70043"));
            Assert.Equal(
                "dev: Azure needs you to sign in again. Click Sign in to Azure and finish the prompt that opens; nothing was changed.",
                SignInPolicy.Prompt("dev", null));
            Assert.StartsWith("dev: Azure needs you to sign in again. ", SignInPolicy.Prompt("dev", "  "));
            Assert.StartsWith("This database: Azure needs you to sign in again", SignInPolicy.Prompt(null, null));
            Assert.Contains("dev", SignInPolicy.Waiting("dev"));
            Assert.Contains("Cancel", SignInPolicy.Waiting("dev"));
        }

        // --- after a sign-in that worked -------------------------------------------------------

        [Fact]
        public void RefreshIsRunAgainOnceAfterASignIn()
        {
            var first = SignInPolicy.After("dev", Operations.Refresh, SignedIn(), false);
            Assert.True(first.RetryRefresh);
            Assert.False(first.OfferSignIn);
            Assert.Null(first.Message);

            var second = SignInPolicy.After("dev", Operations.Refresh, SignedIn(), true);
            Assert.False(second.RetryRefresh);
            Assert.False(second.OfferSignIn);
            Assert.Equal("Signed in to Azure for dev. Press Refresh to compare again.", second.Message);

            Assert.True(SignInPolicy.MayRunAgain(Operations.Refresh, false));
            Assert.False(SignInPolicy.MayRunAgain(Operations.Refresh, true));
        }

        [Theory]
        [MemberData(nameof(Writes))]
        public void AWriteIsNeverRunAgainAndTheUserIsToldToRunIt(string operation)
        {
            foreach (var alreadyRetried in new[] { false, true })
            {
                Assert.False(SignInPolicy.MayRunAgain(operation, alreadyRetried));
                var done = SignInPolicy.After("dev", operation, SignedIn(), alreadyRetried);
                Assert.False(done.RetryRefresh);
                Assert.False(done.OfferSignIn);
                Assert.Equal("Signed in to Azure for dev. " + operation + " was not run again; run it again when you are ready.", done.Message);
            }
        }

        [Theory]
        [MemberData(nameof(EverythingButRefresh))]
        public void NothingButRefreshIsEverRunAgain(string operation)
        {
            Assert.False(SignInPolicy.MayRunAgain(operation, false));
            Assert.False(SignInPolicy.MayRunAgain(operation, true));
            var done = SignInPolicy.After("dev", operation, SignedIn(), false);
            Assert.False(done.RetryRefresh);
            Assert.StartsWith("Signed in to Azure for dev. ", done.Message);
            Assert.Contains("again", done.Message);
        }

        [Fact]
        public void TheTableNamesEveryWriteThePolicyKnows()
        {
            Assert.Equal(WriteNames.OrderBy(n => n), Operations.Writes.OrderBy(n => n));
            Assert.DoesNotContain(Operations.Refresh, Operations.Writes);
            Assert.DoesNotContain(Operations.Diff, Operations.Writes);
            Assert.Equal("Refresh", Operations.Refresh);
        }

        // --- after a sign-in that did not work ---------------------------------------------------

        [Theory]
        [MemberData(nameof(Everything))]
        public void ACancelledSignInRunsNothingAndSaysNothingChanged(string operation)
        {
            foreach (var kind in new[] { ErrorKinds.SignInCancelled, ErrorKinds.Cancelled })
            {
                var done = SignInPolicy.After("dev", operation, Failed(kind, null, "Sign-in for 'dev' was cancelled. Nothing was changed."), false);
                Assert.False(done.RetryRefresh);
                Assert.Equal("Sign-in cancelled. Nothing was changed.", done.Message);
                Assert.True(done.OfferSignIn, "the user may click again; nothing is run by itself");
            }
        }

        [Theory]
        [MemberData(nameof(Everything))]
        public void ASignInThatTimedOutRunsNothingAndKeepsSqlscsWords(string operation)
        {
            var message = "Sign-in for 'dev' was not completed within 300 seconds, so it was stopped. Nothing was changed.";
            var done = SignInPolicy.After("dev", operation, Failed(ErrorKinds.SignInCancelled, "timeout", message), false);
            Assert.False(done.RetryRefresh);
            Assert.Equal(message, done.Message);
        }

        [Theory]
        [MemberData(nameof(Everything))]
        public void ASignInThatStillFailsShowsItsErrorAsItIs(string operation)
        {
            var message = "`az login` finished, but a token for Azure SQL still could not be acquired for 'dev', so the sign-in is not complete.";
            var done = SignInPolicy.After("dev", operation, Failed(ErrorKinds.SignInRequired, "AADSTS50076", message), false);
            Assert.False(done.RetryRefresh);
            Assert.Equal(message, done.Message);
            Assert.True(done.OfferSignIn, "another try takes another click");
        }

        [Theory]
        [MemberData(nameof(Everything))]
        public void AccessDeniedNeverRetriesAndNeverOffersTheButton(string operation)
        {
            var message = "You are signed in to Azure, but this account cannot open the database 'Sales'.";
            var done = SignInPolicy.After("dev", operation, Failed(ErrorKinds.DatabaseAccessDenied, null, message), false);
            Assert.False(done.RetryRefresh);
            Assert.False(done.OfferSignIn, "signing in again cannot grant access: no loop");
            Assert.Equal(message, done.Message);
        }

        [Theory]
        [MemberData(nameof(Everything))]
        public void AMissingAzureCliShowsThePlainMessageAndNoButton(string operation)
        {
            var message = "Could not sign in for 'dev': the Azure CLI (`az`) was not found on this machine.";
            var done = SignInPolicy.After("dev", operation, Failed(ErrorKinds.AzureCliUnavailable, null, message), false);
            Assert.False(done.RetryRefresh);
            Assert.False(done.OfferSignIn);
            Assert.Equal(message, done.Message);
        }

        [Theory]
        [InlineData("connect")]
        [InlineData("config")]
        [InlineData("crash")]
        [InlineData("timeout")]
        [InlineData("not_found")]
        [InlineData(null)]
        public void AnyOtherFailureShowsItsMessageAndRunsNothing(string kind)
        {
            var done = SignInPolicy.After("dev", Operations.Refresh, Failed(kind, "AADSTS53003", "It is blocked."), false);
            Assert.False(done.RetryRefresh);
            Assert.False(done.OfferSignIn);
            Assert.Equal("It is blocked.", done.Message);

            var silent = SignInPolicy.After("dev", Operations.Refresh, Failed(kind, null, null), false);
            Assert.False(silent.RetryRefresh);
            Assert.Equal("The sign-in did not succeed.", silent.Message);

            var none = SignInPolicy.After("dev", Operations.Refresh, null, false);
            Assert.False(none.RetryRefresh);
            Assert.False(none.OfferSignIn);
            Assert.NotNull(none.Message);
        }

        [Theory]
        [InlineData("{\"ok\": true}")]
        [InlineData("{\"ok\": true, \"verified\": false}")]
        [InlineData("{\"ok\": true, \"verified\": \"true\"}")]
        [InlineData("{\"ok\": true, \"verified\": null}")]
        [InlineData("{\"ok\": false, \"verified\": true}")]
        public void OnlyAVerifiedSignInCountsAsSignedIn(string answer)
        {
            var result = CliResult.FromOutput(0, answer, string.Empty);
            Assert.False(SignInPolicy.Succeeded(result));
            var done = SignInPolicy.After("dev", Operations.Refresh, result, false);
            Assert.False(done.RetryRefresh, "az login ending well is not proof; only sqlsc's verified token is");
            Assert.True(SignInPolicy.Succeeded(SignedIn()));
            Assert.False(SignInPolicy.Succeeded(null));
        }

        // --- the window itself --------------------------------------------------------------------

        private static string WindowSource()
        {
            for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder != null; folder = folder.Parent)
            {
                var path = Path.Combine(folder.FullName, "Extension", "SourceControlControl.xaml.cs");
                if (File.Exists(path))
                {
                    return File.ReadAllText(path);
                }
            }

            throw new FileNotFoundException("ssms/Extension/SourceControlControl.xaml.cs was not found above " + AppContext.BaseDirectory);
        }

        /// <summary>
        /// The window is not compiled into these tests (it needs WPF and SSMS), so its source
        /// is read instead: every command it runs must say which operation it is, and every
        /// operation it names must be one this table covers.
        /// </summary>
        [Fact]
        public void EveryCommandTheWindowRunsNamesAnOperationInTheTable()
        {
            var source = WindowSource();
            var calls = source.Split('\n').Where(line => line.Contains("await RunAsync(")).ToList();
            Assert.True(calls.Count >= 10, "the commands the window runs were not found; has RunAsync been renamed?");
            foreach (var call in calls)
            {
                Assert.True(call.Contains("operation: "), "this command does not say which operation it is: " + call.Trim());
            }

            var declared = typeof(Operations).GetFields(BindingFlags.Public | BindingFlags.Static)
                .Where(field => field.IsLiteral && field.FieldType == typeof(string))
                .ToDictionary(field => field.Name, field => (string)field.GetRawConstantValue());
            var table = new[] { Operations.Refresh }.Concat(WriteNames).Concat(OtherNames).ToList();
            var used = Regex.Matches(source, @"\bOperations\.(\w+)").Cast<Match>().Select(match => match.Groups[1].Value).Distinct().ToList();
            Assert.Contains("Refresh", used);
            foreach (var name in used)
            {
                Assert.True(declared.ContainsKey(name), "the window names an operation Operations does not have: " + name);
                Assert.Contains(declared[name], table);
            }

            // What changes something in the window is a write in the policy; only a read is not.
            var reads = new[] { "Refresh", "OpenRepo", "Diff" };
            foreach (var name in used.Except(reads))
            {
                Assert.Contains(declared[name], Operations.Writes);
            }
        }

        [Fact]
        public void TheWindowNeverRunsAzOrSignsAnyoneOut()
        {
            var source = WindowSource();
            Assert.DoesNotContain("az.cmd", source);
            Assert.DoesNotContain("az.exe", source);
            Assert.DoesNotContain("\"az\"", source);
            Assert.DoesNotContain("logout", source);
            Assert.DoesNotContain("account clear", source);
            Assert.Contains("client.SignInAsync(", source);
            Assert.Contains("SignInPolicy.After(", source);
        }
    }
}
